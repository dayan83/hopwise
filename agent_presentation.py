"""Optional per-turn passenger snapshots; no retrieval, inference or UI code."""

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from agent_trace import redact_text
from models import Departure, Disruption, Identifier, StopIdentifier
from departure_time import DepartureWindow
from departure_presentation import SearchPresentation


class _PresentationModel(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class PresentedStation(_PresentationModel):
    stop_id: StopIdentifier
    stop_name: str = Field(min_length=1)


class PresentedService(_PresentationModel):
    run_ref: str | None
    service_label: str | None
    line_label: str | None = None
    travel_direction: Literal["cityward", "outbound", "unknown"] = "unknown"
    direction_label: str | None = None
    direction_evidence: str | None = None
    direction_reference_version: str | None = None
    reported_final_stop_name: str | None = None
    # PTV's run label, not the passenger destination or verified physical terminus.
    destination_name: str | None
    scheduled_departure_utc: AwareDatetime | None
    estimated_departure_utc: AwareDatetime | None
    departure_time_description: str = Field(min_length=1)
    delay_seconds: float | None = Field(allow_inf_nan=False)
    delay_status: Literal["unknown", "matches_schedule", "early", "late"]
    passenger_delay_description: str = Field(min_length=1)
    platform_number: str | None
    confirmed_destination_stop_id: StopIdentifier | None
    disruption_ids: tuple[Identifier, ...] | None
    unresolved_disruption_ids: tuple[Identifier, ...]


class PresentedNoticeAssessment(_PresentationModel):
    departure_index: Annotated[int, Field(ge=0)] | None
    run_ref: str | None
    category: Literal["journey_relevant", "serious_uncertain", "general_notice", "contextual"]
    reason: str
    temporal_status: Literal["unknown", "within_window", "before_window", "after_window"]
    impact_kind: str


class PresentedNotice(_PresentationModel):
    disruption_id: Identifier | None
    title: str | None
    description: str | None
    disruption_status: str | None
    disruption_type: str | None
    from_date: AwareDatetime | None
    to_date: AwareDatetime | None
    category: Literal["journey_relevant", "serious_uncertain"]
    reason: str
    sources: tuple[Literal["associated", "contextual", "route"], ...]
    associated_run_refs: tuple[str, ...]
    assessments: tuple[PresentedNoticeAssessment, ...]
    impact_confirmed: Literal[False] = False


class DepartureSnapshot(_PresentationModel):
    board_type: Literal["ordinary_departures", "destination_matches"]
    origin: PresentedStation
    destination: PresentedStation | None
    retrieved_at_utc: AwareDatetime
    requested_count: Annotated[int, Field(ge=1, le=10)]
    status: Literal["ok", "partial"]
    services: tuple[PresentedService, ...]
    passenger_search_description: str | None
    notices: tuple[PresentedNotice, ...]
    all_clear_supported: Literal[False] = False
    departure_window: DepartureWindow | None = None
    search_presentation: SearchPresentation | None = None

    @model_validator(mode="after")
    def validate_scope(self):
        if len(self.services) > self.requested_count:
            raise ValueError("Presentation contains more services than requested")
        if self.board_type == "ordinary_departures":
            if self.destination is not None or any(row.confirmed_destination_stop_id is not None for row in self.services):
                raise ValueError("An ordinary board cannot confirm a destination stop")
        elif self.destination is None or any(
                row.confirmed_destination_stop_id != self.destination.stop_id for row in self.services):
            raise ValueError("Destination matches require the validated requested destination")
        if self.status == "partial" and not self.passenger_search_description:
            raise ValueError("A partial board requires its existing search limitation")
        for notice in self.notices:
            if not notice.assessments:
                raise ValueError("Selected notices require their existing relevance assessments")
            for assessment in notice.assessments:
                index = assessment.departure_index
                if index is None:
                    if self.services:
                        raise ValueError("Notice assessment has no departure reference")
                elif index >= len(self.services) or assessment.run_ref != self.services[index].run_ref:
                    raise ValueError("Notice assessment refers to a different service")
        return self


def _text(value, secrets):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid presentation text")
    return redact_text(value, secrets=secrets)


def _station(stations, stop_id, secrets):
    record = stations[stop_id]
    if type(record["stop_id"]) is not int or record["stop_id"] != stop_id or not record["stop_name"].strip():
        raise ValueError("Missing validated station identity")
    return PresentedStation(stop_id=stop_id, stop_name=_text(record["stop_name"], secrets))


def _timestamp(value):
    if not isinstance(value, (str, datetime)):
        raise ValueError("Missing presentation retrieval timestamp")
    return TypeAdapter(AwareDatetime).validate_python(value).astimezone(timezone.utc)


def _notices(board, secrets):
    # Resolve server-generated references through known arrays, never eval/reflection.
    records = {}
    for index, entry in enumerate(board["departures"]):
        for number, notice in enumerate(entry["associated_disruptions"]):
            records[f"departures[{index}].associated_disruptions[{number}]"] = notice
    for index, notice in enumerate(board["contextual_notices"]):
        records[f"contextual_notices[{index}]"] = notice
    for route_id, notices in board["route_notices"].items():
        for index, notice in enumerate(notices):
            records[f"route_notices[{route_id}][{index}]"] = notice
    selection = board["passenger_notice_selection"]
    if selection["all_clear_supported"] is not False:
        raise ValueError("Notice selection cannot establish an all-clear")
    selected = []
    for item in selection["main"]:
        if item["impact_confirmed"] is not False:
            raise ValueError("Notice selection does not prove a specific train impact")
        notice = Disruption.model_validate(records[item["notice_ref"]])
        if notice.disruption_id != item["disruption_id"]:
            raise ValueError("Notice identity does not match selection")
        selected.append(PresentedNotice(
            disruption_id=notice.disruption_id, title=_text(notice.title, secrets),
            description=_text(notice.description, secrets), disruption_status=_text(notice.disruption_status, secrets),
            disruption_type=_text(notice.disruption_type, secrets), from_date=notice.from_date, to_date=notice.to_date,
            category=item["category"], reason=_text(item["reason"], secrets), sources=tuple(item["sources"]),
            associated_run_refs=tuple(_text(ref, secrets) for ref in item["associated_run_refs"]),
            assessments=tuple(PresentedNoticeAssessment(
                departure_index=row["departure_index"], run_ref=_text(row["run_ref"], secrets),
                category=row["category"], reason=_text(row["reason"], secrets),
                temporal_status=row["temporal_status"], impact_kind=_text(row["impact_kind"], secrets))
                for row in item["assessments"])))
    return tuple(selected)


def _departure_snapshot(name, arguments, result, context, secrets):
    destination_board = name == "get_departures_to_destination"
    origin_id = arguments["origin_stop_id" if destination_board else "stop_id"]
    if not destination_board and origin_id not in context.known_stop_ids:
        raise ValueError("Origin was not validated for this board")
    origin = _station(context.resolved_stations, origin_id, secrets)
    destination = None
    if destination_board:
        destination = _station(context.resolved_stations, arguments["destination_stop_id"], secrets)
        if result["origin"]["stop_id"] != origin.stop_id or result["destination"]["stop_id"] != destination.stop_id:
            raise ValueError("Tool result has a different journey scope")
    board = result["board"]
    if board["stop_id"] != origin.stop_id:
        raise ValueError("Tool result has a different boarding station")
    services = []
    for entry in board["departures"]:
        raw = entry["departure"]
        departure = Departure.model_validate(raw)
        if departure.stop_id not in (None, origin.stop_id) or destination_board and departure.stop_id != origin.stop_id:
            raise ValueError("Departure has a different boarding station")
        services.append(PresentedService(
            run_ref=_text(departure.run_ref, secrets), service_label=_text(raw["service_label"], secrets),
            line_label=_text(raw.get("line_label"), secrets), travel_direction=raw.get("travel_direction", "unknown"),
            direction_label=_text(raw.get("direction_label"), secrets),
            direction_evidence=_text(raw.get("direction_evidence"), secrets),
            direction_reference_version=_text(raw.get("direction_reference_version"), secrets),
            reported_final_stop_name=_text(raw.get("reported_final_stop_name"), secrets),
            destination_name=_text(departure.destination_name, secrets),
            scheduled_departure_utc=departure.scheduled_departure_utc,
            estimated_departure_utc=departure.estimated_departure_utc,
            departure_time_description=_text(raw["departure_time_description"], secrets),
            delay_seconds=raw["delay_seconds"], delay_status=raw["delay_status"],
            passenger_delay_description=_text(raw["passenger_delay_description"], secrets),
            platform_number=_text(departure.platform_number, secrets),
            confirmed_destination_stop_id=destination.stop_id if destination else None,
            disruption_ids=tuple(departure.disruption_ids) if departure.disruption_ids is not None else None,
            unresolved_disruption_ids=tuple(entry["unresolved_disruption_ids"])))
    return DepartureSnapshot(
        board_type="destination_matches" if destination_board else "ordinary_departures",
        origin=origin, destination=destination,
        retrieved_at_utc=_timestamp(result["checked_at_utc" if destination_board else "retrieved_at_utc"]),
        requested_count=arguments["limit"], status=result["status"] if destination_board else "ok",
        services=tuple(services), passenger_search_description=(
            _text(result["passenger_search_description"], secrets) if destination_board else
            _text(result.get("passenger_search_description"), secrets)),
        notices=_notices(board, secrets), departure_window=(
            DepartureWindow.model_validate(result["departure_window"]) if result.get("departure_window") is not None else None),
        search_presentation=(SearchPresentation.model_validate(result["search_presentation"])
                             if result.get("search_presentation") is not None else None))


class PresentationCollector:
    """Caller-owned for one turn; never a transport cache or diagnostic trace.

    Construct a new collector per invocation/session. reset() also makes accidental
    sequential reuse safe. Concurrent sharing is unsupported. Projection failures
    suppress the snapshot without changing the answer or raising data diagnostics.
    """

    def __init__(self):
        self.reset()

    @property
    def snapshot(self) -> DepartureSnapshot | None:
        return self._published

    @property
    def has_departure_context(self) -> bool:
        """Whether this turn can display a board header, including empty boards."""
        return not self._blocked and (self._pending if self._active else self._published) is not None

    @property
    def has_departure_cards(self) -> bool:
        """Whether this turn can cover train details without suppressing other tool results."""
        view = self._pending if self._active else self._published
        return view is not None and bool(view.services) and not self.has_additional_results and not self._blocked

    def reset(self):
        self._published = None
        self._pending = None
        self._blocked = False
        self._departure_attempts = 0
        self._active = True
        self.has_additional_results = False
        self.response_intent: Literal["departures", "journey_disruptions"] = "departures"

    def discard(self):
        self._published = self._pending = None
        self._blocked = True
        self._active = False

    def publish(self):
        if self._active:
            self._published = None if self._blocked else self._pending
            self._pending = None
            self._active = False

    def record_tool(self, name, arguments, result, context, *, secrets=()):
        if not self._active or self._blocked:
            return
        # UI-only coverage flag; snapshot projection/publication stays unchanged.
        if name not in {"search_stations", "get_departures_with_disruptions", "get_departures_to_destination"}:
            self.has_additional_results = True
        if (not isinstance(arguments, dict) or not isinstance(result, dict)
                or result.get("ok") is not True or result.get("error") is not None
                or name == "search_stations" and getattr(context, "selected_station", None) is None
                or result.get("status") in ("unknown_line", "ambiguous_line")):
            self.discard()
            return
        if name not in {"get_departures_with_disruptions", "get_departures_to_destination"}:
            return
        self._departure_attempts += 1
        if self._departure_attempts > 1:
            self.discard()
            return
        try:
            self._pending = _departure_snapshot(name, arguments, result, context, secrets)
        except (ValueError, TypeError, KeyError, AttributeError):
            # Includes Pydantic validation failures. Never forward their raw inputs.
            self.discard()
