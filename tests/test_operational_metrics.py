"""Observe actual orchestration against fixed HTTP; never real providers."""

from concurrent.futures import ThreadPoolExecutor
import json
import logging
from pathlib import Path
import socket
from threading import Barrier
from types import SimpleNamespace

import httpx
import httpx2
from openai import APITimeoutError, RateLimitError
import pytest

import agent
from agent_presentation import PresentationCollector
from conversation import ConversationState
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
import operational_metrics as metrics
from ptv import PTVConfig, PTVRequestError, get_route_types
from usage_controls import QuestionRejected


ROOT = Path(__file__).resolve().parents[1]
PRIVATE = "synthetic-secret"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Operational metrics must never use live providers or .env credentials")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    for key in ("HOPWISE_MAX_QUESTION_CHARS", "HOPWISE_MAX_OUTPUT_TOKENS", "HOPWISE_DUPLICATE_WINDOW_SECONDS"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def events(caplog, monkeypatch):
    monkeypatch.setattr(metrics.LOGGER, "handlers", [caplog.handler])
    return lambda: [json.loads(record.getMessage()) for record in caplog.records if record.name == "hopwise.metrics"]


class Client(ScriptedClient):
    def __init__(self, steps, *, usage=True):
        super().__init__(steps)
        self.requests, self.with_usage = [], usage

    def create(self, **kwargs):
        self.requests.append(kwargs)
        response = super().create(**kwargs)
        response.model = "gpt-6.1-terra"
        response.usage = (SimpleNamespace(input_tokens=100, output_tokens=20,
            input_tokens_details=SimpleNamespace(cached_tokens=40)) if self.with_usage else None)
        return response


def plan():
    return [
        {"tool": "search_stations", "arguments": {"query": "Richmond"}},
        {"tool": "get_departures_with_disruptions", "arguments": {"stop_id": 1101, "limit": 5}},
        {"answer": "Scheduled 9:58 am; estimated departure is close to schedule."},
    ]


@pytest.mark.parametrize("usage", [True, False])
def test_complete_fixture_execution_counts_and_valid_tool_calling(events, usage):
    transport = FixtureTransport.from_file(ROOT / "evals/fixtures/richmond_30_seconds_late.json")
    client, collector = Client(plan(), usage=usage), PresentationCollector()
    with transport.reference_time(), metrics.question_metrics(model="gpt-6.1-terra"):
        answer = agent.answer_question("Next trains from Richmond?", client=client, model="gpt-6.1-terra",
            ptv_config=transport.config, ptv_transport=transport, conversation=ConversationState(), presentation=collector)
    transport.assert_all_used()
    assert transport.match_counts == (1, 1) and transport.miss_count == 0
    assert collector.snapshot and answer == plan()[-1]["answer"]
    event, = events()
    assert event["completed"] is event["success"] is True and event["failure_category"] is None
    assert event["openai_requests"] == 3 and event["ptv_requests"] == 2 and event["tool_calls"] == 2
    assert event["tool_failures"] == 0 and event["model"] == "gpt-6.1-terra"
    assert event["models_returned"] == ["gpt-6.1-terra"]
    assert event["input_tokens"] == (300 if usage else None)
    assert event["cached_input_tokens"] == (120 if usage else None)
    assert event["output_tokens"] == (60 if usage else None)
    assert event["usage_response_coverage"]["input_tokens"] == (3 if usage else 0)
    assert event["elapsed_seconds"] >= event["model_request_seconds"] >= 0
    assert event["elapsed_seconds"] >= event["ptv_request_seconds"] >= 0
    assert event["estimated_cost_usd"] is event["pricing_version"] is None
    assert all(request["max_output_tokens"] == 8192 for request in client.requests)
    assert all(request["parallel_tool_calls"] is False and request["store"] is False for request in client.requests)
    serialized = json.dumps(event)
    for text in ("Next trains", answer, "signature=", "devid=", "Richmond", "310004", "scheduled_departure_utc"):
        assert text not in serialized


@pytest.mark.parametrize("cap", [2048, 8192, 16384, 32768])
def test_configured_output_token_cap_is_passed_to_responses(monkeypatch, events, cap):
    monkeypatch.setenv("HOPWISE_MAX_OUTPUT_TOKENS", str(cap))
    client = Client([{"answer": "Which station?"}])
    with metrics.question_metrics():
        assert agent.answer_question("Which trains?", client=client, model="test-model") == "Which station?"
    assert client.requests[0]["max_output_tokens"] == cap
    assert len(client.requests) == 1 and events()[0]["ptv_requests"] == 0


@pytest.mark.parametrize("question", [None, {}, "", " ", "private-question" * 200])
def test_invalid_input_never_reaches_llm(monkeypatch, events, question):
    client = Client([])
    with pytest.raises(QuestionRejected), metrics.question_metrics():
        agent.answer_question(question, client=client, model="test-model")
    assert client.requests == []
    event, = events()
    assert event["failure_category"] == "invalid_input"
    assert not event["completed"] and not event["success"]
    assert event["openai_requests"] == event["ptv_requests"] == event["input_tokens"] == 0
    assert "private-question" not in json.dumps(event)


def test_environment_entrypoint_rejects_long_input_before_client_construction(monkeypatch, events):
    monkeypatch.setattr(agent, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    with pytest.raises(QuestionRejected), metrics.question_metrics():
        agent.answer_question_from_env("x" * 2001)
    assert events()[0]["openai_requests"] == 0


@pytest.mark.parametrize("kind", ["timeout", "rate_limit"])
def test_llm_timeout_rate_limit_and_secret_free_failure_metrics(events, caplog, kind):
    request = httpx2.Request("POST", "https://private.example?signature=private-signature")
    error = (APITimeoutError(request) if kind == "timeout" else
             RateLimitError(PRIVATE, response=httpx2.Response(429, request=request), body={"secret": PRIVATE}))

    def fail(**kwargs):
        raise error

    client = SimpleNamespace(responses=SimpleNamespace(create=fail))
    with pytest.raises(agent.AgentError), metrics.question_metrics(model="gpt-6.1-terra"):
        agent.answer_question("Private question", client=client, model="gpt-6.1-terra")
    event, = events()
    assert event["failure_category"] == ("llm_timeout" if kind == "timeout" else "llm_rate_limit")
    assert event["openai_requests"] == 1 and event["tool_calls"] == event["ptv_requests"] == 0
    assert event["input_tokens"] is event["output_tokens"] is event["cached_input_tokens"] is None
    assert not event["success"] and not event["completed"]
    for private in (PRIVATE, "private.example", "private-signature", "Private question", "signature="):
        assert private not in caplog.text


@pytest.mark.parametrize("kind", ["timeout", "status"])
def test_ptv_failures_are_not_reported_as_success_or_zero_requests(events, caplog, kind):
    def respond(request):
        if kind == "timeout":
            raise httpx.ReadTimeout(f"{PRIVATE} {request.url}", request=request)
        return httpx.Response(503, json={"secret": PRIVATE})
    with metrics.question_metrics(), pytest.raises(PTVRequestError):
        get_route_types(PTVConfig("private-dev", PRIVATE, "https://ptv.example"),
                        transport=httpx.MockTransport(respond))
    event, = events()
    assert event["ptv_requests"] == 1 and event["openai_requests"] == 0
    assert event["completed"] is True and event["success"] is False
    assert event["failure_category"] == ("ptv_timeout" if kind == "timeout" else "ptv_api_error")
    assert PRIVATE not in caplog.text and "signature=" not in caplog.text and "private-dev" not in caplog.text


def test_controlled_tool_failure_is_distinct_from_completed_answer(events):
    fixture = json.loads((ROOT / "evals/fixtures/richmond_30_seconds_late.json").read_text())
    fixture["responses"][1]["response"] = {"status_code": 503, "body": {"message": PRIVATE}}
    transport, client = FixtureTransport(fixture), Client(plan())
    with transport.reference_time(), metrics.question_metrics():
        agent.answer_question("Next trains from Richmond?", client=client, model="test-model",
                              ptv_config=transport.config, ptv_transport=transport)
    event, = events()
    assert event["completed"] and not event["success"]
    assert event["failure_category"] == "ptv_api_error" and event["tool_failures"] == 1
    assert event["tool_calls"] == 2 and event["ptv_requests"] == 2


def test_usage_missing_on_one_request_makes_total_unknown_not_partial_sum(events):
    with metrics.question_metrics() as current:
        metrics.model_request(lambda **kwargs: SimpleNamespace(usage=SimpleNamespace(
            input_tokens=100, output_tokens=20, input_tokens_details=None)), model="test-model")
        metrics.model_request(lambda **kwargs: SimpleNamespace(usage=None), model="test-model")
    event, = events()
    assert event["input_tokens"] is event["output_tokens"] is event["cached_input_tokens"] is None
    assert event["usage_response_coverage"] == {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1, "reasoning_tokens": 0}
    assert metrics.CURRENT.get() is None


def test_invalid_usage_values_and_sensitive_model_identifier_are_omitted(events):
    with metrics.question_metrics(model="sk-private-key"):
        metrics.model_request(lambda **kwargs: SimpleNamespace(model="https://secret.example", usage={
            "input_tokens": True, "output_tokens": -1, "input_tokens_details": {"cached_tokens": "private"}}),
            model="sk-private-key")
    event, = events()
    assert event["model"] is None and event["models_returned"] == []
    assert event["input_tokens"] is event["output_tokens"] is event["cached_input_tokens"] is None
    assert "sk-private-key" not in json.dumps(event) and "secret.example" not in json.dumps(event)


def test_cached_input_larger_than_total_is_unavailable(events):
    with metrics.question_metrics():
        metrics.model_request(lambda **kwargs: SimpleNamespace(usage={"input_tokens": 100,
            "output_tokens": 20, "input_tokens_details": {"cached_tokens": 101}}), model="test-model")
    event, = events()
    assert event["input_tokens"] == 100 and event["output_tokens"] == 20
    assert event["cached_input_tokens"] is None
    assert event["usage_response_coverage"]["cached_input_tokens"] == 0


def test_nested_scopes_emit_once_and_sessions_are_isolated(events):
    barrier = Barrier(2)

    def execute(count):
        with metrics.question_metrics() as outer:
            with metrics.question_metrics() as inner:
                assert inner is outer
                barrier.wait(timeout=5)
                for _ in range(count):
                    metrics.model_request(lambda **kwargs: SimpleNamespace(usage=None), model="test-model")
        assert metrics.CURRENT.get() is None

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(execute, (1, 2)))
    observed = events()
    assert len(observed) == 2 and len({row["request_id"] for row in observed}) == 2
    assert sorted(row["openai_requests"] for row in observed) == [1, 2]


def test_interruption_emits_failure_and_always_resets_context(events):
    class Interrupted(BaseException):
        pass
    with pytest.raises(Interrupted), metrics.question_metrics():
        raise Interrupted(PRIVATE)
    event, = events()
    assert event["failure_category"] == "interrupted" and not event["success"] and not event["completed"]
    assert metrics.CURRENT.get() is None
    assert PRIVATE not in json.dumps(event)
