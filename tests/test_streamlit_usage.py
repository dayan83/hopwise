"""Session admission and telemetry through the passenger UI, entirely offline."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import socket
from unittest.mock import Mock

import httpx
import httpx2
import pytest
import streamlit as st
from streamlit.runtime.scriptrunner_utils.exceptions import StopException
from streamlit.testing.v1 import AppTest

import agent
import app_safety
from conversation import ConversationState, PendingClarification, DESTINATION_CLARIFICATION
from departure_continuation import ContinuationCursor, ServiceIdentity
from departure_time import DepartureWindow
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
import operational_metrics
from streamlit_diagnostics import CAPTURES_KEY
import usage_controls


ROOT = Path(__file__).resolve().parents[1]
QUESTION = "Next trains from Richmond?"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("UI usage safeguards must not load credentials or call live providers")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(agent.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(app_safety, "validate_startup", lambda: usage_controls.UsageLimits.from_env())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setenv("HOPWISE_MAX_QUESTION_CHARS", "2000")
    monkeypatch.setenv("HOPWISE_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "3")
    monkeypatch.setattr(usage_controls, "monotonic", lambda: 100.0)


@pytest.fixture
def events(monkeypatch, caplog):
    monkeypatch.setattr(operational_metrics.LOGGER, "handlers", [caplog.handler])
    return lambda: [json.loads(row.getMessage()) for row in caplog.records if row.name == "hopwise.metrics"]


@pytest.fixture
def assistant(monkeypatch):
    answer = Mock(return_value="Retrieved answer")
    monkeypatch.setattr(agent, "answer_question_from_env", answer)
    return answer


def app():
    result = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    assert not result.exception
    return result


def ask(application, question=QUESTION):
    application.chat_input[0].set_value(question).run()
    assert not application.exception
    return application


def test_excessive_question_has_clear_message_no_truncation_or_call(assistant, events):
    application = ask(app(), "private-question" * 200)
    assert "2,000 characters or fewer" in application.info[0].value
    assert application.session_state["chat_messages"] == []
    assistant.assert_not_called()
    event, = events()
    assert event["failure_category"] == "invalid_input" and event["openai_requests"] == event["ptv_requests"] == 0
    assert "private-question" not in json.dumps(event)


def test_invalid_output_limit_fails_startup_without_question_or_request(assistant, monkeypatch):
    monkeypatch.setenv("HOPWISE_MAX_OUTPUT_TOKENS", "private-invalid-cap")
    application = app()
    assert not application.chat_input
    assert "temporarily unavailable" in application.error[0].value
    assert "private-invalid-cap" not in application.error[0].value
    assistant.assert_not_called()


def test_duplicate_is_blocked_but_normal_followup_is_immediate(assistant, events):
    application = ask(app())
    original = list(application.session_state["chat_messages"])
    ask(application)
    assert assistant.call_count == 1
    assert application.session_state["chat_messages"] == original
    assert "just submitted" in application.info[0].value
    ask(application, "What about the next two?")
    assert assistant.call_count == 2 and len(application.chat_message) == 4
    for _ in range(2):
        application.run()
    assert assistant.call_count == 2 and len(events()) == 3
    assert events()[1]["failure_category"] == "duplicate_submission"


def test_same_question_can_retrieve_again_after_window(assistant, monkeypatch):
    application = ask(app())
    monkeypatch.setattr(usage_controls, "monotonic", lambda: 103.0)
    ask(application)
    assert assistant.call_count == 2 and len(application.chat_message) == 4


def test_active_request_blocks_overlap_even_after_reset(assistant, events):
    application = app()
    old = application.session_state["conversation_state"]
    old.station_name, old.destination_name, old.departure_limit = "Richmond", "Blackburn", 3
    guard = application.session_state["submission_guard"]
    lease, _ = guard.begin(QUESTION, usage_controls.UsageLimits(), now=100)
    ask(application, "Just the next two")
    assistant.assert_not_called()
    assert "still finishing" in application.info[0].value
    application.button(key="new_conversation").click().run()
    new = application.session_state["conversation_state"]
    assert new is not old and new.preferences() == ConversationState().preferences()
    old.station_name = "Stale result"  # Old worker cannot repopulate new context.
    assert new.station_name is None
    assert application.session_state["chat_messages"] == []
    assert not guard.publish(lease, lambda: application.session_state["chat_messages"].append({"role": "assistant", "content": "Stale"}))
    ask(application)
    assistant.assert_not_called()
    guard.finish(lease, now=100)
    ask(application)
    assistant.assert_called_once()
    assert all("Stale" not in row["content"] for row in application.session_state["chat_messages"])


def test_reset_clears_context_and_duplicate_history_without_affecting_other_state(assistant):
    application = ask(app())
    application.session_state["unrelated"] = {"keep": True}
    conversation = application.session_state["conversation_state"]
    conversation.station_name, conversation.destination_name, conversation.departure_limit = "Richmond", "Blackburn", 2
    boundary = datetime(2026, 11, 30, 5, tzinfo=timezone.utc)
    conversation.departure_window = DepartureWindow(start_utc=boundary, end_utc=boundary + timedelta(hours=8), strictly_after=True)
    departure_time = boundary + timedelta(minutes=3)
    conversation.continuation = ContinuationCursor(1162, 9002, conversation.departure_window, departure_time,
        frozenset({ServiceIdentity(1162, 2101, "synthetic-run", departure_time)}))
    conversation.pending_clarification = PendingClarification("destination", "journey_disruptions", "Richmond")
    saved_cursor = conversation.continuation
    application.run()
    assert conversation.continuation is saved_cursor and conversation.departure_window is not None
    assert assistant.call_count == 1
    application.button(key="new_conversation").click().run()
    assert application.session_state["conversation_state"] is conversation
    assert conversation.preferences() == ConversationState().preferences()
    assert conversation.departure_window is None and conversation.continuation is None
    assert conversation.pending_clarification is None
    assert application.session_state["unrelated"] == {"keep": True}
    assert application.session_state[CAPTURES_KEY] == []
    ask(application)
    assert assistant.call_count == 2


def test_separate_browser_sessions_do_not_share_admission_state(assistant):
    first, second = ask(app()), app()
    assert first.session_state["submission_guard"] is not second.session_state["submission_guard"]
    ask(second)
    assert assistant.call_count == 2
    ask(first)
    assert assistant.call_count == 2


def test_safe_error_metrics_and_followup_recovery(assistant, events):
    assistant.side_effect = [RuntimeError("private-sdk-key https://private.example?signature=private"), "Recovered"]
    application = ask(app())
    assert "couldn't retrieve" in application.error[0].value
    assert events()[0]["failure_category"] == "unexpected_error" and not events()[0]["success"]
    assert events()[0]["request_id"] in application.error[0].value
    ask(application, "Try again please")
    assert assistant.call_count == 2 and application.session_state["chat_messages"][-1]["content"] == "Recovered"
    assert events()[1]["success"]
    assert "private" not in json.dumps(events())


def test_old_worker_cannot_publish_answer_or_preferences_after_reset(assistant, events):
    def reset_during_work(question, *, conversation, presentation):
        guard = st.session_state.submission_guard

        def clear(active):
            assert active
            st.session_state.conversation_state = ConversationState()
            st.session_state.chat_messages = []
        guard.reset(clear)
        conversation.station_name = "Stale origin"
        conversation.pending_clarification = PendingClarification("destination", origin_name="Stale origin")
        return "Stale answer"

    assistant.side_effect = reset_during_work
    application = ask(app())
    assert application.session_state["chat_messages"] == []
    assert application.session_state["conversation_state"].station_name is None
    assert application.session_state["conversation_state"].pending_clarification is None
    assert not application.chat_message
    event, = events()
    assert event["failure_category"] == "conversation_reset" and not event["success"]
    assistant.assert_called_once()


def test_streamlit_interruption_releases_request_and_does_not_replay(assistant, events):
    assistant.side_effect = [StopException(), "Recovered"]
    application = ask(app())
    assert events()[0]["failure_category"] == "interrupted"
    application.run()
    assert assistant.call_count == 1
    ask(application, "Try again please")
    assert assistant.call_count == 2 and application.session_state["chat_messages"][-1]["content"] == "Recovered"
    assert events()[1]["success"]


def test_clarification_is_published_between_chat_turns_with_fresh_fixture_backed_journey(assistant):
    scripts = iter([
        [{"tool": "search_stations", "arguments": {"query": "Ringwood"}},
         {"tool": "get_departures_with_disruptions", "arguments": {"stop_id": 5001, "limit": 5}},
         {"answer": "Fresh Ringwood departures."}],
        [{"answer": DESTINATION_CLARIFICATION}],
        [{"tool": "search_stations", "arguments": {"query": "Ringwood"}},
         {"tool": "search_stations", "arguments": {"query": "Flinders Street"}},
         {"tool": "get_departures_to_destination", "arguments": {
             "origin_stop_id": 5001, "destination_stop_id": 9001, "limit": 5}},
         {"answer": "The Ringwood lift access notice is associated; specific train impact is unknown."}],
    ])
    transports = []
    def answer(question, *, conversation, presentation):
        transport = FixtureTransport.from_file(ROOT / "tests/fixtures/station_clarification.json")
        transports.append(transport)
        with transport.reference_time():
            return agent.answer_question(question, client=ScriptedClient(next(scripts)), model="scripted",
                conversation=conversation, presentation=presentation, ptv_config=transport.config, ptv_transport=transport)
    assistant.side_effect = answer
    first, second = app(), app()
    ask(first, "What are the next trains from Ringwood?")
    ask(first, "Are there any disruptions and how will they affect my journey if I'm going to the city?")
    state = first.session_state["conversation_state"]
    assert state.pending_clarification == PendingClarification("destination", "journey_disruptions", "Ringwood")
    assert second.session_state["conversation_state"].pending_clarification is None
    first.run()
    assert assistant.call_count == 2  # Rerun cannot resubmit the clarification.
    ask(first, "Flinders Street")
    assert state.station_name == "Ringwood" and state.destination_name == "Flinders Street"
    assert state.pending_clarification is None
    assert first.session_state["chat_messages"][-1]["departure_view"]["destination"]["stop_name"] == "Flinders Street"
    assert first.session_state["chat_messages"][-1]["departure_view"]["requested_count"] == 3
    assert first.session_state["chat_messages"][-1]["response_intent"] == "journey_disruptions"
    last = first.chat_message[-1]
    assert "Disruption information" in [item.value for item in last.subheader]
    assert "Confirmed departures" in [item.value for item in last.subheader]
    assert "The Ringwood lift access notice is associated; specific train impact is unknown." in [item.value for item in last.markdown]
    assert state.departure_limit is None  # The default three is not an explicit preference.
    assert [sum(item.match_counts) for item in transports] == [2, 0, 4]
    assert all(item.miss_count == 0 for item in transports)
    first.button(key="new_conversation").click().run()
    assert state.pending_clarification is None and state.station_name is None
    assert assistant.call_count == 3


@pytest.mark.parametrize("error", [RuntimeError("synthetic failure"), StopException()])
def test_failed_or_interrupted_worker_cannot_publish_changed_clarification(assistant, error):
    application = app()
    state = application.session_state["conversation_state"]
    original = PendingClarification("destination", "journey_disruptions", "Ringwood")
    state.station_name, state.pending_clarification = "Ringwood", original
    def fail(question, *, conversation, presentation):
        assert conversation is not state
        conversation.pending_clarification = PendingClarification("origin")
        raise error
    assistant.side_effect = fail
    ask(application, "Flinders Street")
    assert state.pending_clarification is original and state.station_name == "Ringwood"
    application.run()
    assert assistant.call_count == 1


def test_ui_records_real_fixture_counts_without_tracing_or_extra_calls(assistant, events):
    transport = FixtureTransport.from_file(ROOT / "evals/fixtures/richmond_30_seconds_late.json")
    client = ScriptedClient([
        {"tool": "search_stations", "arguments": {"query": "Richmond"}},
        {"tool": "get_departures_with_disruptions", "arguments": {"stop_id": 1101, "limit": 5}},
        {"answer": "Estimated 9:58 am. Platform 9."},
    ])

    def answer(question, *, conversation, presentation):
        with transport.reference_time():
            return agent.answer_question(question, client=client, model="scripted", conversation=conversation,
                presentation=presentation, ptv_config=transport.config, ptv_transport=transport)

    assistant.side_effect = answer
    application = ask(app())
    transport.assert_all_used()
    assert transport.match_counts == (1, 1) and transport.miss_count == 0
    assert not application.tabs
    assert not application.chat_message[1].expander
    assert application.session_state["chat_messages"][-1]["departure_view"]
    assert not application.checkbox and not application.sidebar.children
    event, = events()
    assert event["openai_requests"] == 3 and event["ptv_requests"] == 2 and event["tool_calls"] == 2
    assert event["input_tokens"] is None and event["success"]
    assert "hopwise_question" not in " ".join(item.value for item in application.markdown)
    application.run()
    assert len(events()) == 1 and assistant.call_count == 1
