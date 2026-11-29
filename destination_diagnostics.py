"""Bounded destination-search observations; never changes candidate decisions."""

from collections import Counter, defaultdict

from models import DestinationSearchDiagnostics, DestinationUnknownOrdering, IncompletePatternSummary


UNKNOWN_REASONS = frozenset('''
    pattern_request_limit pattern_time_limit prefix_not_checked candidate_window_limit malformed_departure_record
    pattern_unavailable missing_departure_time boarding_stop_mismatch
    missing_boarding_details api_unhealthy missing_pattern incomplete_pattern run_identity_mismatch
    ambiguous_sequence ambiguous_stop_occurrences boarding_stop_missing boarding_departure_mismatch
    boarding_drop_off_only destination_pick_up_only conflicting_duplicate_departures other
'''.split())
INVALID_SOURCE_REASONS = frozenset({'missing_departure_time', 'boarding_stop_mismatch', 'missing_boarding_details'})


def _identity(row):
    departure = row.departure
    if (departure.stop_id is None or departure.stop_id <= 0 or not departure.run_ref
            or not departure.run_ref.strip() or departure.scheduled_departure_utc is None):
        return None
    return departure.stop_id, departure.run_ref, departure.scheduled_departure_utc


def build_diagnostics(result, source_board, selection=None):
    """Count final eligible records, retaining unknown/unavailable distinctions.

    Identity counts use complete stop/run/scheduled-UTC tuples, never invented IDs.
    Duplicate/conflict counts describe source records; eligible counts follow the
    existing freshness/deduplication policy. No new exclusions are introduced.
    """
    candidates = result.candidates
    eligible = [row for row in candidates if row.exclusion_reason is None]
    unknown = [row for row in eligible if row.verification.status == 'unknown']
    reasons = Counter(row.verification.reason if row.verification.reason in UNKNOWN_REASONS else 'other'
                      for row in unknown)
    outside = [] if selection is None else [(time, reason) for time, reason in selection.omitted_unknowns
                                            if time is None or time >= result.checked_at_utc]
    outside_reasons = Counter(reason for _, reason in outside)
    cutoff = result.matches[-1].best_departure_utc if result.matches else None
    untimed = sum(row.best_departure_utc is None for row in unknown) + sum(time is None for time, _ in outside)
    fulfilled = len(result.matches) >= result.requested_count
    ordering = DestinationUnknownOrdering(
        cutoff_utc=cutoff, untimed=untimed, requested_count=result.requested_count,
        returned_count=len(result.matches), requested_count_fulfilled=fulfilled,
        relevant_unknowns=len(unknown) + len(outside))
    if selection is not None:
        ordering.ordering_scope = "received_response_buffer"
    if cutoff is None:
        ordering.timed_without_cutoff = len(unknown) + len(outside) - untimed
    else:
        timed = [row.best_departure_utc for row in unknown if row.best_departure_utc is not None]
        timed.extend(time for time, _ in outside if time is not None)
        ordering.earlier = sum(value < cutoff for value in timed)
        ordering.tied = sum(value == cutoff for value in timed)
        ordering.later = sum(value > cutoff for value in timed)
        ordering.prefix_resolved_within_window = not (ordering.earlier or ordering.tied or untimed)
        ordering.relevant_unknowns = ordering.earlier + ordering.tied + untimed + (0 if fulfilled else ordering.later)
    diagnostics = DestinationSearchDiagnostics(
        candidates_considered=len(candidates), unknown_by_reason=dict(sorted(reasons.items())),
        eligible_budget_skips=reasons.get('pattern_request_limit', 0),
        eligible_prefix_skips=reasons.get('prefix_not_checked', 0), ordering=ordering)
    incomplete = [row.verification for row in candidates if row.verification.reason == 'incomplete_pattern']
    if incomplete:
        annotated = [row.incomplete_evidence for row in incomplete if row.incomplete_evidence is not None]
        diagnostics.incomplete_pattern_evidence = IncompletePatternSummary(
            candidate_outcomes=len(incomplete), annotated_outcomes=len(annotated),
            subreason_counts=dict(sorted(Counter(flag for item in annotated for flag in set(item.subreasons)).items())),
            phase_counts=dict(sorted(Counter(item.phase for item in annotated).items())),
            evidence_context_counts=dict(sorted(Counter(item.evidence_context for item in annotated).items())))
    if selection is not None:
        diagnostics.preselection = selection.diagnostics
        diagnostics.outside_selection_unknown_by_reason = dict(sorted(outside_reasons.items()))
        diagnostics.outside_selection_became_past = len(selection.omitted_unknowns) - len(outside)
    if source_board is None:
        return diagnostics
    groups = defaultdict(list)
    unidentified = 0
    for row in candidates:
        key = _identity(row)
        if key is None:
            unidentified += 1
        else:
            groups[key].append(row)
    conflicting = [rows for rows in groups.values()
                   if any(row.departure != rows[0].departure for row in rows[1:])]
    duplicates = sum(len(rows) - 1 for rows in groups.values()
                     if all(row.departure == rows[0].departure for row in rows[1:]))
    received = source_board.source_departure_count
    available = len(source_board.departures)
    diagnostics.departure_retrieval_succeeded = True
    diagnostics.departure_records_received = received
    diagnostics.records_after_client_window = available
    diagnostics.eligible_candidates = len(eligible)
    diagnostics.unique_candidate_identities = len(groups)
    diagnostics.unique_eligible_identities = len({key for row in eligible if (key := _identity(row)) is not None})
    diagnostics.unidentified_candidates = unidentified
    diagnostics.duplicate_records = duplicates
    diagnostics.conflicting_records = sum(len(rows) for rows in conflicting)
    diagnostics.conflicting_identities = len(conflicting)
    diagnostics.invalid_source_candidates = sum(row.verification.reason in INVALID_SOURCE_REASONS for row in eligible)
    diagnostics.client_window_excluded = max(0, received - available) if received is not None else None
    diagnostics.service_window_excluded = max(0, available - len(candidates))
    diagnostics.candidate_window_excluded = (max(0, received - len(candidates)) if received is not None else None)
    return diagnostics
