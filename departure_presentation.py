"""Passenger wording; precise transport values and calculations stay elsewhere."""

from datetime import datetime
from math import floor
from zoneinfo import ZoneInfo


def passenger_time(value: datetime | None, *, reference_time: datetime) -> str | None:
    """Display Melbourne wall time at minute precision, without rounding it.

    Other local dates include a weekday/date (and a year across year boundaries).
    A repeated autumn hour includes AEDT/AEST to distinguish its two occurrences.
    Both inputs must be aware; the caller supplies the retrieval clock.
    """
    if reference_time.utcoffset() is None or value is not None and value.utcoffset() is None:
        raise ValueError("Passenger times require timezone-aware timestamps")
    if value is None:
        return None
    melbourne = ZoneInfo("Australia/Melbourne")
    local, reference = value.astimezone(melbourne), reference_time.astimezone(melbourne)
    text = f"{local.hour % 12 or 12}:{local.minute:02} {'am' if local.hour < 12 else 'pm'}"
    if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
        text += f" {local.tzname()}"
    if local.date() != reference.date():
        day = f"{local.strftime('%a')} {local.day} {local.strftime('%b')}"
        if local.year != reference.year:
            day += f" {local.year}"
        text = f"{day}, {text}"
    return text


def departure_time_description(scheduled: datetime | None, estimated: datetime | None, *,
                               reference_time: datetime) -> str:
    """Keep an available estimate first and never substitute the schedule for it."""
    schedule = passenger_time(scheduled, reference_time=reference_time)
    estimate = passenger_time(estimated, reference_time=reference_time)
    schedule_text = f"Scheduled {schedule}" if schedule else "Scheduled time unavailable"
    return (f"{estimate} (estimated); {schedule_text}." if estimate else
            f"{schedule_text}; real-time estimate unavailable.")


def passenger_search_description(*, unknown_count: int, limit_reached: bool,
                                 returned_count: int, requested_count: int,
                                 ordering=None, source_coverage: str | None = None) -> str | None:
    """Explain a bounded search without exposing candidate or request counters."""
    if ordering is not None:
        parts = []
        if returned_count < requested_count:
            if returned_count == 0:
                parts.append("No confirmed matching services were found among the services checked.")
            else:
                noun = "service" if returned_count == 1 else "services"
                parts.append(f"Only {returned_count} matching {noun} could be confirmed within the search limits.")
        if ordering.cutoff_utc is None:
            if unknown_count:
                parts.append("Some services could not be verified; further matching trains may be available.")
        else:
            if ordering.earlier:
                parts.append("An earlier train could not be verified." if ordering.earlier == 1
                             else "Earlier trains could not be verified.")
            if ordering.tied:
                parts.append("Some services at the same departure time could not be verified.")
            if returned_count < requested_count and ordering.later:
                parts.append("Some later services could not be verified.")
            if ordering.requested_count_fulfilled and ordering.prefix_resolved_within_window:
                parts.append("Ordering is verified among the retrieved services.")
        if ordering.untimed:
            parts.append("Some services have no usable departure time, so their order could not be established.")
        if source_coverage == "limited" or limit_reached:
            parts.append("The search covered a limited set of services.")
        elif source_coverage == "unknown":
            parts.append("Wider timetable coverage is not established.")
        return " ".join(parts) or None
    # Retain the original interface/wording for callers without ordering evidence.
    parts = []
    if returned_count < requested_count:
        if returned_count == 0:
            parts.append("No confirmed matching services were found among the services checked.")
        else:
            noun = "service was" if returned_count == 1 else "services were"
            parts.append(f"Only {returned_count} confirmed matching {noun} found among the services checked.")
    if unknown_count:
        parts.append("Some services could not be verified, so an earlier matching train may be available.")
    elif limit_reached:
        parts.append("The search covered a limited set of services.")
    return " ".join(parts) or None


def passenger_delay_description(delay_seconds: float | None) -> str:
    """Round magnitudes >= 60 seconds to the nearest minute, with halves up.

    This formats a display value only; callers retain the original seconds/status.
    Sub-minute late estimates receive neutral wording, never an on-time guarantee.
    """
    if delay_seconds is None:
        return "Timing comparison unavailable: a scheduled time or real-time estimate is missing."
    if delay_seconds == 0:
        return "The estimate matches the schedule; this is not a guarantee of on-time operation."
    magnitude = abs(delay_seconds)
    if magnitude < 60:
        return ("Slightly early (estimated)." if delay_seconds < 0
                else "Estimate is close to the schedule; timing may change.")
    minutes = floor(magnitude / 60 + 0.5)
    unit = "minute" if minutes == 1 else "minutes"
    status = "early" if delay_seconds < 0 else "late"
    return f"About {minutes} {unit} {status} (estimated)."
