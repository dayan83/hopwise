"""Optional, credential-safe snapshots of agent tool executions."""

from copy import deepcopy
from dataclasses import dataclass, field
import os
import re
from typing import get_args

from destination_diagnostics import UNKNOWN_REASONS
from models import IncompleteSubreason, IncompletePhase, IncompleteContext


# Only these existing tool-result fields can enter a trace. In particular, URLs,
# error messages, SDK objects and configuration objects are never copied.
_RESULT_FIELDS = frozenset("""
    ok error code stations query stop_id stop_name stop_suburb route_type limit
    line_name line matches notices disruption route_scope status_group date_relation clarification
    relevance_category relevance_reason impact_kind focus_line_names explicit_access_warning
    presentation_priority retrieved_at_local
    departure_window start_utc end_utc strictly_after time_filter_metadata source_records unverifiable_times complete_timetable
    timezone retrieved_at_utc board departures departure route_id route_name
    run_ref destination_name service_label direction_id scheduled_departure_utc
    line_label travel_direction direction_label direction_evidence direction_reference_version reported_final_stop_name
    estimated_departure_utc platform_number disruption_ids scheduled_local
    estimated_local departure_time_description delay_seconds delay_status delay_description
    passenger_delay_description
    associated_disruptions unresolved_disruption_ids
    contextual_notices route_notices disruption_id title description
    disruption_status disruption_type from_date to_date last_updated
    from_date_local to_date_local last_updated_local routes stops source_groups
    relevance temporal_status temporal_unknown_reason reference_departure_utc
    reference_time_source location_status boarding_stop_id affected_stop_ids
    origin_stop_id destination_stop_id origin destination status reason search_metadata checked_at_utc
    ordering_scope passenger_search_description candidate_limit max_pattern_requests candidates_received candidates_examined
    pattern_requests patterns_fetched pattern_cache_hits pattern_budget_skips confirmed_matches
    confirmed_non_matches unknown_verifications past_excluded duplicates_excluded matches_returned
    candidate_limit_reached pattern_request_limit_reached search_limit_reached
    patterns_verified intentionally_unchecked matches_lost_to_freshness freshness_restarts
    ordering_confidence source_coverage algorithm_version
    departure_retrieval_succeeded departure_records_received records_after_client_window candidates_considered
    eligible_candidates unique_candidate_identities unique_eligible_identities unidentified_candidates
    duplicate_records conflicting_records conflicting_identities invalid_source_candidates invalid_excluded
    client_window_excluded service_window_excluded candidate_window_excluded provider_remainder_count
    unknown_by_reason eligible_budget_skips eligible_prefix_skips ordering cutoff_utc earlier tied later untimed timed_without_cutoff
    requested_count returned_count requested_count_fulfilled prefix_resolved_within_window relevant_unknowns
    global_ordering_established timings initial_departure_retrieval_seconds pattern_processing_seconds
    final_processing_seconds total_seconds
    outside_selection_unknowns preselection outside_selection_unknown_by_reason outside_selection_became_past
    selection_version raw_records parsed_records malformed_records timed_records unorderable_records
    unique_identities duplicate_excluded malformed_excluded unverifiable_excluded unorderable_excluded
    selected_candidates usable_records timed_window_excluded unorderable_outside_selection tied_window_excluded
    selection_cutoff_utc coverage_scope upstream_complete time_window_excluded
    incomplete_pattern_evidence scope candidate_outcomes annotated_outcomes
    subreason_counts phase_counts evidence_context_counts
    pattern_budget configured_policy initial_request_limit maximum_request_limit extension_time_allowance_seconds
    initial_requests_attempted additional_requests_attempted total_pattern_requests extension_triggered
    extension_decision_reason extension_end_reason extension_time_limit_reached
    confirmed_matches_before_extension confirmed_matches_after_extension remaining_unknown_by_reason total_service_seconds
""".split())
_TOOL_NAMES = {"search_stations", "get_departures_with_disruptions", "get_departures_to_destination", "get_line_disruptions"}
_CREDENTIAL_VARIABLES = ("OPENAI_API_KEY", "PTV_API_KEY", "PTV_DEV_ID", "PTV_BASE_URL")
_URL = re.compile(r"(?:https?://|www\.|/v3/)[^\s<>\"']+", re.IGNORECASE)
_CREDENTIAL = re.compile(
    r"\b(?:proxy[-_]authorization|authorization)\s*[:=][^\r\n]*|"
    r"\b(?:[\w-]*api[_-]?key|access[_-]?token|signature|devid|ptv_dev_id)"
    r"\s*[:=]\s*[^\s,;<>]+|\bBearer\s+[^\s,;<>]+|\bsk-[\w-]+",
    re.IGNORECASE,
)


def _text(value: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        if secret.isdecimal():
            # Avoid replacing digits inside unrelated timestamps or identifiers.
            value = re.sub(r"(?<!\w)" + re.escape(secret) + r"(?!\w)", "[REDACTED]", value)
        else:
            value = value.replace(secret, "[REDACTED]")
    return _CREDENTIAL.sub("[REDACTED]", _URL.sub("[URL omitted]", value))


def _redaction_values(secrets):
    return tuple(sorted({
        value for value in (*secrets, *(os.environ.get(key) for key in _CREDENTIAL_VARIABLES))
        if isinstance(value, str) and value
    }, key=len, reverse=True))


def redact_text(value: str, *, secrets=()) -> str:
    """Apply the trace redaction policy to other explicitly selected output text."""
    return _text(value, _redaction_values(secrets))


_COUNT_KEYS = {
    "unknown_by_reason": UNKNOWN_REASONS,
    "outside_selection_unknown_by_reason": UNKNOWN_REASONS,
    "remaining_unknown_by_reason": UNKNOWN_REASONS,
    "subreason_counts": frozenset(get_args(IncompleteSubreason)),
    "phase_counts": frozenset(get_args(IncompletePhase)),
    "evidence_context_counts": frozenset(get_args(IncompleteContext)),
}


def _snapshot(value, secrets: tuple[str, ...], *, route_map: bool = False, count_keys=None):
    if isinstance(value, dict):
        if count_keys is not None:
            return {key: item for key, item in value.items()
                    if key in count_keys and type(item) is int and item >= 0}
        return {
            key: _snapshot(item, secrets, route_map=key == "route_notices",
                           count_keys=_COUNT_KEYS.get(key))
            for key, item in value.items()
            if isinstance(key, str) and (
                key.isdecimal() if route_map else key in _RESULT_FIELDS)
        }
    if isinstance(value, list):
        return [_snapshot(item, secrets) for item in value]
    if isinstance(value, str):
        return _text(value, secrets)
    if value is None or type(value) in (bool, int, float):
        return value
    return None


@dataclass
class AgentTrace:
    """One execution's snapshots; never included in the LLM conversation.

    Constructing a collector enables tracing only when it is explicitly passed to
    the agent. Snapshots are independent of the original tool results. No files,
    transcripts, SDK diagnostics or credentials are retained automatically.
    """

    tool_calls: list[dict] = field(default_factory=list)
    status: str = "pending"
    error_code: str | None = None

    def reset(self):
        self.tool_calls.clear()
        self.status = "running"
        self.error_code = None

    def fail(self, code: str):
        self.status = "failed"
        self.error_code = code

    def record_tool(self, name: str, call_id: str, arguments: dict | None,
                    result: dict, *, secrets=(), diagnostics: dict | None = None):
        # Collect redaction values at capture time, after any .env loading. They
        # are used transiently and never stored on the trace object.
        secrets = _redaction_values(secrets)
        self.tool_calls.append({
            "sequence": len(self.tool_calls) + 1,
            "tool_name": name if isinstance(name, str) and name in _TOOL_NAMES else "[unknown tool]",
            "call_id": _text(call_id, secrets),
            "arguments": _snapshot(arguments, secrets),
            "ok": result.get("ok") is True,
            "result": _snapshot(result, secrets),
        })
        if name == "get_departures_to_destination" and diagnostics is not None:
            self.tool_calls[-1]["diagnostics"] = _snapshot(diagnostics, secrets)

    def as_dict(self) -> dict:
        return deepcopy({"status": self.status, "error_code": self.error_code,
                         "tool_calls": self.tool_calls})
