"""Validated PTV departures, disruptions and stopping-pattern evidence."""

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field


Identifier = Annotated[int, Field(strict=True, ge=0)]


def _timestamp_input(value):
    if value is None or value == "":
        return None
    if not isinstance(value, (str, datetime)):
        raise ValueError("Expected an ISO 8601 timestamp or aware datetime")
    return value


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(timezone.utc) if value is not None else None


OptionalTimestamp = Annotated[
    AwareDatetime | None, BeforeValidator(_timestamp_input), AfterValidator(_utc)
]


class APIModel(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class Departure(APIModel):
    stop_id: Identifier | None = None
    route_id: Identifier | None = None
    route_name: str | None = None
    run_ref: str | None = None
    # PTV run destination name; separate from the requested stop, direction_id
    # and stopping-pattern final_stop_id. Not an observation of a train headsign.
    destination_name: str | None = None
    direction_id: Identifier | None = None
    scheduled_departure_utc: OptionalTimestamp = None
    estimated_departure_utc: OptionalTimestamp = None
    platform_number: str | None = None
    # None means association information was omitted; [] means no IDs were listed.
    disruption_ids: list[Identifier] | None = None


class Disruption(APIModel):
    disruption_id: Identifier | None = None
    title: str | None = None
    description: str | None = None
    disruption_status: str | None = None
    disruption_type: str | None = None
    from_date: OptionalTimestamp = None
    to_date: OptionalTimestamp = None
    last_updated: OptionalTimestamp = None
    routes: list[dict] | None = None
    stops: list[dict] | None = None
    url: str | None = None
    source_groups: list[str] = Field(default_factory=list)


class TrainRoute(APIModel):
    route_id: Identifier
    route_name: str = Field(min_length=1)
    route_type: Literal[0]


class LineDisruptionNotice(APIModel):
    disruption: Disruption
    route_scope: Literal["explicit_route_match", "other_routes_listed", "unspecified"]
    status_group: Literal["current", "planned", "other"]
    date_relation: Literal["before_window", "within_window", "after_window", "unknown", "invalid_window"]
    temporal_status: Literal["active", "upcoming", "ended", "timing_unknown"] = "timing_unknown"
    relevance_category: Literal["direct_line", "station_access", "connecting_service", "contextual", "uncertain"] = "uncertain"
    relevance_reason: str = "insufficient_evidence"
    impact_kind: Literal["cancellation", "replacement_buses", "major_delay", "service_change", "access", "unspecified"] = "unspecified"
    focus_line_names: list[str] = Field(default_factory=list)
    explicit_access_warning: bool = False
    presentation_priority: int = 80


class LineDisruptions(APIModel):
    line_name: str
    status: Literal["resolved", "no_records", "unknown_line", "ambiguous_line"]
    line: TrainRoute | None = None
    matches: list[TrainRoute] = Field(default_factory=list)
    notices: list[LineDisruptionNotice] = Field(default_factory=list)
    retrieved_at_utc: OptionalTimestamp = None
    clarification: str | None = None


class DeparturesResponse(APIModel):
    departures: list[Departure] = Field(default_factory=list)
    disruptions: list[Disruption] = Field(default_factory=list)
    source_departure_count: Identifier | None = Field(default=None, exclude=True)


class DepartureWithDisruptions(APIModel):
    departure: Departure
    associated_disruptions: list[Disruption] = Field(default_factory=list)
    unresolved_disruption_ids: list[Identifier] = Field(default_factory=list)


class DepartureBoard(APIModel):
    stop_id: Identifier
    time_filter_unknowns: Identifier = Field(default=0, exclude=True)
    departures: list[DepartureWithDisruptions] = Field(default_factory=list)
    # Unlinked records from expansion have stop/route context, not a trip association.
    contextual_notices: list[Disruption] = Field(default_factory=list)
    route_notices: dict[Identifier, list[Disruption]] = Field(default_factory=dict)
    # Internal transport accounting; not added to passenger/model payloads.
    source_departure_count: Identifier | None = Field(default=None, exclude=True)


StopIdentifier = Annotated[int, Field(strict=True, gt=0)]


class PatternStop(APIModel):
    stop_id: StopIdentifier | None = None
    stop_name: str | None = None
    stop_suburb: str | None = None
    route_type: Identifier | None = None
    # Physical route order is distinct from a run's departure_sequence.
    stop_sequence: Identifier | None = None


class PatternDeparture(Departure):
    stop_id: StopIdentifier | None = None
    departure_sequence: Identifier | None = None
    skipped_stops: list[PatternStop] | None = None
    flags: str | None = None


class PatternRun(APIModel):
    run_ref: str | None = None
    route_id: Identifier | None = None
    route_type: Identifier | None = None
    direction_id: Identifier | None = None
    final_stop_id: StopIdentifier | None = None


class StoppingPattern(APIModel):
    # Requested scope; missing fields on returned records are never filled from it.
    run_ref: str
    route_type: Identifier
    date_utc: OptionalTimestamp = None
    departures: list[PatternDeparture] | None = None
    stops: dict[StopIdentifier, PatternStop] | None = None
    run: PatternRun | None = None
    health: Identifier | None = None


IncompleteSubreason = Literal[
    "missing_departure_stop_id", "missing_departure_sequence", "missing_departure_run_ref",
    "missing_departure_route_id", "missing_skipped_stop_id", "missing_run_metadata",
    "missing_run_ref", "missing_run_route_id", "missing_run_route_type", "missing_final_stop_id",
    "final_stop_not_last_departure", "trailing_skipped_stops", "missing_stop_expansion",
    "expanded_stops_missing_accounted_ids", "expanded_stops_include_unaccounted_ids",
    "missing_expanded_stop_id", "missing_expanded_stop_route_type",
]
IncompletePhase = Literal["departure_fields", "skipped_stop_identifiers", "negative_completeness"]
IncompleteContext = Literal[
    "positive_stop_pair_observed", "stop_pair_not_established", "negative_completeness_required",
]


class IncompletePatternEvidence(APIModel):
    phase: IncompletePhase
    evidence_context: IncompleteContext
    subreasons: list[IncompleteSubreason]


class IncompletePatternSummary(APIModel):
    # Includes checked outcomes that subsequently became past, unlike unknown_by_reason.
    scope: Literal["all_selected_candidate_outcomes"] = "all_selected_candidate_outcomes"
    candidate_outcomes: Identifier
    annotated_outcomes: Identifier
    subreason_counts: dict[IncompleteSubreason, Identifier]
    phase_counts: dict[IncompletePhase, Identifier]
    evidence_context_counts: dict[IncompleteContext, Identifier]


class DestinationVerification(APIModel):
    status: Literal["served", "not_served", "unknown"]
    reason: str
    run_ref: str | None = None
    boarding_stop_id: Identifier | None = None
    destination_stop_id: StopIdentifier
    boarding_sequence: Identifier | None = None
    destination_sequence: Identifier | None = None
    skipped_after_sequence: Identifier | None = None
    incomplete_evidence: IncompletePatternEvidence | None = Field(default=None, exclude=True, repr=False)


class DestinationDepartureCandidate(DepartureWithDisruptions):
    verification: DestinationVerification
    # Request-local presentation evidence only; never serialized to tools/traces.
    stopping_pattern: StoppingPattern | None = Field(default=None, exclude=True, repr=False)
    best_departure_utc: OptionalTimestamp = None
    time_source: Literal["estimated", "scheduled", "unavailable"]
    upcoming_status: Literal["upcoming", "past", "unknown"]
    exclusion_reason: Literal["past_departure", "duplicate_departure"] | None = None
    delay_seconds: float | None = None
    delay_status: str
    delay_description: str
    passenger_delay_description: str


class DestinationSearchMetadata(APIModel):
    candidate_limit: Identifier
    max_pattern_requests: Identifier
    # None means the source board was unavailable, not a successful empty board.
    candidates_received: Identifier | None = None
    candidates_examined: Identifier = 0
    pattern_requests: Identifier = 0
    patterns_fetched: Identifier = 0
    pattern_cache_hits: Identifier = 0
    pattern_budget_skips: Identifier = 0
    confirmed_matches: Identifier = 0
    confirmed_non_matches: Identifier = 0
    unknown_verifications: Identifier = 0
    past_excluded: Identifier = 0
    duplicates_excluded: Identifier = 0
    matches_returned: Identifier = 0
    candidate_limit_reached: bool = False
    pattern_request_limit_reached: bool = False
    search_limit_reached: bool = False
    patterns_verified: Identifier = 0
    intentionally_unchecked: Identifier = 0
    matches_lost_to_freshness: Identifier = 0
    freshness_restarts: Identifier = 0
    ordering_confidence: Literal["unavailable", "insufficient_matches", "unresolved_within_window", "resolved_within_window"] = "unavailable"
    source_coverage: Literal["limited", "unknown"] = "unknown"
    algorithm_version: Literal["chronological_prefix_v1"] = "chronological_prefix_v1"
    outside_selection_unknowns: Identifier = 0


class DestinationStageTimings(APIModel):
    initial_departure_retrieval_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    pattern_processing_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    final_processing_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    total_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)


class DestinationUnknownOrdering(APIModel):
    cutoff_utc: OptionalTimestamp = None
    earlier: Identifier | None = None
    tied: Identifier | None = None
    later: Identifier | None = None
    untimed: Identifier = 0
    timed_without_cutoff: Identifier = 0
    requested_count: Identifier
    returned_count: Identifier
    requested_count_fulfilled: bool
    prefix_resolved_within_window: bool | None = None
    relevant_unknowns: Identifier = 0
    ordering_scope: Literal["retrieved_candidate_window", "received_response_buffer"] = "retrieved_candidate_window"
    global_ordering_established: Literal[False] = False


class CandidateBufferDiagnostics(APIModel):
    selection_version: Literal["chronological_buffer_v1"] = "chronological_buffer_v1"
    raw_records: Identifier = 0
    parsed_records: Identifier = 0
    malformed_records: Identifier = 0
    timed_records: Identifier = 0
    unorderable_records: Identifier = 0
    unique_identities: Identifier = 0
    duplicate_records: Identifier = 0
    conflicting_records: Identifier = 0
    conflicting_identities: Identifier = 0
    # These dispositions partition the raw records exactly once.
    past_excluded: Identifier = 0
    time_window_excluded: Identifier = 0
    duplicate_excluded: Identifier = 0
    malformed_excluded: Identifier = 0
    unverifiable_excluded: Identifier = 0
    unorderable_excluded: Identifier = 0
    selected_candidates: Identifier = 0
    usable_records: Identifier = 0
    timed_window_excluded: Identifier = 0
    # Additional observations, not extra dispositions.
    unorderable_outside_selection: Identifier = 0
    tied_window_excluded: Identifier = 0
    selection_cutoff_utc: OptionalTimestamp = None
    coverage_scope: Literal["received_response_buffer"] = "received_response_buffer"
    upstream_complete: Literal[False] = False


class DestinationPatternBudgetDiagnostics(APIModel):
    configured_policy: Literal["fixed10", "conditional15", "explicit_fixed"]
    initial_request_limit: Identifier
    maximum_request_limit: Identifier
    extension_time_allowance_seconds: float | None = None
    initial_requests_attempted: Identifier = 0
    additional_requests_attempted: Identifier = 0
    total_pattern_requests: Identifier = 0
    extension_triggered: bool = False
    extension_decision_reason: Literal[
        "fixed_policy", "count_shortfall", "requested_count_fulfilled", "no_eligible_candidates",
        "time_allowance_exhausted", "departure_unavailable",
    ] = "fixed_policy"
    extension_end_reason: Literal[
        "not_started", "requested_count_fulfilled", "candidates_exhausted", "request_cap_reached",
        "time_allowance_exhausted", "request_timeout",
    ] = "not_started"
    extension_time_limit_reached: bool = False
    confirmed_matches_before_extension: Identifier | None = None
    confirmed_matches_after_extension: Identifier = 0
    matches_lost_to_freshness: Identifier = 0
    remaining_unknown_by_reason: dict[str, Identifier] = Field(default_factory=dict)
    total_service_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)


class DestinationSearchDiagnostics(APIModel):
    pattern_budget: DestinationPatternBudgetDiagnostics | None = None
    incomplete_pattern_evidence: IncompletePatternSummary | None = None
    departure_retrieval_succeeded: bool = False
    departure_records_received: Identifier | None = None
    records_after_client_window: Identifier | None = None
    candidates_considered: Identifier = 0
    eligible_candidates: Identifier | None = None
    unique_candidate_identities: Identifier | None = None
    unique_eligible_identities: Identifier | None = None
    unidentified_candidates: Identifier | None = None
    duplicate_records: Identifier | None = None
    conflicting_records: Identifier | None = None
    conflicting_identities: Identifier | None = None
    invalid_source_candidates: Identifier | None = None
    invalid_excluded: Identifier = 0
    client_window_excluded: Identifier | None = None
    service_window_excluded: Identifier | None = None
    candidate_window_excluded: Identifier | None = None
    provider_remainder_count: Identifier | None = None
    unknown_by_reason: dict[str, Identifier] = Field(default_factory=dict)
    eligible_budget_skips: Identifier = 0
    eligible_prefix_skips: Identifier = 0
    preselection: CandidateBufferDiagnostics | None = None
    outside_selection_unknown_by_reason: dict[str, Identifier] = Field(default_factory=dict)
    outside_selection_became_past: Identifier = 0
    ordering: DestinationUnknownOrdering | None = None
    timings: DestinationStageTimings = Field(default_factory=DestinationStageTimings)


class DestinationDepartureBoard(APIModel):
    origin_stop_id: StopIdentifier
    destination_stop_id: StopIdentifier
    requested_count: Identifier
    started_at_utc: Annotated[AwareDatetime, AfterValidator(_utc)]
    checked_at_utc: Annotated[AwareDatetime, AfterValidator(_utc)]
    status: Literal["ok", "partial", "unavailable"]
    reason: str
    matches: list[DestinationDepartureCandidate] = Field(default_factory=list)
    candidates: list[DestinationDepartureCandidate] = Field(default_factory=list)
    metadata: DestinationSearchMetadata
    diagnostics: DestinationSearchDiagnostics = Field(default_factory=DestinationSearchDiagnostics)
    contextual_notices: list[Disruption] = Field(default_factory=list)
    route_notices: dict[Identifier, list[Disruption]] = Field(default_factory=dict)
