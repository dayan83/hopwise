"""Resolve a train line from PTV data, retaining notice status and scope evidence."""

from collections.abc import Callable
from datetime import datetime, timezone

import httpx
from pydantic import ValidationError

from models import Disruption, LineDisruptionNotice, LineDisruptions
from line_disruption_relevance import annotate_line_notice
from ptv import PTVConfig, PTVRequestError, get_disruptions_for_route, get_train_routes


def _name(value: str) -> str:
    return ' '.join(value.split()).casefold().removesuffix(' line').strip()


def _date_relation(notice: Disruption, reference: datetime) -> str:
    if notice.from_date is None or notice.to_date is None:
        return 'unknown'
    if notice.from_date >= notice.to_date:
        return 'invalid_window'
    if reference < notice.from_date:
        return 'before_window'
    if reference >= notice.to_date:
        return 'after_window'
    return 'within_window'


def get_line_disruptions(line_name: str, *, config: PTVConfig | None = None,
                         transport: httpx.BaseTransport | None = None,
                         clock: Callable[[], datetime] | None = None) -> LineDisruptions:
    """Two HTTP requests at most; a partial name never silently selects a line.

    Status groups reflect PTV labels, not an inferred verdict of current impact.
    All returned metro/general notices remain available, including broader context.
    Invalid records fail safely instead of returning a misleading empty result.
    """
    if (not isinstance(line_name, str) or not 3 <= len(line_name.strip()) <= 100
            or not _name(line_name) or _name(line_name).isnumeric()
            or any(ord(char) < 32 or ord(char) == 127 for char in line_name)):
        raise ValueError('Use a metropolitan train line name')
    config = config or PTVConfig.from_env()
    routes = get_train_routes(config, transport=transport)
    term = _name(line_name)
    exact = [route for route in routes if _name(route.route_name) == term]
    selected = exact[0] if len(exact) == 1 else None
    if selected is None:
        matches = exact or [route for route in routes if term in _name(route.route_name)]
        status = 'ambiguous_line' if matches else 'unknown_line'
        choices = '; '.join(dict.fromkeys(route.route_name for route in matches))
        clarification = (f'Which metropolitan train line do you mean: {choices}? Please give the full line name.'
                         if choices else 'No matching metropolitan train line was found. Which train line do you mean?')
        return LineDisruptions(line_name=line_name.strip(), status=status, matches=matches, clarification=clarification)

    records = get_disruptions_for_route(selected.route_id, config=config, transport=transport, strict_response=True)
    reference = clock() if clock else datetime.now(timezone.utc)
    if not isinstance(reference, datetime) or reference.utcoffset() is None:
        raise ValueError('Line disruption retrieval requires an aware clock')
    entries = []
    try:
        for record in records:
            notice = Disruption.model_validate(record)
            route_refs = [route for route in notice.routes or []
                          if type(route.get('route_id')) is int and route['route_id'] >= 0]
            matched = any(route['route_id'] == selected.route_id and (
                route.get('route_type') is None or type(route['route_type']) is int and route['route_type'] == 0)
                for route in route_refs)
            scope = ('explicit_route_match' if matched else
                     'other_routes_listed' if route_refs else 'unspecified')
            status = (notice.disruption_status or '').strip().casefold()
            entry = LineDisruptionNotice(disruption=notice, route_scope=scope,
                status_group=status if status in {'current', 'planned'} else 'other',
                date_relation=_date_relation(notice, reference))
            entries.append(annotate_line_notice(entry, selected, routes))
    except ValidationError:
        raise PTVRequestError('PTV returned invalid structured line disruption data') from None
    entries.sort(key=lambda entry: entry.presentation_priority)
    return LineDisruptions(line_name=line_name.strip(), status='resolved' if entries else 'no_records',
                           line=selected, notices=entries, retrieved_at_utc=reference)
