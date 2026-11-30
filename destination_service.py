"""Bounded train departure search using explicit run stopping-pattern evidence."""

from collections.abc import Callable
from datetime import datetime, timezone
from time import perf_counter

import httpx

from candidate_selection import select_destination_candidates
from departure_presentation import passenger_delay_description
from departure_service import departure_delay, get_departures_with_disruptions, interpret_delay
from destination_diagnostics import build_diagnostics
from destination_policy import DestinationRequestPolicy
from departure_time import DepartureWindow
from departure_continuation import ContinuationCursor
from models import (Departure, DestinationDepartureBoard, DestinationDepartureCandidate,
                    DestinationPatternBudgetDiagnostics, DestinationSearchMetadata,
                    DestinationStageTimings, DestinationVerification)
from ptv import PTVConfig, PTVRequestError, PTVTimeoutError, get_stopping_pattern
from stopping_pattern_service import verify_destination


MAX_RESULTS = 10
MAX_CANDIDATES = 50
MAX_PATTERN_REQUESTS = 20


def _bounded_integer(name, value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")


def _now(clock):
    value = clock() if clock is not None else datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("clock must return a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def best_departure_time(departure: Departure) -> tuple[datetime | None, str]:
    """Prefer the validated estimate even if it is earlier than the schedule."""
    if departure.estimated_departure_utc is not None:
        return departure.estimated_departure_utc, "estimated"
    if departure.scheduled_departure_utc is not None:
        return departure.scheduled_departure_utc, "scheduled"
    return None, "unavailable"


def _load_cached_pattern(cache, key, metadata, load):
    """Charge only an authorized uncached lookup, including cached failures.

    The search loop owns request/time authorization; cache hits need neither a
    new HTTP allowance nor another attempt. The cache lives in one service call.
    """
    if key in cache:
        metadata.pattern_cache_hits += 1
    else:
        metadata.pattern_requests += 1
        cache[key] = load()
    return cache[key]


def get_departures_to_destination(origin_stop_id: int, destination_stop_id: int, limit: int = 3, *,
                                  candidate_limit: int = 20, max_pattern_requests: int = 10,
                                  config: PTVConfig | None = None,
                                  transport: httpx.BaseTransport | None = None,
                                  clock: Callable[[], datetime] | None = None,
                                  timer: Callable[[], float] | None = None,
                                  request_policy: DestinationRequestPolicy | None = None,
                                  departure_window: DepartureWindow | None = None,
                                  continuation=None) -> DestinationDepartureBoard:
    """Return confirmed upcoming matches within one bounded origin departure board.

    All candidates/outcomes remain inspectable. Unknowns are never non-matches.
    Patterns (including failed lookups) are cached only within this call by run,
    mode and full scheduled UTC datetime, including its service date/occurrence.
    Full-window duplicate checks precede requests. Strictly later candidates can
    remain intentionally unverified once the requested chronological prefix is
    filled. A final freshness check can resume the search to replace expired matches.
    Source-board failures are distinct from a successful empty search.
    """
    for name, value in (("origin_stop_id", origin_stop_id), ("destination_stop_id", destination_stop_id)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    _bounded_integer("limit", limit, 1, MAX_RESULTS)
    _bounded_integer("candidate_limit", candidate_limit, 1, MAX_CANDIDATES)
    _bounded_integer("max_pattern_requests", max_pattern_requests, 0, MAX_PATTERN_REQUESTS)
    if request_policy is not None:
        if not isinstance(request_policy, DestinationRequestPolicy):
            raise ValueError("request_policy must be a DestinationRequestPolicy")
        if max_pattern_requests != 10 or candidate_limit > 20:
            raise ValueError("Configured policies require the initial ten-request budget and at most twenty candidates")
    conditional = request_policy is not None and request_policy.mode == "conditional15"
    initial_limit = max_pattern_requests
    maximum_limit = request_policy.maximum_requests if request_policy is not None else initial_limit
    budget = DestinationPatternBudgetDiagnostics(
        configured_policy=request_policy.mode if request_policy else "fixed10" if initial_limit == 10 else "explicit_fixed",
        initial_request_limit=initial_limit, maximum_request_limit=maximum_limit,
        extension_time_allowance_seconds=request_policy.time_allowance_seconds if conditional else None,
        extension_decision_reason="no_eligible_candidates" if conditional else "fixed_policy")
    monotonic = timer or perf_counter
    total_start = monotonic()
    extension_deadline = total_start + request_policy.time_allowance_seconds if conditional else None
    started = _now(clock)
    if departure_window is not None:
        if not isinstance(departure_window, DepartureWindow):
            raise ValueError("departure_window must be validated")
        departure_window.request_time(started)
    config = config or PTVConfig.from_env()
    if continuation is not None:
        if not isinstance(continuation, ContinuationCursor) or not continuation.matches(origin_stop_id, destination_stop_id, departure_window):
            raise ValueError("Continuation scope does not match the requested journey")
    metadata = DestinationSearchMetadata(candidate_limit=candidate_limit, max_pattern_requests=maximum_limit)
    selection = None

    def select_records(records):
        nonlocal selection
        remaining = [record for record in records if continuation.includes(record)] if continuation is not None else records
        selection = select_destination_candidates(remaining, origin_stop_id=origin_stop_id,
                                                  limit=candidate_limit, reference_time=started,
                                                  **({"departure_window": departure_window} if departure_window else {}))
        return selection.departures

    def checked_time():
        checked = _now(clock)
        if checked < started:
            raise ValueError("clock must not move backwards during the search")
        return checked

    def unknown(departure, reason):
        return DestinationVerification(status="unknown", reason=reason, run_ref=departure.run_ref,
                                       boarding_stop_id=origin_stop_id, destination_stop_id=destination_stop_id)

    def finish(result, source_board, retrieval_end, patterns_end, *, pattern_seconds=None, final_seconds=0.0):
        result.diagnostics = build_diagnostics(result, source_board, selection)
        order = result.diagnostics.ordering
        metadata.outside_selection_unknowns = sum(result.diagnostics.outside_selection_unknown_by_reason.values())
        if selection is not None and result.status != "unavailable" and not result.matches:
            if metadata.outside_selection_unknowns:
                result.reason = "no_confirmed_matches_unverifiable"
            elif not result.candidates and selection.diagnostics.raw_records:
                result.reason = ("no_candidates_in_requested_time_window" if departure_window is not None
                                 and selection.diagnostics.time_window_excluded else "no_upcoming_candidates")
        window_excluded = (selection.diagnostics.timed_window_excluded if selection is not None
                           else result.diagnostics.candidate_window_excluded)
        metadata.source_coverage = "limited" if metadata.candidate_limit_reached or window_excluded else "unknown"
        metadata.ordering_confidence = (
            "unavailable" if result.status == "unavailable" else
            "insufficient_matches" if not order.requested_count_fulfilled else
            "resolved_within_window" if order.prefix_resolved_within_window else "unresolved_within_window")
        if result.status != "unavailable":
            result.status = "partial" if order.relevant_unknowns or metadata.search_limit_reached else "ok"
        ended = monotonic()
        result.diagnostics.timings = DestinationStageTimings(
            initial_departure_retrieval_seconds=retrieval_end - retrieval_start,
            pattern_processing_seconds=(patterns_end - retrieval_end if pattern_seconds is None else pattern_seconds),
            final_processing_seconds=final_seconds + ended - patterns_end,
            total_seconds=ended - total_start)
        budget.initial_requests_attempted = min(metadata.pattern_requests, initial_limit)
        budget.additional_requests_attempted = max(0, metadata.pattern_requests - initial_limit)
        budget.total_pattern_requests = metadata.pattern_requests
        budget.confirmed_matches_after_extension = metadata.confirmed_matches
        budget.matches_lost_to_freshness = metadata.matches_lost_to_freshness
        remaining = dict(result.diagnostics.unknown_by_reason)
        for reason, count in result.diagnostics.outside_selection_unknown_by_reason.items():
            remaining[reason] = remaining.get(reason, 0) + count
        budget.remaining_unknown_by_reason = dict(sorted(remaining.items()))
        budget.total_service_seconds = ended - total_start
        if result.status == "unavailable":
            budget.extension_decision_reason = "departure_unavailable"
        elif not budget.extension_triggered and conditional and not budget.extension_time_limit_reached:
            budget.extension_decision_reason = ("requested_count_fulfilled" if len(result.matches) >= limit
                                                else "no_eligible_candidates")
        if budget.extension_triggered and not budget.extension_time_limit_reached:
            budget.extension_end_reason = ("requested_count_fulfilled" if len(result.matches) >= limit else
                                           "request_cap_reached" if metadata.pattern_requests >= maximum_limit else
                                           "candidates_exhausted")
        result.diagnostics.pattern_budget = budget
        return result

    retrieval_start = monotonic()
    try:
        board = get_departures_with_disruptions(origin_stop_id, max_results=candidate_limit,
                                                config=config, transport=transport, record_selector=select_records,
                                                **({"departure_window": departure_window, "clock": lambda: started}
                                                   if departure_window is not None else {}))
    except PTVRequestError:
        retrieval_end = monotonic()
        result = DestinationDepartureBoard(origin_stop_id=origin_stop_id, destination_stop_id=destination_stop_id,
                                         requested_count=limit, started_at_utc=started, checked_at_utc=checked_time(),
                                         status="unavailable", reason="departure_board_unavailable", metadata=metadata)
        return finish(result, None, retrieval_end, retrieval_end)
    retrieval_end = monotonic()
    metadata.candidates_received = len(board.departures)
    metadata.candidate_limit_reached = len(board.departures) >= candidate_limit
    candidates = []
    for entry in board.departures[:candidate_limit]:
        departure = entry.departure
        best, source = best_departure_time(departure)
        delay = departure_delay(departure)
        seconds = delay.total_seconds() if delay is not None else None
        candidates.append(DestinationDepartureCandidate(
            **entry.model_dump(), best_departure_utc=best, time_source=source,
            upcoming_status="unknown" if best is None else "past" if best < started else "upcoming",
            verification=unknown(departure, "not_checked"), delay_seconds=seconds,
            **interpret_delay(seconds), passenger_delay_description=passenger_delay_description(seconds)))
    # Stable ties retain source order; missing times remain last and unverifiable.
    candidates.sort(key=lambda row: (row.best_departure_utc is None, row.best_departure_utc or started))
    # Classify the entire window first, including untimed records at its end.
    # These records must never disappear behind a successful timed prefix.
    metadata.candidates_examined = len(candidates)
    for row in candidates:
        departure = row.departure
        if row.upcoming_status == "past":
            row.exclusion_reason = "past_departure"
            row.verification = unknown(departure, "not_checked_past_departure")
            continue
        if row.upcoming_status == "unknown":
            row.verification = unknown(departure, "missing_departure_time")
            continue
        if departure.stop_id != origin_stop_id:
            row.verification = unknown(departure, "boarding_stop_mismatch")
            continue
        if not departure.run_ref or not departure.run_ref.strip() or departure.scheduled_departure_utc is None:
            row.verification = unknown(departure, "missing_boarding_details")
            continue
    # A later duplicate can have a changed estimate and sort far from its first
    # occurrence. Detect all conflicts before any service can satisfy the count.
    occurrences = {}
    for row in candidates:
        departure = row.departure
        if departure.run_ref and departure.scheduled_departure_utc is not None:
            key = (departure.stop_id, departure.run_ref, departure.scheduled_departure_utc)
            occurrences.setdefault(key, []).append(row)
    for rows in occurrences.values():
        if any(row.departure != rows[0].departure for row in rows[1:]):
            for row in rows:
                row.verification = unknown(row.departure, "conflicting_duplicate_departures")
        else:
            for row in rows[1:]:
                if row.exclusion_reason is None:
                    row.exclusion_reason = "duplicate_departure"

    checked = started

    def refresh():
        nonlocal checked
        current = checked_time()
        if current < checked:
            raise ValueError("clock must not move backwards during the search")
        checked = current
        for row in candidates:
            if row.best_departure_utc is not None and row.best_departure_utc < checked:
                if row.exclusion_reason is None and row.verification.status == "served":
                    metadata.matches_lost_to_freshness += 1
                row.upcoming_status = "past"
                row.exclusion_reason = "past_departure"

    def confirmed():
        return [row for row in candidates if row.exclusion_reason is None
                and row.verification.status == "served" and row.upcoming_status == "upcoming"]

    cache = {}
    cache_errors = {}
    cursor = 0
    pattern_seconds, final_seconds = 0.0, 0.0
    stage_start = retrieval_end
    while True:
        while cursor < len(candidates):
            row = candidates[cursor]
            if row.exclusion_reason is not None or row.verification.reason != "not_checked":
                cursor += 1
                continue
            matches = confirmed()
            # Check the whole tie group. Untimed/invalid/conflicting candidates
            # were already classified, and cannot be mislabelled as later skips.
            if len(matches) >= limit and row.best_departure_utc > matches[limit - 1].best_departure_utc:
                break
            cursor += 1
            departure = row.departure
            key = (departure.run_ref, 0, departure.scheduled_departure_utc)
            if conditional and metadata.pattern_requests >= initial_limit:
                refresh()
                if row.exclusion_reason is not None:
                    continue
            timeout = {}
            if key not in cache:
                if metadata.pattern_requests >= initial_limit:
                    if not conditional or metadata.pattern_requests >= maximum_limit:
                        metadata.pattern_budget_skips += 1
                        row.verification = unknown(departure, "pattern_request_limit")
                        continue
                    if not budget.extension_triggered and len(confirmed()) >= limit:
                        # Resolving an unknown or tied record alone is not a reason
                        # to open the additional budget after count fulfilment.
                        metadata.pattern_budget_skips += 1
                        row.verification = unknown(departure, "pattern_request_limit")
                        continue
                    remaining = extension_deadline - monotonic()
                    if budget.extension_time_limit_reached or remaining <= 0:
                        budget.extension_time_limit_reached = True
                        if not budget.extension_triggered:
                            budget.extension_decision_reason = "time_allowance_exhausted"
                        if budget.extension_end_reason != "request_timeout":
                            budget.extension_end_reason = "time_allowance_exhausted"
                        row.verification = unknown(departure, "pattern_time_limit")
                        continue
                    if not budget.extension_triggered:
                        budget.extension_triggered = True
                        budget.extension_decision_reason = "count_shortfall"
                        budget.confirmed_matches_before_extension = len(confirmed())
                    # HTTPX applies this to each I/O phase, not to the whole
                    # response. Recheck the monotonic allowance before each call.
                    timeout = {"timeout_seconds": min(10.0, remaining)}
            def load():
                try:
                    pattern = get_stopping_pattern(departure.run_ref, date_utc=departure.scheduled_departure_utc,
                                                   config=config, transport=transport, **timeout)
                    metadata.patterns_fetched += 1
                    return pattern
                except PTVTimeoutError:
                    if timeout:
                        cache_errors[key] = "pattern_time_limit"
                        budget.extension_time_limit_reached = True
                        budget.extension_end_reason = "request_timeout"
                except (PTVRequestError, ValueError):
                    pass
                return None
            pattern = _load_cached_pattern(cache, key, metadata, load)
            row.stopping_pattern = pattern
            row.verification = (unknown(departure, cache_errors.get(key, "pattern_unavailable")) if pattern is None else
                                verify_destination(pattern, origin_stop_id, destination_stop_id, departure=departure))
            metadata.patterns_verified += row.verification.status in {"served", "not_served"}
            refresh()
        patterns_end = monotonic()
        pattern_seconds += patterns_end - stage_start
        refresh()
        if conditional and not budget.extension_triggered and not budget.extension_time_limit_reached and len(confirmed()) < limit:
            # A final freshness loss can make previously skipped cutoff ties
            # relevant again. Only revisit unattempted rows, never cached failures
            # or any definitive verification. Keep the original chronological order.
            deferred = [index for index, row in enumerate(candidates[:cursor])
                        if row.exclusion_reason is None and row.verification.reason == "pattern_request_limit"]
            if deferred:
                for index in deferred:
                    candidates[index].verification = unknown(candidates[index].departure, "not_checked")
                metadata.pattern_budget_skips -= len(deferred)
                cursor = min(cursor, deferred[0])
        if len(confirmed()) < limit and cursor < len(candidates):
            # A final check invalidated a provisional prefix. Resume the same
            # ordered cursor/cache/budget rather than returning a stale shortfall.
            metadata.freshness_restarts += 1
            stage_start = monotonic()
            final_seconds += stage_start - patterns_end
            continue
        break
    for row in candidates[cursor:]:
        if row.exclusion_reason is None and row.verification.reason == "not_checked":
            row.verification = unknown(row.departure, "prefix_not_checked")
    metadata.intentionally_unchecked = sum(row.exclusion_reason is None
        and row.verification.reason == "prefix_not_checked" for row in candidates)
    eligible = [row for row in candidates if row.exclusion_reason is None]
    matches = [row for row in eligible if row.verification.status == "served" and row.upcoming_status == "upcoming"]
    metadata.confirmed_matches = len(matches)
    metadata.confirmed_non_matches = sum(row.verification.status == "not_served" for row in eligible)
    metadata.unknown_verifications = sum(row.verification.status == "unknown" for row in eligible)
    metadata.past_excluded = sum(row.exclusion_reason == "past_departure" for row in candidates)
    metadata.duplicates_excluded = sum(row.exclusion_reason == "duplicate_departure" for row in candidates)
    metadata.matches_returned = min(len(matches), limit)
    metadata.pattern_request_limit_reached = (metadata.pattern_budget_skips > 0
        or metadata.pattern_requests > 0 and metadata.pattern_requests >= maximum_limit)
    metadata.search_limit_reached = (metadata.candidate_limit_reached or metadata.pattern_budget_skips > 0
                                     or budget.extension_time_limit_reached)
    if len(matches) >= limit:
        reason = "requested_matches_found"
    elif matches:
        reason = "fewer_confirmed_matches_within_search"
    elif metadata.unknown_verifications:
        reason = "no_confirmed_matches_unverifiable"
    elif not candidates:
        reason = "no_candidates_returned"
    elif not eligible:
        reason = "no_upcoming_candidates"
    else:
        reason = "no_confirmed_matches_within_search"
    result = DestinationDepartureBoard(
        origin_stop_id=origin_stop_id, destination_stop_id=destination_stop_id, requested_count=limit,
        started_at_utc=started, checked_at_utc=checked,
        status="partial" if metadata.unknown_verifications or metadata.search_limit_reached else "ok",
        reason=reason, matches=matches[:limit], candidates=candidates, metadata=metadata,
        contextual_notices=board.contextual_notices, route_notices=board.route_notices)
    return finish(result, board, retrieval_end, patterns_end,
                  pattern_seconds=pattern_seconds, final_seconds=final_seconds)
