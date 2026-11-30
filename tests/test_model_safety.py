"""All paid-mode boundaries are exercised with fake clients or MockTransport."""

import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import httpx2
from openai import OpenAI
import pytest

import agent
import app_safety
import ask_hopwise
from conversation import ORIGIN_CLARIFICATION
from evals import multiturn, run
import operational_metrics as metrics
from model_safety import (EvaluationBudget, ModelSafetyError, PaidClient,
                          evaluation_limit, validate_model)


MODEL = "gpt-6.1-terra"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Model safety tests must not load secrets or open a live connection")
    for module in (agent, app_safety, run, multiturn):
        monkeypatch.setattr(module, "load_dotenv", forbidden)
        if hasattr(module, "OpenAI"):
            monkeypatch.setattr(module, "OpenAI", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.delenv("HOPWISE_ALLOWED_MODELS", raising=False)
    monkeypatch.delenv("HOPWISE_EVAL_MAX_MODEL_REQUESTS", raising=False)


def fake_client(*, usage=True, returned=MODEL):
    response = SimpleNamespace(status="completed", output=[], output_text="Which station?", model=returned,
        usage=SimpleNamespace(input_tokens=100, output_tokens=20,
            input_tokens_details=SimpleNamespace(cached_tokens=40),
            output_tokens_details=SimpleNamespace(reasoning_tokens=7)) if usage else None)
    return SimpleNamespace(responses=SimpleNamespace(create=Mock(return_value=response)))


@pytest.mark.parametrize("arguments", [[], ["--all"], ["--case", run.CASE_ID], ["--model", MODEL]])
def test_single_turn_cli_no_flag_cannot_load_secrets_or_call_openai(arguments):
    with pytest.raises(SystemExit) as error:
        run.main(arguments)
    assert error.value.code == 2


@pytest.mark.parametrize("module", [run, multiturn])
def test_real_cli_requires_explicit_model_even_if_environment_has_one(module, monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", MODEL)
    with pytest.raises(SystemExit) as error:
        module.main(["--real-llm"])
    assert error.value.code == 2


@pytest.mark.parametrize("module", [run, multiturn])
def test_unapproved_evaluation_model_fails_before_sdk_creation(module, monkeypatch):
    monkeypatch.setattr(module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    with pytest.raises(SystemExit, match="not approved"):
        module.main(["--real-llm", "--model", "gpt-5.5"])


@pytest.mark.parametrize("model", [None, "", " ", "gpt-5.5", "GPT-6.1-TERRA", "gpt-6.1-terra-other"])
def test_default_allowlist_is_exact_and_fail_closed(model):
    with pytest.raises(ModelSafetyError):
        validate_model(model)


@pytest.mark.parametrize("configured", ["", " ", "*", "gpt-6.1-terra,", "sk-synthetic", "https://private.invalid"])
def test_invalid_allowlist_never_echoes_its_value(monkeypatch, configured):
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", configured)
    with pytest.raises(ModelSafetyError, match="Invalid HOPWISE_ALLOWED_MODELS") as error:
        validate_model(MODEL)
    assert "private.invalid" not in str(error.value) and "sk-synthetic" not in str(error.value)


def test_owner_can_explicitly_allow_another_model_without_substitution(monkeypatch):
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", "gpt-6.1-terra, owner-approved-snapshot")
    underlying = fake_client()
    protected = PaidClient(underlying)
    protected.responses.create(model="owner-approved-snapshot")
    underlying.responses.create.assert_called_once_with(model="owner-approved-snapshot")


def test_allowlist_is_checked_on_every_call(monkeypatch):
    underlying = fake_client()
    protected = PaidClient(underlying)
    protected.responses.create(model=MODEL)
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", "other-approved-model")
    with pytest.raises(ModelSafetyError, match="not approved"):
        protected.responses.create(model=MODEL)
    assert underlying.responses.create.call_count == 1


def test_real_sdk_passed_directly_to_agent_cannot_bypass_allowlist():
    handler = Mock(side_effect=AssertionError("Unapproved requests must never reach HTTP transport"))
    with OpenAI(api_key="synthetic-sdk-key", max_retries=0,
                http_client=httpx2.Client(transport=httpx2.MockTransport(handler), trust_env=False)) as client:
        with pytest.raises(agent.AgentError, match="not approved"):
            agent.answer_question("Private passenger question", client=client, model="gpt-5.5")
    handler.assert_not_called()


def test_recording_wrapper_cannot_bypass_allowlist():
    handler = Mock(side_effect=AssertionError("No HTTP expected"))
    with OpenAI(api_key="synthetic-sdk-key", max_retries=0,
                http_client=httpx2.Client(transport=httpx2.MockTransport(handler), trust_env=False)) as client:
        wrapped = run.RecordingClient(client)
        with pytest.raises(ModelSafetyError):
            wrapped.responses.create(model="gpt-5.5")
    handler.assert_not_called()


def test_production_environment_checks_model_before_sdk_creation(monkeypatch):
    monkeypatch.setattr(agent, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5.5")
    trace = agent.AgentTrace()
    with pytest.raises(ModelSafetyError, match="not approved"):
        agent.answer_question_from_env("Private question", trace=trace)
    assert trace.error_code == "configuration_error"


@pytest.mark.parametrize("value", [0, -1, 10001, "invalid", "", "1.5"])
def test_invalid_evaluation_budget_is_rejected(value):
    with pytest.raises(ModelSafetyError):
        evaluation_limit(value)


def test_configured_budget_and_exhaustion_count_failures(monkeypatch):
    monkeypatch.setenv("HOPWISE_EVAL_MAX_MODEL_REQUESTS", "2")
    assert evaluation_limit() == 2 and evaluation_limit(3) == 3
    underlying = fake_client()
    underlying.responses.create.side_effect = RuntimeError("private SDK diagnostic")
    budget = EvaluationBudget(evaluation_limit())
    protected = PaidClient(underlying, budget=budget)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            protected.responses.create(model=MODEL)
    with pytest.raises(ModelSafetyError, match="limit reached"):
        protected.responses.create(model=MODEL)
    assert budget.requests == underlying.responses.create.call_count == 2


def test_budget_shared_across_all_evaluation_cases(tmp_path):
    underlying = fake_client()
    budget = EvaluationBudget(1)
    summary = run.run_all(client=PaidClient(underlying, budget=budget), model=MODEL, results_dir=tmp_path)
    assert underlying.responses.create.call_count == budget.requests == 1
    assert summary["cases_with_errors"] == len(run._load_dataset(run.DATASET_PATH)["cases"]) - 1
    assert all(case["error_code"] == "evaluation_request_limit" for case in summary["cases"][1:])
    assert summary["paid_usage"]["model_requests_reserved"] == 1


def test_budget_shared_across_multi_turns_and_scenarios(tmp_path, monkeypatch):
    underlying = fake_client()
    class Session:
        def __enter__(self): return underlying
        def __exit__(self, *args): pass
    monkeypatch.setattr(multiturn, "OpenAI", lambda **kwargs: Session())
    monkeypatch.setattr(multiturn, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    summary = multiturn.run_real_suite(enabled=True, model=MODEL, max_model_requests=1, results_dir=tmp_path)
    assert underlying.responses.create.call_count == 1
    assert summary["paid_usage"]["model_requests_reserved"] == 1
    root = tmp_path / summary["run_id"]
    turns = [turn for path in root.glob("scenarios/*/result.json")
             for turn in json.loads(path.read_text())["turns"]]
    errors = [turn["error"] for turn in turns if turn["error"] is not None]
    completed = [turn for turn in turns if turn["error"] is None]
    paid = [turn for turn in completed if turn["model_responses"]]
    local = [turn for turn in completed if not turn["model_responses"]]
    assert len(paid) == 1 and len(paid[0]["model_responses"]) == 1
    # A pending-role follow-up can ask for the station locally, without spending
    # or bypassing the exhausted paid budget. Every other turn still fails closed.
    assert len(local) == 1 and local[0]["question"] == "What about the next two?"
    assert local[0]["final_answer"] == ORIGIN_CLARIFICATION
    assert not local[0]["execution_trace"]["tool_calls"]
    assert not any(local[0]["fixture_coverage"]["match_counts"])
    assert len(errors) == len(turns) - len(paid) - len(local)
    assert all(error["code"] == "evaluation_request_limit" for error in errors)


@pytest.mark.parametrize("with_usage", [True, False])
def test_persistent_records_include_precise_usage_but_no_passenger_payload(tmp_path, monkeypatch, with_usage):
    path = tmp_path / "usage.jsonl"
    monkeypatch.setenv("HOPWISE_USAGE_LOG_PATH", str(path))
    underlying = fake_client(usage=with_usage, returned="gpt-6.1-terra-snapshot")
    budget = EvaluationBudget(2)
    for _ in range(2):
        assert agent.answer_question("PRIVATE QUESTION", client=PaidClient(underlying, budget=budget), model=MODEL) == "Which station?"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first, second = map(json.loads, lines)
    assert first["timestamp_utc"].endswith("+00:00")
    assert first["request_id"] != second["request_id"]
    assert first["run_id"] == second["run_id"] == budget.run_id
    assert first["requested_model"] == MODEL and first["returned_model"] == "gpt-6.1-terra-snapshot"
    assert first["openai_requests"] == 1 and first["elapsed_seconds"] >= 0
    assert first["input_tokens"] == (100 if with_usage else None)
    assert first["cached_input_tokens"] == (40 if with_usage else None)
    assert first["output_tokens"] == (20 if with_usage else None)
    assert first["reasoning_tokens"] == (7 if with_usage else None)
    assert first["usage_complete"] is with_usage
    assert first["success"] is True and first["failure_category"] is None
    assert first["estimated_cost_usd"] is first["pricing_version"] is None
    for private in ("PRIVATE QUESTION", "Which station?", "input", "instructions", "api_key", "signature=", "arguments"):
        assert private not in first  # Only whitelisted operational fields exist.
    assert "PRIVATE QUESTION" not in "".join(lines) and "Which station?" not in "".join(lines)


def test_missing_or_inconsistent_reasoning_usage_stays_unknown(tmp_path):
    with metrics.question_metrics():
        metrics.model_request(lambda **kwargs: SimpleNamespace(usage={"input_tokens": 1, "output_tokens": 2,
            "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 3}}), model=MODEL)
    event = json.loads((tmp_path / "usage.jsonl").read_text())
    assert event["reasoning_tokens"] is None and event["usage_complete"] is False


def test_logging_failures_never_break_passenger_operation(monkeypatch, tmp_path):
    monkeypatch.setenv("HOPWISE_USAGE_LOG_PATH", str(tmp_path))  # Cannot append to a directory.
    monkeypatch.setattr(metrics.LOGGER, "info", Mock(side_effect=OSError("private log diagnostic")))
    result = agent.answer_question("Private", client=PaidClient(fake_client()), model=MODEL)
    assert result == "Which station?" and metrics.CURRENT.get() is None


def test_failure_record_does_not_contain_sdk_diagnostics(tmp_path):
    underlying = fake_client()
    underlying.responses.create.side_effect = RuntimeError("PRIVATE API KEY QUESTION ANSWER https://ptv.invalid?signature=secret")
    with pytest.raises(RuntimeError):
        agent.answer_question("Private question", client=PaidClient(underlying), model=MODEL)
    serialized = (tmp_path / "usage.jsonl").read_text()
    record = json.loads(serialized)
    assert record["failure_category"] == "llm_api_error" and record["success"] is False
    assert record["input_tokens"] is None and record["openai_requests"] == 1
    for private in ("PRIVATE", "Private", "signature", "secret", "ptv.invalid"):
        assert private not in serialized


def test_terminal_trace_remains_json_while_usage_is_persisted(monkeypatch, tmp_path, capsys):
    underlying = fake_client()
    class Session:
        def __enter__(self): return underlying
        def __exit__(self, *args): pass
    monkeypatch.setattr(agent, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(agent, "OpenAI", lambda **kwargs: Session())
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    monkeypatch.setenv("OPENAI_MODEL", MODEL)
    monkeypatch.setattr("sys.argv", ["ask_hopwise.py", "--trace", "Which station?"])
    ask_hopwise.main()
    output = capsys.readouterr()
    assert output.out == "Which station?\n"
    assert json.loads(output.err) == {"status": "completed", "error_code": None, "tool_calls": []}
    assert json.loads((tmp_path / "usage.jsonl").read_text())["openai_requests"] == 1
