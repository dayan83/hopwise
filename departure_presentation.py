"""Passenger wording; precise transport values and calculations stay elsewhere."""

from datetime import datetime
from functools import lru_cache
import json
from math import floor
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from models import Departure, StoppingPattern
from stopping_pattern_service import verify_destination


class SearchPresentation(BaseModel):
    """Passenger display only; diagnostic descriptions and evidence stay intact."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    coverage_caption: Literal["Other services may be available."] | None = None
    information_warning: Literal[
        "Some departure times are unavailable. Please check again before travelling.",
        "Matching train information could not be confirmed. Please try again.",
        "Some train information is currently unavailable. Please try again.",
    ] | None = None


def search_presentation(*, returned_count: int, requested_count: int,
                        metadata=None, ordering=None, unknown_reasons=None,
                        missing_times: int = 0, continuation: bool = False,
                        partial: bool = False) -> SearchPresentation:
    """Classify existing structured evidence without changing search decisions.

    A resolved requested prefix is not global timetable completeness. Unchecked
    later services alone need no warning when that prefix is resolved. Source
    truncation, count shortfalls and unresolved ordering get one neutral caption.
    """
    metadata, ordering, reasons = metadata or {}, ordering or {}, unknown_reasons or {}
    limited = (partial or continuation or returned_count < requested_count
        or metadata.get("search_limit_reached", False)
        or metadata.get("source_coverage") == "limited"
        or metadata.get("ordering_confidence") in {"unresolved_within_window", "insufficient_matches"}
        or ordering.get("relevant_unknowns", 0) > 0)
    unknown = metadata.get("unknown_verifications", 0) + metadata.get("outside_selection_unknowns", 0)
    warning = None
    if reasons.get("pattern_unavailable", 0) or reasons.get("api_unhealthy", 0):
        # These codes establish unavailable evidence, not a proven PTV outage.
        warning = "Some train information is currently unavailable. Please try again."
    elif missing_times or reasons.get("missing_departure_time", 0):
        warning = "Some departure times are unavailable. Please check again before travelling."
    elif returned_count == 0 and unknown:
        warning = "Matching train information could not be confirmed. Please try again."
    return SearchPresentation(
        coverage_caption="Other services may be available." if limited else None,
        information_warning=warning)


@lru_cache(maxsize=1)
def _city_direction_reference():
    return json.loads(Path(__file__).with_name("data").joinpath("city_direction_reference.json").read_text(encoding="utf-8"))


def service_description(departure: Departure, *, pattern: StoppingPattern | None = None) -> dict:
    """Describe direction from existing stop evidence, never a destination label alone.

    The reference identifies CBD station names, not geographic station ordering.
    All sequence/identity/completeness decisions reuse the existing pure verifier.
    Nothing here retrieves data, changes a verification result or observes a headsign.
    """
    advertised = (departure.destination_name or "").strip()
    route = (departure.route_name or "").strip()
    line = (route if route.casefold().endswith(" line") else f"{route} line") if route else None
    reference = _city_direction_reference()
    # These are advertised names, not direction or physical-terminus evidence.
    fallback = (f"{advertised} (PTV destination)" if advertised.casefold() in
                {name.casefold() for name in reference["city_stations"]} else
                f"{advertised} service") if advertised else None
    result = {"service_label": fallback,
              "line_label": line, "travel_direction": "unknown", "direction_label": None,
              "direction_evidence": "no_stopping_pattern", "direction_reference_version": reference["version"],
              "reported_final_stop_name": None}
    if pattern is None:
        return result
    result["direction_evidence"] = "insufficient_pattern_evidence"
    if not departure.stop_id or not pattern.stops or pattern.route_type != 0:
        return result
    stops = pattern.stops
    boarding = stops.get(departure.stop_id)
    if boarding is None or boarding.stop_id != departure.stop_id or boarding.route_type != 0 or not boarding.stop_name:
        return result
    # Expanded names identify stations; they never establish a served stop.
    named = {}
    for key, stop in stops.items():
        if stop.stop_id != key or stop.route_type != 0 or not stop.stop_name or not stop.stop_name.strip():
            return result
        name = stop.stop_name.strip().casefold()
        if name in named:
            result["direction_evidence"] = "ambiguous_station_names"
            return result
        named[name] = key
    if any(name.casefold() in named for name in reference["out_of_scope_stations"]):
        result["direction_evidence"] = "metro_tunnel_out_of_scope"
        return result
    city_names = {name.casefold() for name in reference["city_stations"]}
    if boarding.stop_name.strip().casefold() in city_names:
        result["direction_evidence"] = "boarding_in_city"
        return result

    def verify(stop_id):
        return verify_destination(pattern, departure.stop_id, stop_id, departure=departure)

    # This negative self-stop check requires the verifier's complete endpoint and
    # accounted-stop evidence. A positive requested-stop match alone does not.
    completeness = verify(departure.stop_id)
    complete = completeness.status == "not_served" and completeness.reason == "destination_not_after_boarding"
    endpoint = stops.get(pattern.run.final_stop_id) if complete and pattern.run is not None else None
    if endpoint is not None and verify(endpoint.stop_id).status == "served":
        result["reported_final_stop_name"] = endpoint.stop_name

    city_ids = {named[name] for name in city_names & named.keys()}
    before, after = [], []
    for city_id in city_ids:
        evidence = verify(city_id)
        if evidence.status == "served":
            after.append(evidence)
        elif (evidence.status == "not_served" and evidence.reason == "destination_not_after_boarding"
              and evidence.destination_sequence < evidence.boarding_sequence):
            before.append(evidence)
    observed_before = after and any(row.stop_id in city_ids
        and row.departure_sequence < after[0].boarding_sequence for row in pattern.departures)
    if observed_before or before and after:
        result["direction_evidence"] = "city_stops_on_both_sides"
        return result
    if after:
        result.update(travel_direction="cityward", direction_label="Towards city",
                      direction_evidence="verified_onward_city_stop")
    elif (before and advertised.casefold() in named and advertised.casefold() not in city_names
          and verify(named[advertised.casefold()]).status == "served"):
        result.update(travel_direction="outbound", direction_label=f"Towards {advertised}",
                      direction_evidence="verified_preceding_city_and_onward_advertised_stop")
    elif result["reported_final_stop_name"] and advertised.casefold() == result["reported_final_stop_name"].strip().casefold():
        # This identifies PTV's fully accounted run endpoint, not the physical
        # train's eventual terminus or an independently known branch endpoint.
        result["service_label"] = f"To {result['reported_final_stop_name']}"
        result["direction_evidence"] = "verified_reported_run_endpoint"
    if result["direction_label"]:
        result["service_label"] = f"{line} · {result['direction_label']}" if line else result["direction_label"]
    return result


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
    """Retain detailed search qualifications for diagnostics and legacy callers."""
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


def rounded_delay_minutes(delay_seconds: float) -> int:
    """Shared display rounding only; raw signed delay calculations are unchanged."""
    return floor(abs(delay_seconds) / 60 + 0.5)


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
    minutes = rounded_delay_minutes(delay_seconds)
    unit = "minute" if minutes == 1 else "minutes"
    status = "early" if delay_seconds < 0 else "late"
    return f"About {minutes} {unit} {status} (estimated)."
