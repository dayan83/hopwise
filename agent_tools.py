"""Validated adapters exposing existing Hopwise functions to the LLM."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

import departure_service
import destination_service
import line_disruption_service
from conversation import resolve_station
from destination_policy import DestinationRequestPolicy
from departure_notices import select_departure_notices
from departure_time import DepartureWindow, TimeClarification
from departure_continuation import ContinuationCursor, continuation_description
from departure_presentation import (departure_time_description, passenger_delay_description,
                                   passenger_search_description, service_description, search_presentation)
import ptv
from models import Departure, DepartureBoard, Disruption
from station_names import station_name_key


class ToolArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class SearchStationsArguments(ToolArguments):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=100)]

    @field_validator("query")
    @classmethod
    def reject_numeric_names(cls, value):
        if value.isnumeric():
            raise ValueError("Use a station name, not a number")
        return value


class DeparturesArguments(ToolArguments):
    stop_id: int = Field(ge=1)
    limit: int = Field(ge=1, le=10)


class DestinationDeparturesArguments(ToolArguments):
    origin_stop_id: int = Field(ge=1)
    destination_stop_id: int = Field(ge=1)
    limit: int = Field(default=3, ge=1, le=10)


class LineDisruptionsArguments(ToolArguments):
    line_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=100)]

    @field_validator("line_name")
    @classmethod
    def reject_invalid_names(cls, value):
        if value.isnumeric() or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Use a train line name, not an identifier")
        return value


DESTINATION_CANDIDATE_LIMIT = 20
DESTINATION_PATTERN_REQUEST_LIMIT = 10


@dataclass
class ToolContext:
    """Per-question provenance and server-side dependencies, never sent to the LLM."""

    known_stop_ids: set[int] = field(default_factory=set)
    config: ptv.PTVConfig | None = field(default=None, repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    resolved_stations: dict[int, dict] = field(default_factory=dict)
    selected_station: dict | None = None
    destination_search_diagnostics: dict | None = field(default=None, repr=False)
    departure_window: DepartureWindow | None = None
    clock: Callable[[], datetime] | None = field(default=None, repr=False)
    departure_attempted: bool = False
    continuation: ContinuationCursor | None = None
    additional_count: int | None = None
    clarification_requirements: dict[str, str] = field(default_factory=dict)
    clarification_stops: dict[str, int] = field(default_factory=dict)
    clarification_destination_required: bool = False
    result_limit: int | None = None

    def now(self):
        return self.clock() if self.clock is not None else datetime.now(timezone.utc)


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}


def _search_stations(arguments: SearchStationsArguments, context: ToolContext) -> dict:
    context.selected_station = None
    stations = ptv.search_stations(arguments.query, context.config, transport=context.transport)
    if any(type(station["stop_id"]) is not int or station["stop_id"] < 1 for station in stations):
        raise ValueError("Invalid station identifier in search response")
    selected = resolve_station(arguments.query, stations)
    context.selected_station = selected
    if selected is None:
        context.known_stop_ids.clear()
        context.resolved_stations.clear()
        context.clarification_stops.clear()
    else:
        context.known_stop_ids.add(selected["stop_id"])
        context.resolved_stations[selected["stop_id"]] = dict(selected)
        for role, name in context.clarification_requirements.items():
            if station_name_key(name) in {station_name_key(arguments.query), station_name_key(selected["stop_name"])}:
                context.clarification_stops[role] = selected["stop_id"]
    return {"ok": True, "stations": stations}


def _local(value: datetime | None, melbourne: ZoneInfo) -> str | None:
    return value.astimezone(melbourne).strftime("%Y-%m-%d %H:%M:%S %Z") if value is not None else None


def _notice_output(notice: Disruption, melbourne: ZoneInfo, *, boarding_stop_id: int,
                   departure: Departure | None = None) -> dict:
    result = notice.model_dump(mode="json")
    for name in ("from_date", "to_date", "last_updated"):
        result[name + "_local"] = _local(getattr(notice, name), melbourne)
    result["relevance"] = departure_service.assess_disruption_relevance(
        notice, boarding_stop_id, departure)
    return result


def _board_output(board: DepartureBoard, *, reference_time: datetime, destination_stop_id=None) -> dict:
    melbourne = ZoneInfo("Australia/Melbourne")
    result = board.model_dump(mode="json")
    for item, entry in zip(result["departures"], board.departures, strict=True):
        departure = entry.departure
        item["departure"].update(service_description(departure, pattern=getattr(entry, "stopping_pattern", None)))
        item["departure"]["scheduled_local"] = _local(departure.scheduled_departure_utc, melbourne)
        item["departure"]["estimated_local"] = _local(departure.estimated_departure_utc, melbourne)
        item["departure"]["departure_time_description"] = departure_time_description(
            departure.scheduled_departure_utc, departure.estimated_departure_utc,
            reference_time=reference_time)
        delay = departure_service.departure_delay(departure)
        item["departure"]["delay_seconds"] = delay.total_seconds() if delay is not None else None
        item["departure"].update(departure_service.interpret_delay(item["departure"]["delay_seconds"]))
        item["departure"]["passenger_delay_description"] = passenger_delay_description(
            item["departure"]["delay_seconds"])
        item["associated_disruptions"] = [
            _notice_output(notice, melbourne, boarding_stop_id=board.stop_id, departure=departure)
            for notice in entry.associated_disruptions]
    result["contextual_notices"] = [
        _notice_output(notice, melbourne, boarding_stop_id=board.stop_id)
        for notice in board.contextual_notices]
    result["route_notices"] = {
        str(route_id): [_notice_output(notice, melbourne, boarding_stop_id=board.stop_id)
                        for notice in notices]
        for route_id, notices in board.route_notices.items()}
    result["passenger_notice_selection"] = select_departure_notices(board, destination_stop_id=destination_stop_id)
    return result


def _get_departures(arguments: DeparturesArguments, context: ToolContext) -> dict:
    if arguments.stop_id not in context.known_stop_ids:
        return _error("unverified_stop_id", "Use a stop_id returned by a successful station search in this question.")
    if context.continuation is not None and not context.continuation.matches(arguments.stop_id, None, context.departure_window):
        return _error("continuation_scope_changed", "Retrieve a new board for the changed journey before requesting additional trains.")
    if context.departure_window is not None:
        context.departure_window.request_time(context.now())
    context.departure_attempted = True
    options = {"departure_window": context.departure_window, "clock": context.now} if context.departure_window else {}
    if context.continuation is not None:
        options.update(continuation=context.continuation, clock=context.now)
    board = departure_service.get_departures_with_disruptions(
        arguments.stop_id, max_results=arguments.limit, config=context.config, transport=context.transport,
        **options)
    retrieved = context.now()
    if context.departure_window is not None:
        board = board.model_copy(update={"departures": [entry for entry in board.departures
            if context.departure_window.contains(
                entry.departure.estimated_departure_utc or entry.departure.scheduled_departure_utc, now=retrieved)]})
    output = {"ok": True, "timezone": "Australia/Melbourne", "board": _board_output(board, reference_time=retrieved),
              "retrieved_at_utc": retrieved.isoformat()}
    if context.departure_window is not None:
        output["departure_window"] = context.departure_window.model_dump(mode="json")
        output["time_filter_metadata"] = {"source_records": board.source_departure_count,
            "unverifiable_times": board.time_filter_unknowns, "returned_count": len(board.departures),
            "complete_timetable": False}
        if board.time_filter_unknowns:
            output["passenger_search_description"] = (
                "Some returned services have unavailable departure times and could not be checked against the requested window.")
    _add_continuation(output, context, arguments.limit)
    output["search_presentation"] = search_presentation(
        returned_count=len(board.departures), requested_count=arguments.limit,
        missing_times=board.time_filter_unknowns + sum(
            row.departure.scheduled_departure_utc is None and row.departure.estimated_departure_utc is None
            for row in board.departures), continuation=context.continuation is not None).model_dump(mode="json")
    return output


def _add_continuation(output, context, limit):
    if context.continuation is None or not output.get("ok"):
        return
    output["continuation"] = {"additional_count": limit,
        "after_previously_shown_utc": context.continuation.boundary_utc.isoformat(),
        "same_time_unshown_eligible": True, "complete_timetable": False}
    description = continuation_description(limit, len(output["board"]["departures"]))
    output["passenger_search_description"] = description + " " + (output.get("passenger_search_description") or "")


def _get_departures_to_destination(arguments: DestinationDeparturesArguments, context: ToolContext) -> dict:
    if arguments.origin_stop_id not in context.resolved_stations:
        return _error("unverified_origin_stop_id", "Resolve an unambiguous origin with search_stations in this question.")
    if arguments.destination_stop_id not in context.resolved_stations:
        return _error("unverified_destination_stop_id", "Resolve an unambiguous destination with search_stations in this question.")
    if context.continuation is not None and not context.continuation.matches(arguments.origin_stop_id, arguments.destination_stop_id, context.departure_window):
        return _error("continuation_scope_changed", "Retrieve a new board for the changed journey before requesting additional trains.")
    if context.departure_window is not None:
        context.departure_window.request_time(context.now())
    context.departure_attempted = True
    result = destination_service.get_departures_to_destination(
        arguments.origin_stop_id, arguments.destination_stop_id, limit=arguments.limit,
        candidate_limit=DESTINATION_CANDIDATE_LIMIT, max_pattern_requests=DESTINATION_PATTERN_REQUEST_LIMIT,
        request_policy=DestinationRequestPolicy.from_env(),
        config=context.config, transport=context.transport, clock=context.now,
        **({"continuation": context.continuation} if context.continuation else {}),
        **({"departure_window": context.departure_window} if context.departure_window else {}))
    context.destination_search_diagnostics = result.diagnostics.model_dump(mode="json")
    output = {"ok": result.status != "unavailable", "timezone": "Australia/Melbourne",
              "origin": dict(context.resolved_stations[arguments.origin_stop_id]),
              "destination": dict(context.resolved_stations[arguments.destination_stop_id]),
              "limit": arguments.limit, "status": result.status, "reason": result.reason,
              "search_metadata": result.metadata.model_dump(mode="json"),
              "checked_at_utc": result.checked_at_utc.isoformat(),
              "ordering_scope": "confirmed_matches_within_inspected_candidates"}
    if context.departure_window is not None:
        output["departure_window"] = context.departure_window.model_dump(mode="json")
    # origin/destination are passenger selections. Nested departure.destination_name
    # remains the PTV run label; it never supplies the stopping-pattern evidence.
    if result.status == "unavailable":
        output.update(_error("data_unavailable", "PTV departure data could not be retrieved; this is not a successful empty search."))
        return output
    # Reuse the established time/delay/notice serializer, with confirmed matches
    # only. The full candidate list and stopping patterns never enter the prompt.
    output["board"] = _board_output(DepartureBoard(
        stop_id=arguments.origin_stop_id, departures=result.matches,
        contextual_notices=result.contextual_notices, route_notices=result.route_notices),
        reference_time=result.checked_at_utc, destination_stop_id=arguments.destination_stop_id)
    output["passenger_search_description"] = passenger_search_description(
        unknown_count=result.metadata.unknown_verifications + result.metadata.outside_selection_unknowns,
        limit_reached=result.metadata.search_limit_reached,
        returned_count=len(result.matches), requested_count=arguments.limit,
        ordering=result.diagnostics.ordering, source_coverage=result.metadata.source_coverage)
    _add_continuation(output, context, arguments.limit)
    output["search_presentation"] = search_presentation(
        returned_count=len(result.matches), requested_count=arguments.limit,
        metadata=output["search_metadata"], ordering=(result.diagnostics.ordering.model_dump(mode="json")
            if result.diagnostics.ordering is not None else None),
        unknown_reasons=result.diagnostics.unknown_by_reason,
        missing_times=result.diagnostics.ordering.untimed if result.diagnostics.ordering is not None else 0,
        continuation=context.continuation is not None, partial=result.status == "partial").model_dump(mode="json")
    return output


def _get_line_disruptions(arguments: LineDisruptionsArguments, context: ToolContext) -> dict:
    result = line_disruption_service.get_line_disruptions(arguments.line_name, config=context.config,
        transport=context.transport, clock=lambda: datetime.now(timezone.utc))
    output = {"ok": True, "timezone": "Australia/Melbourne", **result.model_dump(mode="json")}
    melbourne = ZoneInfo("Australia/Melbourne")
    output["retrieved_at_local"] = _local(result.retrieved_at_utc, melbourne)
    for item, entry in zip(output["notices"], result.notices, strict=True):
        for name in ("from_date", "to_date", "last_updated"):
            item["disruption"][name + "_local"] = _local(getattr(entry.disruption, name), melbourne)
    return output


# Only allowlisted adapters can run; names are never evaluated as Python.
_TOOLS = MappingProxyType({
    "search_stations": (SearchStationsArguments, _search_stations,
        "Find Melbourne metropolitan train stations by name. Use the returned names, suburbs and stop IDs to select a station."),
    "get_departures_with_disruptions": (DeparturesArguments, _get_departures,
        "Get upcoming trains and ID-associated disruption notices for a stop returned by search_stations. Use limit=3 unless another count is requested."),
    "get_departures_to_destination": (DestinationDeparturesArguments, _get_departures_to_destination,
        "Get confirmed upcoming services from an unambiguously searched origin to an unambiguously searched destination. Use limit=3 unless another count is requested. Searches and API work are bounded; unknown services are not non-matches."),
    "get_line_disruptions": (LineDisruptionsArguments, _get_line_disruptions,
        "Resolve a named Melbourne metropolitan train line and retrieve its route-level disruption notices. Use for line disruptions, cancellations or what is happening on a line. No departure station or route ID is required."),
})


def _strict_schema(arguments):
    schema = arguments.model_json_schema()
    # Responses strict schemas require explicit fields, including default counts.
    # Python callers may omit the new tool's count; validation then supplies 3.
    schema["required"] = list(schema["properties"])
    for definition in schema["properties"].values():
        definition.pop("default", None)
    return schema


TOOL_DEFINITIONS = [
    {"type": "function", "name": name, "description": description, "strict": True,
     "parameters": _strict_schema(arguments)}
    for name, (arguments, _, description) in _TOOLS.items()
]


def _clarification_error(name, arguments, context):
    """Bind a short clarification reply to fresh search results before any PTV board call."""
    if not context.clarification_requirements:
        return None
    if name == "get_departures_with_disruptions":
        if (context.clarification_destination_required
                or context.clarification_stops.get("origin") != arguments.stop_id):
            return _error("clarification_role_mismatch", "Preserve the clarified journey roles. Revalidate the origin and destination and use the destination tool when required.")
    elif name == "get_departures_to_destination":
        supplied = {"origin": arguments.origin_stop_id, "destination": arguments.destination_stop_id}
        if any(context.clarification_stops.get(role) != supplied[role]
               for role in context.clarification_requirements):
            return _error("clarification_role_mismatch", "Use the freshly searched station in its clarified origin or destination role; do not swap the journey stations.")
    elif name == "get_line_disruptions":
        return _error("clarification_role_mismatch", "Resume the pending station journey question; a station reply is not a new train-line query.")
    return None


def execute_tool(name: str, arguments_json: str, context: ToolContext, *,
                 on_result: Callable[[dict | None, dict], None] | None = None) -> dict:
    """Validate and execute an allowlisted tool, returning safe JSON-compatible data.

    The optional observer receives validated arguments (None for rejected input)
    and the existing result. It never receives raw invalid arguments or errors.
    """
    context.destination_search_diagnostics = None
    def finish(result, arguments=None):
        if on_result is not None:
            on_result(arguments.model_dump() if arguments is not None else None, result)
        return result

    if not isinstance(name, str) or name not in _TOOLS:
        return finish(_error("unknown_tool", "That tool is not available. Use a declared tool."))
    arguments_model, handler, _ = _TOOLS[name]
    try:
        arguments = arguments_model.model_validate_json(arguments_json)
    except ValidationError:
        if name == "search_stations":
            context.resolved_stations.clear()
            context.selected_station = None
            context.known_stop_ids.clear()
            context.clarification_stops.clear()
        return finish(_error("invalid_arguments", "Arguments must follow the tool schema: station or line names, positive searched stop IDs and an integer limit from 1 to 10."))
    rejected = _clarification_error(name, arguments, context)
    if rejected is not None:
        return finish(rejected, arguments)
    if name in {"get_departures_with_disruptions", "get_departures_to_destination"}:
        count = context.additional_count if context.additional_count is not None else context.result_limit
        if count is not None:
            try:
                arguments = arguments_model.model_validate({**arguments.model_dump(), "limit": count})
            except ValidationError:
                return finish(_error("invalid_arguments", "Departure counts must be integers from 1 to 10."))
    try:
        result = handler(arguments, context)
    except TimeClarification:
        return finish(_error("time_clarification", "Please specify a new future Melbourne departure time; the remembered departure window has ended."), arguments)
    except (ptv.PTVRequestError, ValueError, ZoneInfoNotFoundError):
        if name == "search_stations":
            context.resolved_stations.clear()
            context.selected_station = None
            context.known_stop_ids.clear()
            context.clarification_stops.clear()
        # Never forward exception text, which may contain credentials or signed URLs.
        result = _error("data_unavailable", "PTV data could not be retrieved. Check server configuration or try again later.")
    return finish(result, arguments)
