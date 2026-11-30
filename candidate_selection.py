"""Destination-only full-buffer inspection, before bounded verification/enrichment."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from models import CandidateBufferDiagnostics, Departure, OptionalTimestamp, StopIdentifier
from departure_time import DepartureWindow


_TIME = TypeAdapter(OptionalTimestamp)
_STOP = TypeAdapter(StopIdentifier)
_RUN = TypeAdapter(str)


@dataclass
class CandidateSelection:
    departures: list[Departure]
    diagnostics: CandidateBufferDiagnostics
    # Only trusted times and stable reasons survive inspection; no raw API data.
    omitted_unknowns: list[tuple[datetime | None, str]]


def _identity(record):
    if not isinstance(record, dict):
        return None
    try:
        stop = _STOP.validate_python(record.get("stop_id"))
        run = _RUN.validate_python(record.get("run_ref"), strict=True)
        scheduled = _TIME.validate_python(record.get("scheduled_departure_utc"))
        return (stop, run, scheduled) if run.strip() and scheduled is not None else None
    except ValidationError:
        return None


def _trusted_time(record):
    if not isinstance(record, dict):
        return None
    try:
        # A malformed estimate must not silently become a scheduled estimate.
        estimate = _TIME.validate_python(record.get("estimated_departure_utc"))
        return estimate if estimate is not None else _TIME.validate_python(record.get("scheduled_departure_utc"))
    except ValidationError:
        return None


def select_destination_candidates(records: list, *, origin_stop_id: int, limit: int,
                                  reference_time: datetime, departure_window: DepartureWindow | None = None) -> CandidateSelection:
    """Inspect every received record, then select a stable, timed upcoming window.

    Unverifiable records do not consume verification slots, but remain explicit
    outside-selection unknowns. Conflict detection includes recoverable identities
    on malformed records and precedes past/duplicate filtering and truncation.
    """
    stats = CandidateBufferDiagnostics(raw_records=len(records))
    inspected, identities = [], defaultdict(list)
    for record in records:
        try:
            departure = Departure.model_validate(record)
        except ValidationError:
            departure = None
        key, time = _identity(record), _trusted_time(record)
        inspected.append((departure, key, time))
        if key is not None:
            identities[key].append(len(inspected) - 1)
        stats.parsed_records += departure is not None
        stats.timed_records += time is not None
    stats.malformed_records = len(records) - stats.parsed_records
    stats.unorderable_records = len(records) - stats.timed_records
    stats.unique_identities = len(identities)
    duplicates, conflicts = set(), set()
    for indices in identities.values():
        if len(indices) < 2:
            continue
        first = inspected[indices[0]][0]
        identical = (all(inspected[index][0] == first for index in indices[1:]) if first is not None else
                     all(records[index] == records[indices[0]] for index in indices[1:]))
        if identical:
            duplicates.update(indices[1:])
            stats.duplicate_records += len(indices) - 1
        else:
            conflicts.update(indices)
            stats.conflicting_records += len(indices)
            stats.conflicting_identities += 1

    suitable, omitted = [], []
    for index, (departure, _, time) in enumerate(inspected):
        if time is not None and time < reference_time:
            stats.past_excluded += 1
            continue
        if departure_window is not None and time is not None and not departure_window.contains(time, now=reference_time):
            stats.time_window_excluded += 1
            continue
        if index in duplicates:
            stats.duplicate_excluded += 1
            continue
        if departure is None:
            stats.malformed_excluded += 1
            reason = "malformed_departure_record"
        elif index in conflicts:
            stats.unverifiable_excluded += 1
            reason = "conflicting_duplicate_departures"
        elif time is None:
            stats.unorderable_excluded += 1
            reason = "missing_departure_time"
        elif departure.stop_id != origin_stop_id:
            stats.unverifiable_excluded += 1
            reason = "boarding_stop_mismatch"
        elif not departure.run_ref or not departure.run_ref.strip() or departure.scheduled_departure_utc is None:
            stats.unverifiable_excluded += 1
            reason = "missing_boarding_details"
        else:
            suitable.append((time, departure))
            continue
        omitted.append((time, reason))

    # Stable sorting preserves provider order for equal effective instants.
    suitable.sort(key=lambda row: row[0])
    stats.usable_records = len(suitable)
    selected, outside = suitable[:limit], suitable[limit:]
    stats.selected_candidates = len(selected)
    stats.timed_window_excluded = len(outside)
    stats.selection_cutoff_utc = selected[-1][0] if selected else None
    stats.tied_window_excluded = sum(time == stats.selection_cutoff_utc for time, _ in outside)
    omitted.extend((time, "candidate_window_limit") for time, _ in outside)
    stats.unorderable_outside_selection = sum(time is None for time, _ in omitted)
    return CandidateSelection([departure for _, departure in selected], stats, omitted)
