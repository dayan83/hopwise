"""Minimal authenticated access to the PTV Timetable API V3."""

import hashlib
import hmac
import logging
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
from dotenv import load_dotenv
from pydantic import ValidationError

from models import Departure, DeparturesResponse, Disruption, PatternRun, PatternStop, StoppingPattern, TrainRoute
import safe_logging  # Install stable HTTP-log protection before any requests.
from operational_metrics import ptv_request
from station_names import canonical_search_term


@dataclass(frozen=True)
class PTVConfig:
    dev_id: str = field(repr=False)
    api_key: str = field(repr=False)
    base_url: str

    def __post_init__(self):
        if any(not isinstance(value, str) or not value.strip() for value in (self.dev_id, self.api_key)):
            raise ValueError("PTV developer ID and API key are required")
        try:
            url = httpx.URL(self.base_url)
            valid = (url.scheme == "https" and url.host
                     and url.path == "/" and not url.query
                     and not url.fragment and not url.userinfo)
        except (httpx.InvalidURL, TypeError):
            valid = False
        if not valid:
            raise ValueError("PTV_BASE_URL must be an HTTPS origin URL")

    @classmethod
    def from_env(cls, env_path: str | Path | None = None) -> "PTVConfig":
        load_dotenv(env_path or Path(__file__).with_name(".env"), override=False)
        names = ("PTV_DEV_ID", "PTV_API_KEY", "PTV_BASE_URL")
        values = [os.environ.get(name, "").strip() for name in names]
        missing = [name for name, value in zip(names, values) if not value]
        if missing:
            raise ValueError("Missing required environment variables: " + ", ".join(missing))
        return cls(*values)


class PTVAuth(httpx.Auth):
    """Sign the exact encoded path and query sent by httpx."""

    def __init__(self, dev_id: str, api_key: str):
        self._dev_id = dev_id
        self._api_key = api_key.encode("utf-8")

    def auth_flow(self, request):
        url = request.url.copy_remove_param("signature").copy_set_param("devid", self._dev_id)
        signature = hmac.new(self._api_key, url.raw_path, hashlib.sha1).hexdigest().upper()
        request.url = url.copy_add_param("signature", signature)
        yield request


class PTVRequestError(RuntimeError):
    """A request failed; messages intentionally omit authenticated URLs."""


class PTVTimeoutError(PTVRequestError):
    """A sanitized HTTP timeout; callers can distinguish a local time limit."""


def get_route_types(config: PTVConfig | None = None, *,
                    transport: httpx.BaseTransport | None = None) -> dict:
    return _get_json("/v3/route_types", config, transport=transport)


def get_train_routes(config: PTVConfig | None = None, *,
                     transport: httpx.BaseTransport | None = None) -> list[TrainRoute]:
    """Fetch the metropolitan train catalogue; route IDs always come from PTV."""
    payload = _get_json("/v3/routes", config, params={"route_types": "0"}, transport=transport)
    if (not isinstance(payload, dict) or not isinstance(payload.get("routes"), list)
            or isinstance(payload.get("status"), dict) and payload["status"].get("health") == 0):
        raise PTVRequestError("PTV returned unavailable or invalid route information")
    routes = {}
    try:
        for record in payload["routes"]:
            if not isinstance(record, dict) or type(record.get("route_type")) is not int:
                raise ValueError
            if record["route_type"] != 0:
                continue
            route = TrainRoute.model_validate(record)
            if not route.route_name.strip():
                raise ValueError
            if route.route_id in routes and routes[route.route_id] != route:
                raise ValueError
            routes[route.route_id] = route
    except (ValidationError, ValueError):
        raise PTVRequestError("PTV returned invalid metropolitan train route data") from None
    return list(routes.values())


def search_stations(name: str, config: PTVConfig | None = None, *,
                    transport: httpx.BaseTransport | None = None) -> list[dict]:
    """Return all matching metropolitan train stops; an empty list means no match.

    Multiple matches are retained for the caller to disambiguate using name,
    suburb and stop ID. PTV searches names by substring, not exact equality.
    """
    term = name.strip()
    if len(term) < 3 or term.isnumeric():
        raise ValueError("Station name must contain at least three characters and not be numeric")
    term = canonical_search_term(term)
    payload = _get_json(
        "/v3/search/" + quote(term, safe=""), config,
        params={"route_types": "0", "include_outlets": "false",
                "match_stop_by_suburb": "false", "match_route_by_suburb": "false"},
        transport=transport,
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("stops"), list):
        raise PTVRequestError("PTV returned an invalid station search response")
    stations = []
    for stop in payload["stops"]:
        if not isinstance(stop, dict):
            raise PTVRequestError("PTV returned an invalid station search response")
        if stop.get("route_type") != 0:
            continue
        if (not isinstance(stop.get("stop_name"), str)
                or not isinstance(stop.get("stop_id"), int)):
            raise PTVRequestError("PTV returned an invalid station search response")
        stations.append({"stop_name": stop["stop_name"],
                         "stop_suburb": stop.get("stop_suburb") or "",
                         "stop_id": stop["stop_id"], "route_type": 0})
    return stations


def get_departures(stop_id: int, route_type: int = 0, max_results: int = 5, *,
                   config: PTVConfig | None = None,
                   transport: httpx.BaseTransport | None = None, date_utc: datetime | None = None) -> list[dict]:
    """Return departures in PTV response order, retaining UTC times unchanged.

    Missing fields are None, including estimates that PTV does not provide.
    Empty departures return []; malformed response structures raise PTVRequestError.
    """
    payload = _get_departures_payload(stop_id, route_type, max_results, config=config,
                                      transport=transport, date_utc=date_utc)
    fields = ("route_id", "direction_id", "scheduled_departure_utc",
              "estimated_departure_utc", "platform_number")
    return [{field: departure.get(field) for field in fields}
            for departure in payload["departures"][:max_results]]


def get_departures_response(stop_id: int, route_type: int = 0, max_results: int = 5, *,
                            config: PTVConfig | None = None,
                            transport: httpx.BaseTransport | None = None,
                            record_selector=None, date_utc: datetime | None = None) -> DeparturesResponse:
    """Preserve departures, service names and expanded notices from one request.

    An optional destination-only selector receives the full raw departure list
    and returns validated records before name/notice enrichment. Ordinary callers
    retain the original provider-order prefix and strict response validation.
    """
    payload = _get_departures_payload(stop_id, route_type, max_results, config=config,
                                      transport=transport, expand_departure_details=True,
                                      validate_prefix=record_selector is None, date_utc=date_utc)
    routes = _expanded_lookup(payload.get("routes"), "route_id")
    runs = _expanded_lookup(payload.get("runs"), "run_ref")
    expanded = payload.get("disruptions")
    if expanded is None:
        expanded = {}
    if not isinstance(expanded, dict):
        raise PTVRequestError("PTV returned invalid expanded disruptions")
    try:
        departures = []
        # Ordinary callers retain provider-order slicing and strict validation.
        # The destination service can inspect the same full buffer before this
        # lossy boundary. Selection never changes the HTTP request parameters.
        records = (payload["departures"][:max_results] if record_selector is None else
                   [row.model_dump() for row in record_selector(payload["departures"])])
        for record in records:
            data = dict(record)
            route = routes.get(str(data.get("route_id")), {})
            run = runs.get(str(data.get("run_ref")), {})
            if data.get("route_name") is None:
                data["route_name"] = route.get("route_name")
            if data.get("destination_name") is None:
                data["destination_name"] = run.get("destination_name")
            departures.append(Departure.model_validate(data))
        notices = []
        for key, record in expanded.items():
            # Null/empty placeholders contain no details; let the service resolve the ID.
            if record is None or record == {}:
                continue
            if not isinstance(record, dict):
                raise PTVRequestError("PTV returned invalid expanded disruption details")
            data = dict(record)
            key_id = int(key) if str(key).isdecimal() else None
            if data.get("disruption_id") is None:
                if key_id is None:
                    raise PTVRequestError("PTV returned an invalid expanded disruption ID")
                data["disruption_id"] = key_id
            elif key_id is not None and data["disruption_id"] != key_id:
                raise PTVRequestError("PTV returned mismatched expanded disruption IDs")
            notices.append(Disruption.model_validate(_parse_disruption(data)))
        return DeparturesResponse(departures=departures, disruptions=notices,
                                  source_departure_count=len(payload["departures"]))
    except ValidationError:
        pass
    # Model errors may contain API input; expose only a safe summary.
    raise PTVRequestError("PTV returned invalid structured departure data")


def _expanded_lookup(records, identifier: str) -> dict[str, dict]:
    if records is None:
        return {}
    if not isinstance(records, dict):
        raise PTVRequestError("PTV returned invalid expanded route or run details")
    lookup = {}
    for key, record in records.items():
        if record is None:
            continue
        if not isinstance(record, dict):
            raise PTVRequestError("PTV returned invalid expanded route or run details")
        record_id = record.get(identifier)
        lookup[str(record_id if record_id is not None else key)] = record
    return lookup


def get_stopping_pattern(run_ref: str, route_type: int = 0, *, date_utc: datetime | None = None,
                         config: PTVConfig | None = None,
                         transport: httpx.BaseTransport | None = None,
                         timeout_seconds: float | None = None) -> StoppingPattern:
    """Fetch a whole run's pattern, including explicit skipped-stop information.

    run_ref comes from departures, not the deprecated numeric run_id. No stop_id
    filter is applied. Response order is retained; consumers order by
    departure_sequence. date_utc can bind the lookup to the departure's date/time.
    """
    if (not isinstance(run_ref, str) or not run_ref.strip() or run_ref != run_ref.strip()
            or run_ref in {".", ".."} or any(ord(char) < 32 or ord(char) == 127 for char in run_ref)):
        raise ValueError("run_ref must be a nonempty run reference without surrounding whitespace or control characters")
    if type(route_type) is not int or route_type < 0:
        raise ValueError("route_type must be a nonnegative integer")
    if timeout_seconds is not None and (type(timeout_seconds) not in (int, float)
            or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 10):
        raise ValueError("Pattern timeout must be positive and no more than 10 seconds")
    params: dict[str, str | list[str]] = {
        "expand": ["1", "3"],  # Stop and Run; no geometry or interchange expansion.
        "include_skipped_stops": "true", "include_geopath": "false",
        "include_advertised_interchange": "false",
    }
    if date_utc is not None:
        if not isinstance(date_utc, datetime) or date_utc.tzinfo is None or date_utc.utcoffset() is None:
            raise ValueError("date_utc must be a timezone-aware datetime")
        date_utc = date_utc.astimezone(timezone.utc)
        params["date_utc"] = date_utc.isoformat()
    payload = _get_json(f"/v3/pattern/run/{quote(run_ref, safe='')}/route_type/{route_type}",
                        config, params=params, transport=transport,
                        **({"timeout_seconds": timeout_seconds} if timeout_seconds is not None else {}))
    try:
        if not isinstance(payload, dict):
            raise ValueError
        stops = payload.get("stops")
        parsed_stops = None
        if stops is not None:
            if not isinstance(stops, dict):
                raise ValueError
            parsed_stops = {}
            for key, record in stops.items():
                if not str(key).isdecimal() or str(int(key)) != str(key) or not isinstance(record, dict):
                    raise ValueError
                stop = PatternStop.model_validate(record)
                if int(key) <= 0 or (stop.stop_id is not None and stop.stop_id != int(key)):
                    raise ValueError
                parsed_stops[int(key)] = stop
        runs = payload.get("runs")
        run = None
        if runs is not None:
            if not isinstance(runs, dict):
                raise ValueError
            for key, record in runs.items():
                if not isinstance(record, dict):
                    raise ValueError
                parsed_run = PatternRun.model_validate(record)
                if parsed_run.run_ref is not None and parsed_run.run_ref != key:
                    raise ValueError
                if key == run_ref:
                    run = parsed_run
        status = payload.get("status")
        if status is not None and not isinstance(status, dict):
            raise ValueError
        return StoppingPattern(run_ref=run_ref, route_type=route_type, date_utc=date_utc,
                               departures=payload.get("departures"), stops=parsed_stops, run=run,
                               health=status.get("health") if status else None)
    except (ValidationError, ValueError, TypeError):
        pass
    # As elsewhere in the client, model diagnostics never expose API input/URLs.
    raise PTVRequestError("PTV returned invalid stopping pattern data")


def _get_departures_payload(stop_id: int, route_type: int, max_results: int, *,
                            config: PTVConfig | None = None,
                            transport: httpx.BaseTransport | None = None,
                            expand_departure_details: bool = False,
                            validate_prefix: bool = True, date_utc: datetime | None = None) -> dict:
    for name, value, minimum in (("stop_id", stop_id, 1),
                                 ("route_type", route_type, 0),
                                 ("max_results", max_results, 1)):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}")
    params: dict[str, str | list[str]] = {"max_results": str(max_results)}
    if date_utc is not None:
        if not isinstance(date_utc, datetime) or date_utc.utcoffset() is None:
            raise ValueError("date_utc must be a timezone-aware datetime")
        params["date_utc"] = date_utc.astimezone(timezone.utc).isoformat()
    if expand_departure_details:
        # PTV's repeatable expansion parameter: Disruption, Route, Run.
        params["expand"] = ["5", "2", "3"]
    payload = _get_json(
        f"/v3/departures/route_type/{route_type}/stop/{stop_id}", config,
        params=params, transport=transport,
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("departures"), list):
        raise PTVRequestError("PTV returned an invalid departures response")
    if validate_prefix:
        for departure in payload["departures"][:max_results]:
            if not isinstance(departure, dict):
                raise PTVRequestError("PTV returned an invalid departures response")
    return payload


def get_disruptions_for_route(route_id: int, *, config: PTVConfig | None = None,
                              transport: httpx.BaseTransport | None = None,
                              strict_response: bool = False) -> list[dict]:
    """Return metro_train and general notices from the route-scoped endpoint.

    Preserve PTV statuses without inferring activity. Dates are aware UTC
    datetimes or None. General notices retain their broader grouping context.
    strict_response rejects omitted data/offline responses for line-wide queries;
    the existing optional-group contract remains the default for other callers.
    """
    if isinstance(route_id, bool) or not isinstance(route_id, int) or route_id < 0:
        raise ValueError("route_id must be a nonnegative integer")
    payload = _get_json(f"/v3/disruptions/route/{route_id}", config, transport=transport)
    if not isinstance(payload, dict):
        raise PTVRequestError("PTV returned an invalid disruptions response")
    groups = payload.get("disruptions")
    # Existing callers retain their optional-group contract. Line-wide queries
    # must distinguish an omitted/unavailable payload from an explicit empty one.
    if strict_response and (groups is None or isinstance(payload.get("status"), dict)
                            and payload["status"].get("health") == 0):
        raise PTVRequestError("PTV returned incomplete or unavailable disruption information")
    if groups is None:
        return []
    if not isinstance(groups, dict):
        raise PTVRequestError("PTV returned an invalid disruptions response")

    disruptions = []
    by_id = {}
    for group in ("metro_train", "general"):
        records = groups.get(group)
        if records is None:
            continue
        if not isinstance(records, list):
            raise PTVRequestError("PTV returned an invalid disruptions response")
        for record in records:
            disruption = _parse_disruption(record)
            disruption["source_groups"] = [group]
            disruption_id = disruption["disruption_id"]
            if disruption_id is None or disruption_id not in by_id:
                disruptions.append(disruption)
                if disruption_id is not None:
                    by_id[disruption_id] = disruption
                continue
            # Metro records come first. Keep their nonmissing scalar values,
            # while retaining additional scope and affected entities from duplicates.
            existing = by_id[disruption_id]
            if group not in existing["source_groups"]:
                existing["source_groups"].append(group)
            for field, value in disruption.items():
                if existing[field] is None:
                    existing[field] = value
                elif field in ("routes", "stops") and value is not None:
                    for entity in value:
                        if entity not in existing[field]:
                            existing[field].append(entity)
    return disruptions


def _parse_disruption(record) -> dict:
    if not isinstance(record, dict):
        raise PTVRequestError("PTV returned an invalid disruption record")
    disruption_id = record.get("disruption_id")
    if disruption_id is not None and (isinstance(disruption_id, bool)
            or not isinstance(disruption_id, int) or disruption_id < 0):
        raise PTVRequestError("PTV returned an invalid disruption ID")
    result = {"disruption_id": disruption_id}
    for field in ("title", "description", "disruption_status", "disruption_type", "url"):
        value = record.get(field)
        if value is not None and not isinstance(value, str):
            raise PTVRequestError("PTV returned an invalid disruption field")
        result[field] = value
    for field in ("from_date", "to_date", "last_updated"):
        result[field] = _parse_disruption_datetime(record.get(field))
    for field in ("routes", "stops"):
        value = record.get(field)
        if value is not None and (not isinstance(value, list)
                or any(not isinstance(entity, dict) for entity in value)):
            raise PTVRequestError("PTV returned invalid affected routes or stops")
        result[field] = [dict(entity) for entity in value] if value is not None else None
    return result


def _parse_disruption_datetime(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is not None:
                return timestamp.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    # Do not guess a timezone or expose the raw field in an error message.
    raise PTVRequestError("PTV returned an invalid disruption timestamp")


def _get_json(path: str, config: PTVConfig | None = None, *,
              params: dict[str, str | list[str]] | None = None,
              transport: httpx.BaseTransport | None = None, timeout_seconds: float = 10.0) -> dict:
    config = config or PTVConfig.from_env()
    error_type = PTVRequestError
    category, status = "invalid_json", None
    try:
        with httpx.Client(base_url=config.base_url,
                          auth=PTVAuth(config.dev_id, config.api_key),
                          timeout=timeout_seconds, transport=transport) as client:
            with ptv_request():
                response = client.get(path, params=params)
                response.raise_for_status()
                return response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        category = "http_status"
        message = f"PTV request failed (HTTP {status})"
    except httpx.TimeoutException:
        category = "timeout"
        message = "PTV request failed due to a network error"
        error_type = PTVTimeoutError
    except httpx.HTTPError:
        category = "network_error"
        message = "PTV request failed due to a network error"
    except ValueError:
        message = "PTV returned invalid JSON"
    logging.getLogger("hopwise.ptv").warning(
        "PTV request failed category=%s http_status=%s", category, status,
    )
    # Raise outside the handler so even traceback context contains no signed URL.
    raise error_type(message)
