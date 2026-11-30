"""Session-local export helpers for the existing AgentTrace collector."""

from datetime import datetime
import json
from uuid import uuid4
from zoneinfo import ZoneInfo

from agent_trace import AgentTrace, redact_text


CAPTURES_KEY = "diagnostic_snapshots"
SELECTION_KEY = "diagnostic_request_selection"
MAX_CAPTURES = 5
MAX_CAPTURE_BYTES = 128 * 1024
_OMITTED_TEXT_FIELDS = frozenset({"query", "line_name", "clarification", "description"})
_ERROR_CODES = frozenset("""
    missing_configuration llm_api_error invalid_input incomplete_response empty_response
    fresh_data_required tool_round_limit multiple_tool_calls invalid_call_id
    agent_error ptv_api_error invalid_configuration_or_data unexpected_error
""".split())


def _export_fields(value):
    """Do not export free-text tool queries; reuse existing credential redaction.

    Trace records have already passed AgentTrace's field allowlist. Questions,
    answers and query echoes are intentionally absent, rather than trusting regex
    redaction to identify arbitrary private information. Long notice descriptions
    are also unnecessary for these execution diagnostics.
    """
    if isinstance(value, dict):
        return {key: _export_fields(item) for key, item in value.items() if key not in _OMITTED_TEXT_FIELDS}
    if isinstance(value, list):
        return [_export_fields(item) for item in value]
    return redact_text(value) if isinstance(value, str) else value


def snapshot_json(snapshot):
    return json.dumps(snapshot, indent=2, ensure_ascii=False, allow_nan=False)


def capture_snapshot(trace: AgentTrace, *, chat_turn: int, failure_category=None, captured_at=None):
    """Freeze a sanitized export, without arbitrary text or exception messages."""
    captured_at = captured_at or datetime.now(ZoneInfo("Australia/Melbourne"))
    if captured_at.tzinfo is None or captured_at.utcoffset() is None:
        raise ValueError("Capture timestamp must be timezone-aware")
    data = trace.as_dict()
    data["status"] = data["status"] if data["status"] in {"pending", "running", "completed", "failed"} else "unknown"
    data["error_code"] = data["error_code"] if data["error_code"] in _ERROR_CODES else None
    safe_error = (data["error_code"] or (failure_category if failure_category in _ERROR_CODES else "agent_error")) if failure_category else None
    snapshot = {
        "schema_version": 1, "request_id": uuid4().hex, "chat_turn": chat_turn,
        "captured_at_local": captured_at.astimezone(ZoneInfo("Australia/Melbourne")).isoformat(),
        "timezone": "Australia/Melbourne", "status": "failed" if failure_category else "completed",
        "error_category": safe_error, "question": None, "final_answer": None,
        "text_policy": "Question, answer, free-text tool queries and notice descriptions omitted; compare with the indicated chat turn.",
        "trace_details_omitted": False, "trace_omission_reason": None,
        "trace": _export_fields(data),
    }
    try:
        if len(snapshot_json(snapshot).encode("utf-8")) > MAX_CAPTURE_BYTES:
            # Keep validated arguments, outcomes, counters and destination timings;
            # discard bulky transport details without inventing an empty board.
            for call in snapshot["trace"]["tool_calls"]:
                call["result"] = {key: item for key, item in call["result"].items() if key in {
                    "ok", "error", "limit", "status", "reason", "search_metadata", "checked_at_utc"}}
            snapshot["trace_details_omitted"] = True
            snapshot["trace_omission_reason"] = "transport_details_exceeded_size_limit"
        if len(snapshot_json(snapshot).encode("utf-8")) > MAX_CAPTURE_BYTES:
            snapshot.update(trace=None, trace_details_omitted=True, trace_omission_reason="trace_exceeded_size_limit")
    except (TypeError, ValueError):
        snapshot.update(trace=None, trace_details_omitted=True, trace_omission_reason="trace_not_json_serializable")
    return snapshot


def retain_snapshot(state, snapshot):
    state[CAPTURES_KEY] = [*state.get(CAPTURES_KEY, []), snapshot][-MAX_CAPTURES:]


def clear_captures(state):
    state[CAPTURES_KEY] = []
    state.pop(SELECTION_KEY, None)
