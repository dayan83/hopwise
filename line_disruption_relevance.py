"""Conservative presentation hints from source notices, never journey verification.

Text matching is limited to explicit topics and route names in PTV fields, not
the agent's final Markdown. Unrecognised wording keeps an uncertain classification.
"""

import re

from models import LineDisruptionNotice, TrainRoute


def _positive(pattern: str, text: str) -> bool:
    for match in re.finditer(pattern, text, re.I):
        if re.search(r'\bnot\s+(?:unavailable|closed|restricted|out of service)\b', match.group(), re.I):
            continue
        prefix = re.split(r'[.!?;]', text[max(0, match.start() - 60):match.start()])[-1]
        denied = re.match(r'\s+(?:(?:is|are|was|were)\s+)?not\s+(?:required|needed|expected|reported|planned)\b',
                          text[match.end():], re.I)
        if not denied and not re.search(r'\b(?:no|not|without|never)\b(?:\W+\w+){0,3}\W*$', prefix, re.I):
            return True
    return False


def _impact(notice):
    title = notice.title or ''
    details = ' '.join((title, notice.description or ''))
    kind = ' '.join((notice.disruption_type or '').split()).casefold()
    access = bool(re.search(r'\b(?:lifts?|escalators?|accessibility|step.free|station access|platform access)\b', title, re.I))
    warning = _positive(
        r'\b(?:lift|escalator|step.free access|accessible access)\b[^.!?;]{0,45}'
        r'\b(?:unavailable|closed|restricted|out of service|not operating)\b|'
        r'\bno (?:step.free|accessible) access\b', details)
    if access or kind in {'accessibility', 'station access', 'access'}:
        return 'access', warning
    for topic, types, pattern in (
        ('cancellation', {'cancellation', 'cancellations'}, r'\b(?:cancelled|cancellations?)\b'),
        ('replacement_buses', {'buses replace trains', 'replacement buses'}, r'\b(?:buses replace trains|replacement buses)\b'),
        ('major_delay', {'major delays'}, r'\bmajor delays?\b'),
        ('service_change', {'service alteration', 'service changes', 'altered timetable'}, r'\b(?:service changes?|altered timetable)\b'),
    ):
        if kind in types or _positive(pattern, title):
            return topic, warning
    # A detailed accessibility restriction still matters when the title is vague.
    return ('access' if warning else 'unspecified'), warning


def notice_impact_hint(notice):
    """Reuse explicit topic/access hints; neither hint establishes journey impact."""
    topic, warning = _impact(notice)
    # Mixed access/service titles must not hide an explicitly typed serious alert.
    kind = ' '.join((notice.disruption_type or '').split()).casefold()
    explicit_service = {'cancellation': 'cancellation', 'cancellations': 'cancellation',
        'buses replace trains': 'replacement_buses', 'replacement buses': 'replacement_buses',
        'major delays': 'major_delay'}
    return explicit_service.get(kind, topic), warning


def _relevance(entry, selected, routes, impact):
    notice = entry.disruption
    route_ids = {route['route_id'] for route in notice.routes or []
                 if type(route.get('route_id')) is int and route['route_id'] >= 0
                 and (route.get('route_type') is None or type(route['route_type']) is int and route['route_type'] == 0)}
    title = ' '.join((notice.title or '').split())
    named_routes = [route for route in routes if re.search(r'(?<!\w)'
        + re.escape(route.route_name.casefold().removesuffix(' line').strip()) + r'(?!\w)', title, re.I)]
    focus = list(dict.fromkeys(route.route_name for route in named_routes))
    requested_named = any(name.casefold().removesuffix(' line').strip()
                          == selected.route_name.casefold().removesuffix(' line').strip() for name in focus)
    other_named = bool(focus) and not requested_named
    if entry.route_scope != 'explicit_route_match':
        return ('contextual' if entry.route_scope == 'other_routes_listed' else 'uncertain',
                'no_explicit_requested_route', focus)
    if other_named:
        if any(route.route_id not in route_ids for route in named_routes):
            return 'uncertain', 'title_route_not_associated', focus
        # This labels another service's focus, not a verified transfer connection.
        return 'connecting_service', 'other_associated_line_named_in_title', focus
    if len(focus) > 1:
        return 'uncertain', 'multiple_lines_named_in_title', focus
    if impact == 'access':
        has_stops = any(type(stop.get('stop_id')) is int or bool(stop.get('stop_name')) for stop in notice.stops or [])
        if has_stops and (requested_named or route_ids == {selected.route_id}):
            return 'station_access', 'station_and_specific_route_evidence', focus
        return 'contextual' if len(route_ids) > 1 else 'uncertain', 'shared_or_unspecified_station_access', focus
    if impact != 'unspecified' and (requested_named or route_ids == {selected.route_id}):
        return 'direct_line', 'service_topic_and_specific_route_evidence', focus
    return 'uncertain', 'association_without_clear_service_focus', focus


def annotate_line_notice(entry: LineDisruptionNotice, selected: TrainRoute,
                         routes: list[TrainRoute]) -> LineDisruptionNotice:
    """Keep originals intact; active means within supplied bounds, not proven impact."""
    temporal = {'before_window': 'upcoming', 'within_window': 'active', 'after_window': 'ended'}.get(
        entry.date_relation, 'timing_unknown')
    impact, access_warning = _impact(entry.disruption)
    category, reason, focus = _relevance(entry, selected, routes, impact)
    if temporal == 'ended':
        priority = 90
    elif entry.status_group == 'other' and entry.disruption.disruption_status:
        priority = 70
    elif category == 'direct_line' and temporal == 'active':
        priority = {'cancellation': 10, 'major_delay': 10, 'replacement_buses': 20}.get(impact, 25)
    elif category == 'direct_line' and temporal == 'upcoming':
        priority = 30
    elif category == 'station_access':
        priority = 40
    elif category == 'connecting_service':
        priority = 50
    elif access_warning:
        priority = 60
    elif category == 'direct_line':
        priority = 65
    else:
        priority = 80
    return entry.model_copy(update=dict(temporal_status=temporal, relevance_category=category,
        relevance_reason=reason, impact_kind=impact, focus_line_names=focus,
        explicit_access_warning=access_warning, presentation_priority=priority))
