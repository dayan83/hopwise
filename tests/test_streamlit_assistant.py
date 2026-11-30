from contextlib import contextmanager
from pathlib import Path
import socket
from unittest.mock import ANY, Mock, call

import httpx
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import agent
import app_safety
import departure_service
import ptv
from conversation import ConversationState
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient


APP_PATH = Path(__file__).resolve().parents[1] / "streamlit_app.py"
QUESTION = "What are the next trains from Richmond, and are there any disruptions?"
ANSWER = "Retrieved train information and associated notices."
BACKEND_SEARCH = ptv.search_stations
BACKEND_DEPARTURES = departure_service.get_departures_with_disruptions


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "0")
    def forbidden(*args, **kwargs):
        pytest.fail("UI tests must not load credentials, construct live clients or use the network")

    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(app_safety, "validate_startup", lambda: None)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(ptv.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def assistant(monkeypatch):
    answer = Mock(return_value=ANSWER)
    monkeypatch.setattr(agent, "answer_question_from_env", answer)
    return answer


@pytest.fixture(autouse=True)
def services(monkeypatch):
    # No second retrieval path is introduced by the passenger screen.
    search, departures = Mock(), Mock()
    monkeypatch.setattr(ptv, "search_stations", search)
    monkeypatch.setattr(departure_service, "get_departures_with_disruptions", departures)
    return search, departures


def app():
    return AppTest.from_file(str(APP_PATH), default_timeout=10).run()


def ask(application, question=QUESTION):
    return application.chat_input[0].set_value(question).run()


def test_empty_page_has_inline_input_and_only_informational_examples(assistant, services):
    application = app()
    assert not application.exception
    assert application.title[0].value == "Hopwise"
    assert [heading.value for heading in application.subheader] == ["Your Melbourne train assistant"]
    assert "Ask about upcoming trains, destinations and disruptions." in [item.value for item in application.markdown]
    assert len(application.chat_input) == 1
    chat = application.chat_input[0]
    assert chat.proto.placeholder == "Ask about your train journey..."
    assert not chat.proto.is_auto_positioned_at_bottom
    assert chat in application.main.get("chat_input")
    assert len(application.main.caption) == 2  # Examples plus source/disclosure footer.
    assert "Flinders Street to Blackburn?" in application.main.caption[0].value
    assert "Any disruptions on the Belgrave line?" in application.main.caption[0].value
    assert [button.label for button in application.button] == ["New conversation"]
    assert application.button[0].proto.type == "tertiary"
    assert not application.main.expander and not application.text_input and not application.selectbox
    assert [item.label for item in application.sidebar.expander] == ["Developer diagnostics"]
    assert application.checkbox[0].label == "Capture agent diagnostics" and not application.checkbox[0].value
    assert not application.get("form") and not application.dataframe
    assert not application.chat_message
    assert application.session_state["chat_messages"] == []
    for _ in range(2):
        application.run()
    assistant.assert_not_called()
    for service in services:
        service.assert_not_called()


def test_first_submission_moves_input_to_bottom_and_preserves_exact_answer_once(assistant):
    answer = "**Estimated departure:** 2026-11-28 10:00:30 AEDT; scheduled 10:00:00.\n\n- Platform 9"
    assistant.return_value = answer
    application = app()
    widget_id = application.chat_input[0].proto.id
    ask(application, "  " + QUESTION + "  ")
    assert not application.exception
    assert application.chat_input[0].proto.is_auto_positioned_at_bottom
    assert application.chat_input[0].proto.id == widget_id
    assert all(not item.value.startswith("Examples:") for item in application.main.caption)
    expected = [{"role": "user", "content": QUESTION}, {"role": "assistant", "content": answer}]
    assert application.session_state["chat_messages"] == expected
    assert [message.name for message in application.chat_message] == ["user", "assistant"]
    assert [message.markdown[0].value for message in application.chat_message] == [QUESTION, answer]
    for _ in range(2):
        application.run()
        assert application.session_state["chat_messages"] == expected
        assert len(application.chat_message) == 2
    assistant.assert_called_once_with(QUESTION, conversation=application.session_state["conversation_state"], presentation=ANY)


def test_follow_ups_keep_history_and_origin_destination_count_context(assistant):
    snapshots = []
    first, follow_up = "Next train from Richmond to Blackburn?", "Just the next two"

    def answer(question, *, conversation, presentation):
        snapshots.append(conversation.preferences())
        if question == first:
            conversation.station_name, conversation.destination_name, conversation.departure_limit = "Richmond", "Blackburn", 1
        else:
            assert question == follow_up
            conversation.departure_limit = 2
        return ANSWER

    assistant.side_effect = answer
    application = ask(app(), first)
    ask(application, follow_up)
    assert not application.exception
    conversation = application.session_state["conversation_state"]
    assert snapshots == [{"station_name": None, "departure_limit": None},
                         {"station_name": "Richmond", "departure_limit": 1, "destination_name": "Blackburn"}]
    assert conversation.preferences() == {"station_name": "Richmond", "departure_limit": 2, "destination_name": "Blackburn"}
    assert assistant.call_args_list == [call(first, conversation=conversation, presentation=ANY),
                                        call(follow_up, conversation=conversation, presentation=ANY)]
    assert len(application.chat_message) == 4
    assert application.chat_input[0].proto.is_auto_positioned_at_bottom
    application.run()
    assert assistant.call_count == 2


@pytest.mark.parametrize("simultaneous_input", [False, True])
def test_reset_returns_to_inline_without_submission_or_unrelated_state_loss(assistant, simultaneous_input):
    application = ask(app())
    widget_id = application.chat_input[0].proto.id
    conversation = application.session_state["conversation_state"]
    conversation.station_name, conversation.destination_name, conversation.departure_limit = "Richmond", "Blackburn", 2
    application.session_state["unrelated"] = {"keep": True}
    application.session_state["selected_stop_id"] = 1162
    if simultaneous_input:
        application.chat_input[0].set_value("This must not be submitted")
    application.button(key="new_conversation").click().run()
    assert not application.exception
    assert application.session_state["conversation_state"] is conversation
    assert conversation.station_name is conversation.destination_name is conversation.departure_limit is None
    assert application.session_state["chat_messages"] == [] and not application.chat_message
    assert not application.chat_input[0].proto.is_auto_positioned_at_bottom
    assert application.chat_input[0].proto.id == widget_id
    assert application.session_state["unrelated"] == {"keep": True}
    assert application.session_state["selected_stop_id"] == 1162
    application.run()
    assert assistant.call_count == 1
    ask(application, "What about the next two?")
    assert assistant.call_count == 2 and len(application.chat_message) == 2
    assert application.chat_input[0].proto.is_auto_positioned_at_bottom


def test_reset_while_already_empty_does_not_request_data(assistant, services):
    application = app()
    application.button(key="new_conversation").click().run()
    application.run()
    assert not application.exception
    assert application.session_state["chat_messages"] == []
    assert not application.chat_input[0].proto.is_auto_positioned_at_bottom
    assistant.assert_not_called()
    for service in services:
        service.assert_not_called()


@pytest.mark.parametrize("question", ["", "   "])
def test_blank_input_keeps_inline_layout_and_does_not_call_agent(assistant, question):
    application = ask(app(), question)
    assert not application.exception
    assert application.session_state["chat_messages"] == []
    assert not application.chat_input[0].proto.is_auto_positioned_at_bottom
    assistant.assert_not_called()


@pytest.mark.parametrize("error", [agent.AgentError("private-test-secret"), ptv.PTVRequestError("private-test-secret"), ValueError("private-test-secret")])
def test_errors_stay_safe_and_do_not_retry_during_layout_change_or_reruns(assistant, error):
    assistant.side_effect = error
    application = ask(app())
    assert not application.exception
    assert application.chat_input[0].proto.is_auto_positioned_at_bottom
    message = application.chat_message[1].error[0].value
    assert "couldn't retrieve train information" in message
    assert "Quick station lookup" not in message
    assert application.session_state["chat_messages"][-1] == {"role": "assistant", "content": message, "error": True}
    assert "private-test-secret" not in repr(application.session_state["chat_messages"])
    application.run()
    assistant.assert_called_once_with(QUESTION, conversation=application.session_state["conversation_state"], presentation=ANY)


def test_error_recovery_preserves_messages_without_replaying_failed_question(assistant):
    assistant.side_effect = [agent.AgentError("Unavailable"), ANSWER]
    application = ask(app())
    ask(application, "Try again")
    assert not application.exception
    assert len(application.chat_message) == 4 and len(application.error) == 1
    assert application.session_state["chat_messages"][-1] == {"role": "assistant", "content": ANSWER}
    application.run()
    assert assistant.call_count == 2


def test_browser_sessions_remain_isolated_with_independent_input_positions(assistant):
    first = ask(app())
    first_context = first.session_state["conversation_state"]
    first_context.station_name, first_context.destination_name, first_context.departure_limit = "Richmond", "Blackburn", 2
    second = app()
    assert not second.exception
    assert second.session_state["chat_messages"] == []
    assert not second.chat_input[0].proto.is_auto_positioned_at_bottom
    assert first.chat_input[0].proto.is_auto_positioned_at_bottom
    assert second.session_state["conversation_state"] is not first_context
    assert second.session_state["conversation_state"].destination_name is None
    second.button(key="new_conversation").click().run()
    assert first_context.destination_name == "Blackburn" and first_context.departure_limit == 2
    assert len(first.session_state["chat_messages"]) == 2
    assistant.assert_called_once_with(QUESTION, conversation=first_context, presentation=ANY)


def test_progress_indicator_wraps_existing_agent_call(monkeypatch, assistant):
    real_spinner = st.spinner
    active = []

    @contextmanager
    def track_spinner(text, *args, **kwargs):
        active.append(text)
        try:
            with real_spinner(text, *args, **kwargs):
                yield
        finally:
            active.pop()

    def answer(question, *, conversation, presentation):
        assert active == ["Checking train information and disruption notices..."]
        assert isinstance(conversation, ConversationState)
        return ANSWER

    monkeypatch.setattr(st, "spinner", track_spinner)
    assistant.side_effect = answer
    application = ask(app())
    assert not application.exception and not active
    assert application.session_state["chat_messages"][-1]["content"] == ANSWER


def test_chat_still_reaches_existing_station_and_departure_services_with_fixed_http(assistant, services):
    fixture_path = APP_PATH.parent / "evals" / "fixtures" / "richmond_departures.json"
    transport = FixtureTransport.from_file(fixture_path)
    services[0].side_effect = BACKEND_SEARCH
    services[1].side_effect = BACKEND_DEPARTURES
    client = ScriptedClient([
        {"tool": "search_stations", "arguments": {"query": "Richmond"}},
        {"tool": "get_departures_with_disruptions", "arguments": {"stop_id": 1101, "limit": 5}},
        {"answer": ANSWER},
    ])

    def answer(question, *, conversation, presentation):
        with transport.reference_time():
            return agent.answer_question(question, client=client, model="scripted", conversation=conversation,
                                         ptv_config=transport.config, ptv_transport=transport, presentation=presentation)

    assistant.side_effect = answer
    application = ask(app())
    assert not application.exception
    transport.assert_all_used()
    assert transport.match_counts == (1, 1) and transport.miss_count == 0
    services[0].assert_called_once_with("Richmond", transport.config, transport=transport)
    services[1].assert_called_once_with(1101, max_results=5, config=transport.config, transport=transport)
    assert application.session_state["conversation_state"].station_name == "Richmond"
    assert application.session_state["chat_messages"][-1]["content"] == ANSWER
    application.run()
    assert assistant.call_count == 1 and transport.match_counts == (1, 1)
