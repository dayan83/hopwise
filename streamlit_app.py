"""Hopwise's passenger chat interface; transport logic stays in the existing agent."""

import json

from pydantic import ValidationError
import streamlit as st

from agent import AgentError, answer_question_from_env
from agent_presentation import DepartureSnapshot, PresentationCollector
from agent_trace import AgentTrace
from conversation import ConversationState
from ptv import PTVRequestError
from streamlit_cards import render_train_details
from streamlit_diagnostics import (CAPTURES_KEY, SELECTION_KEY, capture_snapshot,
                                   clear_captures, retain_snapshot, snapshot_json)


CHAT_PLACEHOLDER = "Ask about your train journey..."
EXAMPLES = ('Examples: "Next train from Flinders Street to Blackburn?" · '
            '"Any disruptions on the Belgrave line?"')


def _render_message(message):
    if message.get("error"):
        st.error(message["content"])
        return
    view = None
    if message["role"] == "assistant" and isinstance(message.get("departure_view"), dict):
        try:
            # JSON validation restores aware timestamps and immutable tuples.
            view = DepartureSnapshot.model_validate_json(json.dumps(message["departure_view"]))
        except (ValidationError, TypeError, ValueError):
            pass  # Legacy or invalid saved views retain their ordinary text answer.
    if view is None:
        st.markdown(message["content"])
        return
    answer_tab, details_tab = st.tabs(["Answer", "Train details"])
    with answer_tab:
        st.markdown(message["content"])
    with details_tab:
        render_train_details(view)


def _diagnostic_controls():
    with st.sidebar.expander("Developer diagnostics"):
        capture = st.checkbox("Capture agent diagnostics", value=False, key="capture_agent_diagnostics")
        if not capture:
            clear_captures(st.session_state)
        st.caption("Session only. Latest five captures. Turning capture off or starting a new conversation clears them.")
        panel = st.container()
    return capture, panel


def _show_captures(panel):
    with panel:
        captures = st.session_state.get(CAPTURES_KEY, [])
        if not captures:
            st.caption("No captured trace available.")
            return
        by_id = {item["request_id"]: item for item in reversed(captures)}
        selected = st.selectbox("Captured request", list(by_id), key=SELECTION_KEY,
            format_func=lambda request_id: f"Chat turn {by_id[request_id]['chat_turn']} · {by_id[request_id]['captured_at_local']} · {by_id[request_id]['status']}")
        snapshot = by_id[selected]
        st.caption("Question and answer text are omitted. Compare this trace with the indicated chat turn.")
        if snapshot["trace_details_omitted"]:
            st.caption("Some trace details were omitted to keep the export bounded. See trace_omission_reason.")
        st.download_button("Download sanitized trace", snapshot_json(snapshot),
            file_name=f"hopwise-{snapshot['request_id']}.json", mime="application/json",
            key=f"download_trace_{selected}", on_click="ignore")


def _show_ai_assistant():
    conversation = st.session_state.setdefault("conversation_state", ConversationState())
    reset = st.button("New conversation", key="new_conversation", type="tertiary")
    if reset:
        conversation.reset()
        st.session_state.chat_messages = []
        clear_captures(st.session_state)
    capture, diagnostic_panel = _diagnostic_controls()
    messages = st.session_state.setdefault("chat_messages", [])
    empty = not messages

    for message in messages:
        with st.chat_message(message["role"]):
            _render_message(message)

    if empty:
        # Streamlit renders chat input inline inside a layout container.
        with st.container():
            prompt = st.chat_input(CHAT_PLACEHOLDER, key="hopwise_chat_input")
            st.caption(EXAMPLES)
    else:
        # At the page root, the same keyed widget is natively bottom-pinned.
        prompt = st.chat_input(CHAT_PLACEHOLDER, key="hopwise_chat_input")

    if reset or prompt is None:
        _show_captures(diagnostic_panel)
        return
    question = prompt.strip()
    if not question:
        st.info("Enter a question to ask Hopwise.")
        _show_captures(diagnostic_panel)
        return

    chat_turn = len(messages) // 2 + 1
    trace = AgentTrace() if capture else None
    presentation = PresentationCollector()
    failure_category = None
    messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        try:
            with st.spinner("Checking train information and disruption notices..."):
                options = {"presentation": presentation}
                if trace is not None:
                    options["trace"] = trace
                answer = answer_question_from_env(question, conversation=conversation, **options)
        except (AgentError, PTVRequestError, ValueError) as error:
            failure_category = ("ptv_api_error" if isinstance(error, PTVRequestError) else
                                "invalid_configuration_or_data" if isinstance(error, ValueError) else "agent_error")
            message = "Sorry, I couldn't retrieve train information right now. Please try again shortly."
            messages.append({"role": "assistant", "content": message, "error": True})
            st.error(message)
        else:
            message = {"role": "assistant", "content": answer}
            if presentation.snapshot is not None:
                message["departure_view"] = presentation.snapshot.model_dump(mode="json")
            messages.append(message)
            _render_message(message)

    if trace is not None:
        retain_snapshot(st.session_state, capture_snapshot(trace, chat_turn=chat_turn,
                                                          failure_category=failure_category))
    _show_captures(diagnostic_panel)
    if empty:
        # The submission is a one-shot widget event. Redisplay the saved reply
        # with bottom-pinned input, without queuing or repeating the agent call.
        st.rerun()


def main():
    st.set_page_config(page_title="Hopwise")
    st.title("Hopwise")
    st.subheader("Your Melbourne train assistant")
    st.write("Ask about upcoming trains, destinations and disruptions.")
    _show_ai_assistant()


if __name__ == "__main__":
    main()
