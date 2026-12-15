"""Hopwise's passenger chat interface; transport logic stays in the existing agent."""

import json
import os
from copy import copy
from pathlib import Path

from pydantic import ValidationError
import streamlit as st

from agent import AgentError, answer_question_from_env
from agent_presentation import DepartureSnapshot, PresentationCollector
from agent_trace import AgentTrace
from app_safety import validate_startup
from conversation import ConversationState
from ptv import PTVRequestError, PTVTimeoutError
from safe_logging import report_failure
from operational_metrics import LLM_UNAVAILABLE_FAILURES, mark_failure, question_metrics
from usage_controls import QuestionRejected, SessionGuard, SUBMISSION_MESSAGES, UsageLimits
from streamlit_cards import render_board_footer, render_board_header, render_board_notices, render_train_details
from streamlit_diagnostics import (CAPTURES_KEY, SELECTION_KEY, capture_snapshot,
                                   clear_captures, retain_snapshot, snapshot_json)


CHAT_PLACEHOLDER = "Ask about your train journey..."
EXAMPLES = ('Examples: "Next train from Flinders Street to Blackburn?" · '
            '"Any disruptions on the Belgrave line?"')
CAPABILITY_NOTE = (
    "Hopwise currently supports journeys on one train. Planning train changes "
    "and verifying journey arrival times aren't available yet."
)
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
BRANDING_ALT = "Hopwise — Your guide to trains in Melbourne. Blue and green train illustration."


def _branding_asset(*names):
    """Prefer bundled derivatives, then approved originals; never fetch artwork."""
    return next((ASSETS_DIR / name for name in names if (ASSETS_DIR / name).is_file()), None)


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
    if view.services and not message.get("departure_context_incomplete", False):
        if message.get("response_intent") == "journey_disruptions":
            render_board_header(view)
            st.subheader("Disruption information")
            st.markdown(message["content"])
            st.subheader("Confirmed departures" if view.destination else "Departures")
            render_train_details(view, include_header=False)
        else:
            render_train_details(view)
    else:
        # Empty boards and mixed tool answers need their full narrative. Keep
        # structured warnings/check time visible without repeating a service list.
        render_board_header(view)
        st.markdown(message["content"])
        render_board_notices(view)
        render_board_footer(view)


def _diagnostic_controls():
    if os.environ.get("HOPWISE_SHOW_DEV_DIAGNOSTICS", "").strip().casefold() != "true":
        # Do not construct sidebar blocks or preserve an old enabled checkbox.
        clear_captures(st.session_state)
        st.session_state.pop("capture_agent_diagnostics", None)
        return False, None
    with st.sidebar.expander("Developer diagnostics"):
        capture = st.checkbox("Capture agent diagnostics", value=False, key="capture_agent_diagnostics")
        if not capture:
            clear_captures(st.session_state)
        st.caption("Session only. Latest five captures. Turning capture off or starting a new conversation clears them.")
        panel = st.container()
    return capture, panel


def _show_captures(panel):
    if panel is None:
        return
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
    guard = st.session_state.setdefault("submission_guard", SessionGuard())
    with st.container(horizontal=True, horizontal_alignment="right"):
        reset = st.button("New chat", key="new_conversation", type="secondary",
                          icon=":material/add:", width="content",
                          help="Clear this conversation and start fresh.")
    if reset:
        def clear_conversation(active):
            # Detach active work: it must not repopulate reset preferences.
            if active:
                st.session_state.conversation_state = ConversationState()
            else:
                conversation.reset()
            st.session_state.chat_messages = []
            clear_captures(st.session_state)
        guard.reset(clear_conversation)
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
            st.caption(CAPABILITY_NOTE)
    else:
        # At the page root, the same keyed widget is natively bottom-pinned.
        prompt = st.chat_input(CHAT_PLACEHOLDER, key="hopwise_chat_input")

    if reset or prompt is None:
        _show_captures(diagnostic_panel)
        return
    limits = UsageLimits.from_env()
    try:
        question = limits.question(prompt)
    except QuestionRejected as error:
        with question_metrics() as metrics:
            metrics.fail("invalid_input")
        st.info(str(error))
        _show_captures(diagnostic_panel)
        return

    submission, rejection = guard.begin(question, limits)
    if rejection:
        with question_metrics() as metrics:
            metrics.fail(rejection)
        st.info(SUBMISSION_MESSAGES[rejection])
        _show_captures(diagnostic_panel)
        return

    try:
        with question_metrics(request_id=submission.request_id):
            _execute_question(question, conversation, messages, capture, guard, submission)
    finally:
        # Runs for ordinary failures and Streamlit's BaseException interrupts.
        guard.finish(submission)
    _show_captures(diagnostic_panel)
    if empty:
        st.rerun()


def _execute_question(question, conversation, messages, capture, guard, submission):
    working_conversation = copy(conversation)
    chat_turn = len(messages) // 2 + 1
    trace = AgentTrace() if capture else None
    presentation = PresentationCollector()
    failure_category = None
    if not guard.publish(submission, lambda: messages.append({"role": "user", "content": question})):
        mark_failure("conversation_reset")
        return
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        try:
            with st.spinner("Checking train information and disruption notices..."):
                options = {"presentation": presentation}
                if trace is not None:
                    options["trace"] = trace
                answer = answer_question_from_env(question, conversation=working_conversation, **options)
        except Exception as error:
            llm_failure = error.llm_failure if isinstance(error, AgentError) else None
            failure_category = ("ptv_api_error" if isinstance(error, PTVRequestError) else
                                "invalid_configuration_or_data" if isinstance(error, ValueError) else
                                "agent_error" if isinstance(error, AgentError) else "unexpected_error")
            reference = report_failure(failure_category, error, request_id=submission.request_id)
            presentation.discard()
            if trace is not None and failure_category == "unexpected_error":
                trace.fail(failure_category)
            message = "Sorry, I couldn't retrieve train information right now. Please try again shortly."
            if llm_failure == "llm_rate_limit":
                message = "Hopwise is currently busy. Please try again shortly."
            elif llm_failure in LLM_UNAVAILABLE_FAILURES:
                message = ("Hopwise is temporarily unavailable. Please use the "
                           "[official public transport journey planner](https://transport.vic.gov.au/journey).")
            if failure_category == "unexpected_error":
                message += f" Reference: {reference}"
            mark_failure("unexpected_error" if failure_category == "unexpected_error" else
                         "configuration_error" if isinstance(error, ValueError) else
                         "ptv_timeout" if isinstance(error, PTVTimeoutError) else
                         "ptv_api_error" if isinstance(error, PTVRequestError) else llm_failure or "llm_api_error")
            message = {"role": "assistant", "content": message, "error": True}
        else:
            message = {"role": "assistant", "content": answer}
            if presentation.snapshot is not None:
                message["departure_view"] = presentation.snapshot.model_dump(mode="json")
                message["response_intent"] = presentation.response_intent
                if presentation.has_additional_results:
                    message["departure_context_incomplete"] = True
        def publish_turn():
            if not message.get("error"):
                for name in ("station_name", "destination_name", "departure_limit", "departure_window", "continuation", "pending_clarification"):
                    setattr(conversation, name, getattr(working_conversation, name))
            messages.append(message)
        if not guard.publish(submission, publish_turn):
            mark_failure("conversation_reset")
            return
        _render_message(message)

    if trace is not None:
        guard.publish(submission, lambda: retain_snapshot(st.session_state,
            capture_snapshot(trace, chat_turn=chat_turn, failure_category=failure_category)))


def main():
    favicon = _branding_asset("hopwise_favicon_32.png", "Hopwise Transit H Icon.png")
    banner = _branding_asset("hopwise_header.png", "hopwise_banner.png")
    st.set_page_config(page_title="Hopwise", page_icon=str(favicon) if favicon else None,
                       initial_sidebar_state="collapsed")
    if banner is not None:
        # Native responsive sizing preserves the complete artwork/aspect ratio.
        st.image(str(banner), width="stretch", alt=BRANDING_ALT)
    else:
        st.title("Hopwise")
        st.write("Your guide to trains in Melbourne")
    try:
        validate_startup()
    except Exception as error:
        reference = report_failure("startup_configuration_error", error)
        st.error(f"Hopwise is temporarily unavailable. Please try again later. Reference: {reference}")
    else:
        try:
            _show_ai_assistant()
        except Exception as error:
            reference = report_failure("unexpected_error", error)
            st.error(f"Something went wrong. Please try again later. Reference: {reference}")
    st.caption(
        "Source: Licensed from Public Transport Victoria under a "
        "[Creative Commons Attribution 4.0 International Licence](https://creativecommons.org/licenses/by/4.0/). "
        "Hopwise is an independent project, not endorsed by Transport Victoria. "
        "Train information may change. Questions are processed using OpenAI."
    )


if __name__ == "__main__":
    main()
