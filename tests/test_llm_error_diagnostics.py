"""Original SDK failures, synthetic secrets and offline HTTP objects only."""

import json
from copy import deepcopy
from pathlib import Path
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import httpx2
import openai
import pytest
from streamlit.testing.v1 import AppTest

import agent
import app_safety
from agent_presentation import PresentationCollector
from conversation import PendingClarification
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
import operational_metrics as metrics


ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-6.1-terra"
PRIVATE = "synthetic-private-credential"
EMPTY_ERROR = {"exception_class": None, "http_status": None,
               "provider_error_code": None, "provider_request_id": None}
UNAVAILABLE = ("Hopwise is temporarily unavailable. Please use the "
               "[official public transport journey planner](https://transport.vic.gov.au/journey).")
BUSY = "Hopwise is currently busy. Please try again shortly."
GENERIC = "Sorry, I couldn't retrieve train information right now. Please try again shortly."
FAILURE_CASES = [
    (openai.RateLimitError, 429, "api_key_spend_limit_exceeded", "llm_key_spending_limit", UNAVAILABLE),
    (openai.RateLimitError, 429, "project_spend_limit_exceeded", "llm_project_spending_limit", UNAVAILABLE),
    (openai.RateLimitError, 429, "credit_balance_exhausted", "llm_credit_exhausted", UNAVAILABLE),
    (openai.RateLimitError, 429, "insufficient_quota", "llm_insufficient_quota", UNAVAILABLE),
    (openai.RateLimitError, 429, "rate_limit_exceeded", "llm_rate_limit", BUSY),
    (openai.RateLimitError, 429, None, "llm_rate_limit", BUSY),
    (openai.AuthenticationError, 401, "invalid_api_key", "llm_authentication_error", UNAVAILABLE),
    (openai.PermissionDeniedError, 403, None, "llm_permission_error", UNAVAILABLE),
    (openai.APITimeoutError, None, None, "llm_timeout", GENERIC),
    (openai.APIConnectionError, None, None, "llm_connection_error", GENERIC),
    (openai.InternalServerError, 503, "server_error", "llm_provider_error", GENERIC),
    (openai.RateLimitError, 429, "unknown_provider_code", "llm_api_error", GENERIC),
]


@pytest.fixture(autouse=True)
def offline(monkeypatch, caplog):
    def forbidden(*args, **kwargs):
        pytest.fail("Error diagnostics must never load real credentials or contact a provider")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(agent.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(metrics.LOGGER, "handlers", [caplog.handler])
    monkeypatch.setenv("OPENAI_API_KEY", PRIVATE)
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", MODEL)
    monkeypatch.setenv("HOPWISE_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setenv("HOPWISE_MAX_QUESTION_CHARS", "2000")
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "0")


def sdk_error(kind=openai.AuthenticationError, status=401, code=None, request_id="req_example"):
    request = httpx2.Request("POST", "https://private.invalid/responses?secret=private-url",
                            headers={"Authorization": "Bearer " + PRIVATE}, content=b"private-request-body")
    if issubclass(kind, openai.APIStatusError):
        headers = {} if request_id is None else {"x-request-id": request_id}
        return kind("private-raw-message " + PRIVATE, response=httpx2.Response(status, request=request, headers=headers),
                    body={"code": code, "message": "private-response-body " + PRIVATE,
                          "question": "private-question", "arguments": "private-tool-arguments"})
    if kind is openai.APITimeoutError:
        return kind(request)
    return kind(message="private-raw-message " + PRIVATE, request=request)


def read_event(tmp_path):
    records = (tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(records) == 1
    return json.loads(records[0])


def execute_failure(error, tmp_path):
    create = Mock(side_effect=error)
    with pytest.raises(type(error)) as caught, metrics.question_metrics(
            model=MODEL, request_id="0123456789abcdef0123456789abcdef"):
        metrics.model_request(create, model=MODEL, input="private-question", tools=["private-tool-arguments"])
    assert caught.value is error  # The original exception, not a replacement.
    create.assert_called_once()
    return read_event(tmp_path)


@pytest.mark.parametrize("kind,status,code,category", [
    (openai.AuthenticationError, 401, "invalid_api_key", "llm_authentication_error"),
    (openai.PermissionDeniedError, 403, None, "llm_permission_error"),
    (openai.BadRequestError, 400, "unsupported_parameter", "llm_api_error"),
    (openai.RateLimitError, 429, "rate_limit_exceeded", "llm_rate_limit"),
    (openai.RateLimitError, 429, "insufficient_quota", "llm_insufficient_quota"),
    (openai.RateLimitError, 429, "api_key_spend_limit_exceeded", "llm_key_spending_limit"),
    (openai.RateLimitError, 429, "project_spend_limit_exceeded", "llm_project_spending_limit"),
    (openai.RateLimitError, 429, "credit_balance_exhausted", "llm_credit_exhausted"),
    (openai.InternalServerError, 500, "server_error", "llm_provider_error"),
    (openai.InternalServerError, 503, None, "llm_provider_error"),
    (openai.APIConnectionError, None, None, "llm_connection_error"),
    (openai.APITimeoutError, None, None, "llm_timeout"),
])
def test_original_sdk_metadata_is_persisted_without_changing_accounting(tmp_path, caplog, kind, status, code, category):
    event = execute_failure(sdk_error(kind, status, code), tmp_path)
    assert event["request_id"] == "0123456789abcdef0123456789abcdef"
    assert event["llm_error"] == {"exception_class": kind.__name__, "http_status": status,
        "provider_error_code": code, "provider_request_id": "req_example" if status else None}
    assert event["failure_category"] == category
    assert event["openai_requests"] == 1 and event["ptv_requests"] == event["tool_calls"] == 0
    assert event["input_tokens"] is event["output_tokens"] is event["cached_input_tokens"] is event["reasoning_tokens"] is None
    assert all(count == 0 for count in event["usage_response_coverage"].values())
    assert event["usage_complete"] is event["success"] is event["completed"] is False
    assert 0 <= event["model_request_seconds"] <= event["elapsed_seconds"]
    serialized = json.dumps(event) + caplog.text
    for private in (PRIVATE, "Bearer", "Authorization", "private.invalid", "private-url", "private-request-body",
                    "private-response-body", "private-raw-message", "private-question", "private-tool-arguments"):
        assert private not in serialized


def test_missing_code_and_request_id_remain_null(tmp_path):
    event = execute_failure(sdk_error(code=None, request_id=None), tmp_path)
    assert event["llm_error"] == {"exception_class": "AuthenticationError", "http_status": 401,
                                  "provider_error_code": None, "provider_request_id": None}


@pytest.mark.parametrize("code", ["unknown_provider_code", "invalid_api_key\nprivate-question", "sk-private-key",
                                 "https://private.invalid", PRIVATE, "x" * 10000, 401, {}, ["invalid_api_key"]])
def test_unapproved_provider_codes_are_never_logged(tmp_path, caplog, code):
    error = sdk_error()
    error.code = code
    event = execute_failure(error, tmp_path)
    assert event["llm_error"]["provider_error_code"] is None
    assert "unknown_provider_code" not in json.dumps(event) + caplog.text
    assert "private-question" not in json.dumps(event) + caplog.text


@pytest.mark.parametrize("request_id", ["", "req_", "not-a-provider-id", "req_example\nprivate-question",
                                      "req_example https://private.invalid", "req_sk-private-key", "req_" + "x" * 125,
                                      "req_ä", "req_../../private", 123, {}, ["req_example"]])
def test_malformed_request_ids_are_never_logged(tmp_path, request_id):
    error = sdk_error()
    error.request_id = request_id
    event = execute_failure(error, tmp_path)
    assert event["llm_error"]["provider_request_id"] is None


def test_request_id_containing_configured_credential_is_omitted(tmp_path):
    error = sdk_error(request_id="req_" + PRIVATE)
    event = execute_failure(error, tmp_path)
    assert event["llm_error"]["provider_request_id"] is None
    assert PRIVATE not in json.dumps(event)


@pytest.mark.parametrize("status", [True, "403", 99, 600, None, {}])
def test_invalid_http_status_is_not_coerced(tmp_path, status):
    error = sdk_error()
    error.status_code = status
    event = execute_failure(error, tmp_path)
    assert event["llm_error"]["http_status"] is None
    # The trusted SDK class still establishes authentication failure even when
    # malformed HTTP metadata is correctly discarded.
    assert event["failure_category"] == "llm_authentication_error"


@pytest.mark.parametrize("kind", [RuntimeError, type("AuthenticationError", (Exception,), {}),
                                type("PrivateCustomSDKError", (openai.AuthenticationError,), {})])
def test_unknown_exception_classes_cannot_spoof_trusted_sdk_metadata(tmp_path, kind):
    error = kind("private-raw-message") if not issubclass(kind, openai.APIStatusError) else sdk_error(kind)
    error.code, error.status_code, error.request_id = "invalid_api_key", 401, "req_example"
    event = execute_failure(error, tmp_path)
    assert event["llm_error"] == EMPTY_ERROR
    assert event["failure_category"] == "llm_api_error"


@pytest.mark.parametrize("field", ["code", "request_id", "status_code"])
def test_broken_metadata_properties_do_not_replace_original_error(monkeypatch, tmp_path, field):
    error = sdk_error()
    def broken(self):
        raise RuntimeError("private-diagnostic-property-error")
    monkeypatch.setattr(openai.AuthenticationError, field, property(broken), raising=False)
    event = execute_failure(error, tmp_path)
    name = {"code": "provider_error_code", "request_id": "provider_request_id", "status_code": "http_status"}[field]
    assert event["llm_error"][name] is None
    assert event["llm_error"]["exception_class"] == "AuthenticationError"


def test_unexpected_extraction_failure_does_not_replace_original_error(monkeypatch, tmp_path):
    monkeypatch.setattr(metrics, "_llm_error", Mock(side_effect=RuntimeError("private-diagnostic-error")))
    event = execute_failure(sdk_error(), tmp_path)
    assert event["llm_error"] is None and event["failure_category"] == "llm_authentication_error"


def response():
    return SimpleNamespace(model=MODEL, usage=SimpleNamespace(input_tokens=100, output_tokens=20,
        input_tokens_details=SimpleNamespace(cached_tokens=40), output_tokens_details=SimpleNamespace(reasoning_tokens=7)))


def test_success_has_null_error_and_unchanged_complete_usage(tmp_path):
    value = response()
    with metrics.question_metrics():
        assert metrics.model_request(lambda **kwargs: value, model=MODEL) is value
    event = read_event(tmp_path)
    assert event["llm_error"] is None and event["success"] is True
    assert event["openai_requests"] == 1
    assert (event["input_tokens"], event["cached_input_tokens"], event["output_tokens"], event["reasoning_tokens"]) == (100, 40, 20, 7)
    assert event["usage_complete"] is True


@pytest.mark.parametrize("kind,status,code,category", [
    (openai.PermissionDeniedError, 403, None, "llm_permission_error"),
    (openai.RateLimitError, 429, "api_key_spend_limit_exceeded", "llm_key_spending_limit"),
    (openai.RateLimitError, 429, "project_spend_limit_exceeded", "llm_project_spending_limit"),
    (openai.RateLimitError, 429, "credit_balance_exhausted", "llm_credit_exhausted"),
])
def test_failure_after_multiple_tool_rounds_retains_metadata_and_discards_cards(tmp_path, kind, status, code, category):
    fixture = FixtureTransport.from_file(ROOT / "evals/fixtures/richmond_30_seconds_late.json")
    scripted = ScriptedClient([{"tool": "search_stations", "arguments": {"query": "Richmond"}},
                              {"tool": "get_departures_with_disruptions", "arguments": {"stop_id": 1101, "limit": 5}}])
    original = sdk_error(kind, status, code)
    requests = []
    def create(**kwargs):
        requests.append(kwargs)
        if len(requests) == 3:
            raise original
        value = scripted.responses.create(**kwargs)
        value.model, value.usage = MODEL, response().usage
        return value
    trace = agent.AgentTrace()
    presentation = PresentationCollector()
    with pytest.raises(agent.AgentError, match="The OpenAI request failed"), fixture.reference_time(), metrics.question_metrics():
        agent.answer_question("Next trains from Richmond?", client=SimpleNamespace(responses=SimpleNamespace(create=create)),
                              model=MODEL, ptv_config=fixture.config, ptv_transport=fixture, trace=trace,
                              presentation=presentation)
    fixture.assert_all_used()
    event = read_event(tmp_path)
    assert event["llm_error"]["exception_class"] == kind.__name__
    assert event["llm_error"]["provider_error_code"] == code
    assert event["openai_requests"] == 3 and event["ptv_requests"] == event["tool_calls"] == 2
    assert event["input_tokens"] is event["output_tokens"] is None
    assert all(count == 2 for count in event["usage_response_coverage"].values())
    assert event["failure_category"] == category
    assert trace.error_code == "llm_api_error"  # Existing evaluation trace contract.
    assert presentation.snapshot is None and presentation._pending is None


def test_latest_failed_request_is_retained_and_next_question_is_isolated(tmp_path):
    with metrics.question_metrics():
        for error in (sdk_error(), sdk_error(openai.InternalServerError, 503, "server_error", "req_second")):
            with pytest.raises(openai.APIError):
                metrics.model_request(Mock(side_effect=error), model=MODEL)
    with metrics.question_metrics():
        metrics.model_request(lambda **kwargs: response(), model=MODEL)
    failed, succeeded = map(json.loads, (tmp_path / "usage.jsonl").read_text().splitlines())
    assert failed["openai_requests"] == 2 and failed["llm_error"]["provider_request_id"] == "req_second"
    assert failed["request_id"] != succeeded["request_id"]
    assert succeeded["llm_error"] is None and succeeded["success"] is True


def test_without_metrics_scope_original_exception_still_propagates(tmp_path):
    error = sdk_error()
    with pytest.raises(openai.AuthenticationError) as caught:
        metrics.model_request(Mock(side_effect=error), model=MODEL)
    assert caught.value is error and not (tmp_path / "usage.jsonl").exists()


@pytest.mark.parametrize("kind,status,code,category,expected", FAILURE_CASES)
def test_passenger_message_rollback_and_no_automatic_resubmission(
        monkeypatch, tmp_path, caplog, kind, status, code, category, expected):
    monkeypatch.setattr(app_safety, "validate_startup", lambda: None)
    create = Mock(side_effect=sdk_error(kind, status, code))
    def answer(question, **kwargs):
        # Simulate provisional preference changes. Failed UI work must never
        # publish these even if useful tools had run before the provider failed.
        kwargs["conversation"].station_name = "Unpublished origin"
        kwargs["conversation"].destination_name = "Unpublished destination"
        kwargs["conversation"].departure_limit = 9
        kwargs["conversation"].pending_clarification = None
        return agent.answer_question(question, client=SimpleNamespace(responses=SimpleNamespace(create=create)), model=MODEL, **kwargs)
    monkeypatch.setattr(agent, "answer_question_from_env", answer)
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    state = application.session_state["conversation_state"]
    state.station_name, state.destination_name, state.departure_limit = "Richmond", "Blackburn", 2
    state.pending_clarification = PendingClarification("destination", origin_name="Richmond")
    before = deepcopy(state)
    application.chat_input[0].set_value("private-question").run()
    assert not application.exception
    displayed = application.chat_message[1].error[0].value
    assert displayed == expected
    assert state == before
    assert "departure_view" not in application.session_state["chat_messages"][-1]
    event = read_event(tmp_path)
    assert f"reference={event['request_id']}" in caplog.text
    assert event["llm_error"]["http_status"] == status
    assert event["failure_category"] == category
    assert event["openai_requests"] == 1
    for private in (str(status), kind.__name__, code or "missing-code", "req_example", PRIVATE):
        assert private not in displayed
    application.run()
    assert create.call_count == 1
    assert state == before
    recovered = Mock(return_value="Recovered")
    monkeypatch.setattr(agent, "answer_question_from_env", recovered)
    application.chat_input[0].set_value("A new question after the failure").run()
    assert not application.exception
    recovered.assert_called_once()  # The submission guard was released.
    assert application.session_state["chat_messages"][-1]["content"] == "Recovered"


@pytest.mark.parametrize("kind,status,code,category,expected", FAILURE_CASES)
def test_installed_sdk_failure_has_one_http_attempt_and_safe_agent_category(
        tmp_path, kind, status, code, category, expected):
    def respond(request):
        if kind is openai.APITimeoutError:
            raise httpx2.ReadTimeout("private-raw-message", request=request)
        if kind is openai.APIConnectionError:
            raise httpx2.ConnectError("private-raw-message", request=request)
        return httpx2.Response(status, request=request,
            headers={"x-request-id": "req_example", "retry-after": "0", "x-should-retry": "true"},
            json={"error": {"code": code, "message": "private-raw-message " + PRIVATE}})
    handler = Mock(side_effect=respond)
    with openai.OpenAI(api_key=PRIVATE, timeout=30.0, max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler), trust_env=False)) as client:
        with pytest.raises(agent.AgentError) as caught, metrics.question_metrics():
            agent.answer_question("private-question", client=client, model=MODEL)
    handler.assert_called_once()
    assert caught.value.llm_failure == category
    assert str(caught.value) == "The OpenAI request failed. Check API configuration or try again later."
    event = read_event(tmp_path)
    assert event["failure_category"] == category and event["openai_requests"] == 1
    assert event["llm_error"]["provider_error_code"] == (None if code == "unknown_provider_code" else code)
    for private in (PRIVATE, "private-question", "private-raw-message", "Authorization", "Bearer"):
        assert private not in json.dumps(event)


@pytest.mark.parametrize("value", ["unknown_provider_code", "private-raw-message", {}, [], None])
def test_agent_error_cannot_carry_arbitrary_provider_payload(value):
    assert agent.AgentError("safe message", llm_failure=value).llm_failure is None
