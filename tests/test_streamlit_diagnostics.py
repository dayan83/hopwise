from datetime import datetime, timezone
import json
from pathlib import Path
import socket
from unittest.mock import ANY, Mock

import httpx
import httpx2
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import agent
import app_safety
import agent_trace
from agent_trace import AgentTrace
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
from ptv import PTVConfig, PTVRequestError
from streamlit_diagnostics import (CAPTURES_KEY, MAX_CAPTURE_BYTES, capture_snapshot,
                                   clear_captures, retain_snapshot, snapshot_json)


ROOT = Path(__file__).resolve().parents[1]
QUESTION = "Next three trains from Richmond to Blackburn?"
ANSWER = "A fixture-backed answer."
DIAGNOSTICS = {
    "departure_records_received": 20, "eligible_candidates": 20,
    "unknown_by_reason": {"pattern_unavailable": 1, "prefix_not_checked": 18},
    "eligible_prefix_skips": 18, "candidate_window_excluded": 0,
    "ordering": {"requested_count": 1, "returned_count": 1, "earlier": 1, "tied": 0,
                 "later": 18, "untimed": 0, "global_ordering_established": False},
    "timings": {"total_seconds": 2.25},
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    # Tests for the retained local developer interface opt in explicitly.
    monkeypatch.setenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", "true")
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "0")
    def forbidden(*args, **kwargs):
        pytest.fail("Streamlit diagnostics tests must not load credentials or call live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(app_safety, "validate_startup", lambda: None)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def record(trace):
    trace.reset()
    trace.record_tool("get_departures_to_destination", "destination-call",
        {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 1},
        {"ok": True, "status": "partial", "reason": "requested_matches_found",
         "search_metadata": {"pattern_requests": 2, "patterns_fetched": 1, "pattern_cache_hits": 0,
             "confirmed_matches": 1, "matches_returned": 1, "intentionally_unchecked": 18},
         "board": {"departures": [{"departure": {"run_ref": "synthetic-A", "platform_number": "9"}}]}},
        diagnostics=DIAGNOSTICS)
    trace.status = "completed"


@pytest.fixture
def assistant(monkeypatch):
    def answer(question, *, conversation, presentation, trace=None):
        if trace is not None:
            record(trace)
        return ANSWER
    fake = Mock(side_effect=answer)
    monkeypatch.setattr(agent, "answer_question_from_env", fake)
    return fake


@pytest.fixture
def downloads(monkeypatch):
    original = st.download_button
    calls = []

    def download(label, data, **kwargs):
        calls.append({"label": label, "data": data, **kwargs})
        return original(label, data, **kwargs)

    monkeypatch.setattr(st, "download_button", download)
    return calls


def app():
    return AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()


def enable(application):
    return application.checkbox(key="capture_agent_diagnostics").check().run()


def ask(application, question=QUESTION):
    return application.chat_input[0].set_value(question).run()


def test_local_developer_capture_is_disabled_until_explicitly_selected(assistant, monkeypatch, downloads):
    def forbidden():
        pytest.fail("Disabled capture must not create an AgentTrace")
    monkeypatch.setattr(agent_trace, "AgentTrace", forbidden)
    application = ask(app())
    assert not application.exception
    assert not application.checkbox[0].value
    assert application.session_state[CAPTURES_KEY] == [] and not downloads
    assert assistant.call_args.kwargs == {"conversation": application.session_state["conversation_state"], "presentation": ANY}
    assert "No captured trace available." in [item.value for item in application.sidebar.caption]


@pytest.mark.parametrize("flag", [None, "", "false", "False", "0", "1", "yes", "tru", "true extra"])
def test_passenger_sidebar_absent_for_missing_or_invalid_configuration(assistant, monkeypatch, downloads, flag):
    if flag is None:
        monkeypatch.delenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", raising=False)
    else:
        monkeypatch.setenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", flag)
    monkeypatch.setattr(agent_trace, "AgentTrace", Mock(side_effect=AssertionError("Passenger mode must not capture traces")))
    application = app()
    assert not application.exception and not application.sidebar.children
    assert not application.checkbox and not application.selectbox and not application.get("download_button")
    assert len(application.get("image")) == len(application.chat_input) == 1
    assert [button.label for button in application.button] == ["New chat"]
    ask(application)
    assert not application.exception and not application.sidebar.children
    assert "trace" not in assistant.call_args.kwargs
    assert application.session_state[CAPTURES_KEY] == [] and not downloads
    application.session_state["unrelated"] = "keep"
    application.button(key="new_conversation").click().run()
    assert application.session_state["chat_messages"] == []
    assert application.session_state["conversation_state"].preferences() == {"station_name": None, "departure_limit": None}
    assert application.session_state["unrelated"] == "keep"
    assert not application.sidebar.children and assistant.call_count == 1


@pytest.mark.parametrize("flag", ["true", "TRUE", " true "])
def test_local_diagnostics_require_an_explicit_environment_opt_in(assistant, monkeypatch, flag):
    monkeypatch.setenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", flag)
    application = app()
    assert [item.label for item in application.sidebar.expander] == ["Developer diagnostics"]
    assert application.checkbox(key="capture_agent_diagnostics").value is False
    assert not application.session_state[CAPTURES_KEY]
    ask(enable(application))
    assert len(application.session_state[CAPTURES_KEY]) == 1
    assert "trace" in assistant.call_args.kwargs and assistant.call_count == 1


def test_disabling_local_diagnostics_removes_old_controls_and_retained_captures(assistant, monkeypatch, downloads):
    application = ask(enable(app()))
    assert application.session_state[CAPTURES_KEY] and downloads
    messages = list(application.session_state["chat_messages"])
    application.session_state["unrelated"] = "keep"
    monkeypatch.delenv("HOPWISE_SHOW_DEV_DIAGNOSTICS")
    application.run()
    assert not application.exception and not application.sidebar.children
    assert not application.checkbox and not application.selectbox and not application.get("download_button")
    assert "capture_agent_diagnostics" not in application.session_state
    assert application.session_state[CAPTURES_KEY] == []
    assert application.session_state["chat_messages"] == messages and application.session_state["unrelated"] == "keep"
    assert assistant.call_count == 1
    monkeypatch.setenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", "true")
    application.run()
    assert not application.checkbox(key="capture_agent_diagnostics").value
    assert application.session_state[CAPTURES_KEY] == [] and assistant.call_count == 1


def test_passenger_widget_state_cannot_enable_diagnostics(assistant, monkeypatch, downloads):
    monkeypatch.delenv("HOPWISE_SHOW_DEV_DIAGNOSTICS")
    application = app()
    application.session_state["capture_agent_diagnostics"] = True
    application.session_state[CAPTURES_KEY] = [{"question": "synthetic-private-question", "api_key": "synthetic-private-key"}]
    application.run()
    ask(application)
    assert not application.exception and not application.sidebar.children and not downloads
    assert "trace" not in assistant.call_args.kwargs
    assert application.session_state[CAPTURES_KEY] == []
    displayed = " ".join(item.value for item in [*application.markdown, *application.caption])
    assert "synthetic-private" not in displayed


def test_success_capture_preserves_metrics_and_downloads_valid_json(assistant, downloads):
    application = ask(enable(app()))
    assert not application.exception and len(downloads) >= 1
    snapshot = application.session_state[CAPTURES_KEY][0]
    assert snapshot["schema_version"] == 1 and snapshot["status"] == "completed"
    assert snapshot["error_category"] is None and snapshot["chat_turn"] == 1
    assert len(snapshot["request_id"]) == 32
    assert datetime.fromisoformat(snapshot["captured_at_local"]).utcoffset() is not None
    assert snapshot["timezone"] == "Australia/Melbourne"
    entry = snapshot["trace"]["tool_calls"][0]
    assert entry["diagnostics"] == DIAGNOSTICS
    assert entry["arguments"]["limit"] == entry["result"]["search_metadata"]["matches_returned"] == 1
    assert snapshot["question"] is snapshot["final_answer"] is None
    assert json.loads(downloads[-1]["data"]) == snapshot
    assert downloads[-1]["mime"] == "application/json" and downloads[-1]["on_click"] == "ignore"
    assert snapshot["request_id"] in downloads[-1]["file_name"]
    assert application.session_state["chat_messages"][-1]["content"] == ANSWER
    application.run()
    assert assistant.call_count == 1


@pytest.mark.parametrize("error,category,trace_code", [
    (agent.AgentError("private-exception"), "llm_api_error", "llm_api_error"),
    (PTVRequestError("private-exception"), "ptv_api_error", None),
    (ValueError("private-exception"), "invalid_configuration_or_data", None),
])
def test_controlled_failure_keeps_partial_trace_and_safe_category(assistant, error, category, trace_code):
    def fail(question, *, conversation, trace, presentation):
        record(trace)
        if trace_code:
            trace.fail(trace_code)
        raise error
    assistant.side_effect = fail
    application = ask(enable(app()))
    assert not application.exception
    snapshot = application.session_state[CAPTURES_KEY][0]
    assert snapshot["status"] == "failed" and snapshot["error_category"] == category
    assert len(snapshot["trace"]["tool_calls"]) == 1
    assert "private-exception" not in snapshot_json(snapshot)
    assert application.session_state["chat_messages"][-1]["error"] is True
    application.run()
    assert assistant.call_count == 1


@pytest.mark.parametrize("code", ["missing_configuration", "llm_api_error"])
def test_failure_before_any_tool_still_produces_a_capture(assistant, code):
    def fail(question, *, conversation, trace, presentation):
        trace.reset()
        trace.fail(code)
        raise agent.AgentError("Private raw SDK/configuration diagnostic")
    assistant.side_effect = fail
    application = ask(enable(app()))
    assert not application.exception
    snapshot = application.session_state[CAPTURES_KEY][0]
    assert snapshot["status"] == "failed" and snapshot["error_category"] == code
    assert snapshot["trace"]["tool_calls"] == []
    assert "Private raw" not in snapshot_json(snapshot)


def test_fresh_collectors_sequential_requests_history_context_and_retention(assistant):
    collectors, preferences = [], []

    def answer(question, *, conversation, trace, presentation):
        preferences.append(conversation.preferences())
        conversation.station_name, conversation.destination_name = "Richmond", "Blackburn"
        conversation.departure_limit = 2
        collectors.append(trace)
        record(trace)
        return ANSWER

    assistant.side_effect = answer
    application = enable(app())
    for index in range(7):
        ask(application, f"Question {index}")
        assert not application.exception
    retained = application.session_state[CAPTURES_KEY]
    assert len(retained) == 5 and [item["chat_turn"] for item in retained] == [3, 4, 5, 6, 7]
    assert len({id(item) for item in collectors}) == 7
    assert len({item["request_id"] for item in retained}) == 5
    assert len(application.session_state["chat_messages"]) == 14
    assert preferences[0] == {"station_name": None, "departure_limit": None}
    assert preferences[-1] == {"station_name": "Richmond", "departure_limit": 2, "destination_name": "Blackburn"}
    assert all(len(item["trace"]["tool_calls"]) == 1 for item in retained)
    application.run()
    assert assistant.call_count == 7


def test_toggle_selection_and_download_reruns_never_replay_requests(assistant, downloads):
    application = enable(app())
    assistant.assert_not_called()
    ask(application)
    first_id = application.session_state[CAPTURES_KEY][0]["request_id"]
    ask(application, "Just the next two")
    application.selectbox[0].select(first_id).run()
    assert json.loads(downloads[-1]["data"])["request_id"] == first_id
    for _ in range(2):
        application.run()
    assert assistant.call_count == 2
    assert all(call["on_click"] == "ignore" for call in downloads)
    application.checkbox[0].uncheck().run()
    assert application.session_state[CAPTURES_KEY] == [] and not application.selectbox
    application.checkbox[0].check().run()
    assert application.session_state[CAPTURES_KEY] == []
    assert assistant.call_count == 2


def test_new_conversation_clears_traces_and_preferences_without_disabling_capture(assistant):
    application = ask(enable(app()))
    context = application.session_state["conversation_state"]
    context.station_name, context.destination_name, context.departure_limit = "Richmond", "Blackburn", 2
    application.session_state["unrelated"] = {"keep": True}
    application.chat_input[0].set_value("Must not execute during reset")
    application.button(key="new_conversation").click().run()
    assert not application.exception and application.checkbox[0].value
    assert context.station_name is context.destination_name is context.departure_limit is None
    assert application.session_state[CAPTURES_KEY] == application.session_state["chat_messages"] == []
    assert application.session_state["unrelated"] == {"keep": True}
    assert assistant.call_count == 1
    ask(application, "What about the next two?")
    assert application.session_state[CAPTURES_KEY][0]["chat_turn"] == 1
    assert assistant.call_count == 2


def test_capture_settings_and_snapshots_are_isolated_between_sessions(assistant):
    first = ask(enable(app()))
    second = app()
    assert not second.checkbox[0].value and second.session_state[CAPTURES_KEY] == []
    ask(enable(second), "A separate session")
    assert first.session_state[CAPTURES_KEY][0]["request_id"] != second.session_state[CAPTURES_KEY][0]["request_id"]
    second.button(key="new_conversation").click().run()
    assert len(first.session_state[CAPTURES_KEY]) == 1 and second.session_state[CAPTURES_KEY] == []


def test_download_omits_private_text_and_redacts_credentials_in_trace(assistant, downloads, monkeypatch):
    secrets = {"OPENAI_API_KEY": "private-openai-credential", "PTV_API_KEY": "private-ptv-credential",
               "PTV_DEV_ID": "123456789", "PTV_BASE_URL": "https://private-ptv.invalid"}
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    private = "Unknown personal detail and user@example.invalid"
    signed = "https://private-ptv.invalid/v3/example?devid=123456789&signature=secret-signature"

    def answer(question, *, conversation, trace, presentation):
        trace.reset()
        trace.record_tool("search_stations", "call", {"query": private},
            {"ok": True, "query": private, "stations": [{"stop_name": " ".join(secrets.values()) + signed,
                "stop_id": 1162}], "api_key": "must-not-export", "raw_payload": private})
        trace.fail(signed)  # Unknown/raw error codes must never reach the export.
        return private + signed

    assistant.side_effect = answer
    application = ask(enable(app()), private + " ".join(secrets.values()) + signed)
    assert not application.exception
    encoded = downloads[-1]["data"]
    assert private not in encoded and signed not in encoded and "secret-signature" not in encoded
    assert "must-not-export" not in encoded and "raw_payload" not in encoded
    assert all(value not in encoded for value in secrets.values())
    assert json.loads(encoded)["trace"]["tool_calls"][0]["arguments"] == {}
    assert json.loads(encoded)["trace"]["error_code"] is None


@pytest.mark.parametrize("kind", ["empty", "non_destination", "partial"])
def test_missing_metrics_are_not_invented_and_other_question_types_are_supported(assistant, kind):
    def answer(question, *, conversation, trace, presentation):
        trace.reset()
        if kind == "non_destination":
            trace.record_tool("get_departures_with_disruptions", "general", {"stop_id": 1162, "limit": 5},
                              {"ok": True, "board": {"departures": []}})
        elif kind == "partial":
            trace.record_tool("get_departures_to_destination", "partial", {"origin_stop_id": 1162, "limit": 3},
                              {"ok": False}, diagnostics={"eligible_candidates": None})
        trace.status = "completed"
        return ANSWER
    assistant.side_effect = answer
    application = ask(enable(app()))
    assert not application.exception
    calls = application.session_state[CAPTURES_KEY][0]["trace"]["tool_calls"]
    if kind == "empty":
        assert calls == []
    elif kind == "non_destination":
        assert "diagnostics" not in calls[0] and calls[0]["arguments"]["limit"] == 5
    else:
        assert calls[0]["diagnostics"] == {"eligible_candidates": None}
        assert "pattern_requests" not in calls[0]["result"]


def test_real_agent_with_fixed_ptv_records_limit_returned_services_and_chat_comparison(assistant):
    transport = FixtureTransport.from_file(ROOT / "evals/destination_fixtures/richmond_initial.json")
    final = "One displayed service in this deliberately short scripted answer."
    client = ScriptedClient([
        {"tool": "search_stations", "arguments": {"query": "Richmond"}},
        {"tool": "search_stations", "arguments": {"query": "Blackburn"}},
        {"tool": "get_departures_to_destination", "arguments": {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 3}},
        {"answer": final}])

    def answer(question, *, conversation, trace, presentation):
        with transport.reference_time():
            return agent.answer_question(question, client=client, model="scripted", conversation=conversation,
                trace=trace, ptv_config=transport.config, ptv_transport=transport, presentation=presentation)

    assistant.side_effect = answer
    application = ask(enable(app()))
    assert not application.exception and transport.miss_count == 0
    snapshot = application.session_state[CAPTURES_KEY][0]
    call = snapshot["trace"]["tool_calls"][-1]
    assert call["arguments"]["limit"] == 3
    assert call["result"]["search_metadata"]["matches_returned"] == 2
    assert len(call["result"]["board"]["departures"]) == 2
    assert call["diagnostics"]["ordering"]["requested_count"] == 3
    assert call["diagnostics"]["timings"]["total_seconds"] >= 0
    assert snapshot["chat_turn"] == 1 and application.session_state["chat_messages"][1]["content"] == final
    assert snapshot["final_answer"] is None  # Compare on screen; do not export arbitrary prose.
    transport.assert_all_used()
    application.run()
    assert assistant.call_count == 1


@pytest.mark.parametrize("month,offset", [(1, "+11:00"), (7, "+10:00")])
def test_capture_time_is_melbourne_aware_with_dst(month, offset):
    snapshot = capture_snapshot(AgentTrace(), chat_turn=1,
        captured_at=datetime(2026, month, 1, tzinfo=timezone.utc))
    assert snapshot["captured_at_local"].endswith(offset)


def test_snapshot_is_independent_of_collector_and_retention_helpers_preserve_other_state():
    trace = AgentTrace()
    record(trace)
    snapshot = capture_snapshot(trace, chat_turn=1)
    trace.tool_calls.clear()
    assert len(snapshot["trace"]["tool_calls"]) == 1
    state = {"unrelated": True}
    retain_snapshot(state, snapshot)
    clear_captures(state)
    assert state == {"unrelated": True, CAPTURES_KEY: []}


def test_oversized_transport_details_are_compacted_without_losing_diagnostics():
    trace = AgentTrace()
    record(trace)
    trace.record_tool("search_stations", "large", {"query": "Richmond"},
                      {"ok": True, "stations": [{"stop_name": "x" * MAX_CAPTURE_BYTES}]})
    snapshot = capture_snapshot(trace, chat_turn=1)
    assert snapshot["trace_details_omitted"]
    assert snapshot["trace_omission_reason"] == "transport_details_exceeded_size_limit"
    assert snapshot["trace"]["tool_calls"][0]["diagnostics"] == DIAGNOSTICS
    assert snapshot["trace"]["tool_calls"][0]["result"]["search_metadata"]["matches_returned"] == 1
    assert "board" not in snapshot["trace"]["tool_calls"][0]["result"]
    assert len(snapshot_json(snapshot).encode("utf-8")) <= MAX_CAPTURE_BYTES


def test_oversized_or_non_json_trace_fails_closed_without_exception_text():
    trace = AgentTrace()
    record(trace)
    trace.tool_calls[0]["diagnostics"]["ordering_scope"] = "x" * MAX_CAPTURE_BYTES
    snapshot = capture_snapshot(trace, chat_turn=1)
    assert snapshot["trace"] is None and snapshot["trace_omission_reason"] == "trace_exceeded_size_limit"
    trace.tool_calls[0]["diagnostics"]["ordering_scope"] = float("nan")
    snapshot = capture_snapshot(trace, chat_turn=1)
    assert snapshot["trace"] is None and snapshot["trace_omission_reason"] == "trace_not_json_serializable"
    json.loads(snapshot_json(snapshot))


@pytest.mark.parametrize("header", ["Authorization: Bearer", "Authorization: Basic",
                                   "proxy-authorization: Bearer", "Authorization: Digest"])
def test_unconfigured_authorization_credentials_are_removed_by_shared_redaction(header):
    trace = AgentTrace()
    trace.record_tool("search_stations", "call", {"query": "Richmond"},
        {"ok": True, "stations": [{"stop_name": header + " unconfigured-private-token, nonce=also-private"}]})
    assert "unconfigured-private-token" not in json.dumps(trace.as_dict())
    encoded = snapshot_json(capture_snapshot(trace, chat_turn=1))
    assert "unconfigured-private-token" not in encoded and "also-private" not in encoded
