"""Conservative notice selection for answers, without changing API associations."""

from departure_service import assess_disruption_relevance
from line_disruption_relevance import notice_impact_hint


_SERIOUS = {"cancellation", "replacement_buses", "major_delay"}
_ORDER = {"journey_relevant": 0, "serious_uncertain": 1, "general_notice": 2, "contextual": 3}


def _assessment(notice, departure, origin, destination, associated):
    evidence = assess_disruption_relevance(notice, origin, departure)
    topic, access_warning = notice_impact_hint(notice)
    stops = set(evidence["affected_stop_ids"])
    endpoints = {origin} | ({destination} if destination is not None else set())
    endpoint_match = bool(stops & endpoints)
    routes = {row["route_id"] for row in notice.routes or []
              if type(row.get("route_id")) is int and row["route_id"] >= 0
              and (row.get("route_type") is None or type(row["route_type"]) is int and row["route_type"] == 0)}
    route_id = departure.route_id if departure is not None else None
    route_match = route_id is not None and route_id in routes
    route_conflict = bool(routes) and route_id is not None and not route_match
    related = associated or endpoint_match or route_match
    temporal = evidence["temporal_status"]

    if temporal in {"before_window", "after_window"}:
        category, reason = "general_notice", "outside_departure_date_window"
    elif endpoint_match and temporal == "within_window" and not route_conflict and (
            topic in _SERIOUS | {"service_change"} or access_warning or associated and topic == "unspecified"):
        category, reason = "journey_relevant", "endpoint_and_date_evidence"
    elif related and (topic in _SERIOUS or access_warning and (endpoint_match or not stops)
                      or topic == "service_change" and associated and (endpoint_match or not stops)):
        # Direct IDs can be important even with incomplete/conflicting scope.
        # Mere title wording without stop/route/association evidence is insufficient.
        category = "serious_uncertain"
        reason = ("conflicting_route_evidence" if route_conflict else
                  "associated_alert_impact_uncertain" if associated else "route_or_stop_alert_impact_uncertain")
    elif topic == "access" or associated or endpoint_match:
        category, reason = "general_notice", "access_or_association_without_journey_impact_evidence"
    else:
        category, reason = "contextual", "broad_or_unestablished_journey_scope"
    return {"category": category, "reason": reason, "temporal_status": temporal,
            "impact_kind": topic, "run_ref": departure.run_ref if departure is not None else None}


def select_departure_notices(board, *, destination_stop_id=None):
    """Choose main-answer notices; retain all original records for detail requests.

    Date overlap and endpoint IDs support relevance, never a particular train's
    delay/cancellation. Other listed stops do not prove that a linked service is
    unaffected. Missing evidence stays unknown. No free-text hours are inferred.
    """
    records = {}

    def add(notice, ref, source, departures, associated=False):
        # Upstream canonical notices share IDs. Without an ID, retain separate
        # records rather than merging potentially unrelated incomplete notices.
        key = ("id", notice.disruption_id) if notice.disruption_id is not None else ("source", ref)
        if key not in records:
            records[key] = {"notice_ref": ref, "disruption_id": notice.disruption_id,
                            "sources": [], "associated_run_refs": [], "assessments": []}
        record = records[key]
        if source not in record["sources"]:
            record["sources"].append(source)
        for index, departure in departures:
            if associated and departure is not None and departure.run_ref is not None and departure.run_ref not in record["associated_run_refs"]:
                record["associated_run_refs"].append(departure.run_ref)
            assessment = _assessment(notice, departure, board.stop_id, destination_stop_id, associated)
            assessment["departure_index"] = index
            if assessment not in record["assessments"]:
                record["assessments"].append(assessment)

    for index, entry in enumerate(board.departures):
        for number, notice in enumerate(entry.associated_disruptions):
            add(notice, f"departures[{index}].associated_disruptions[{number}]", "associated",
                [(index, entry.departure)], associated=True)
    departures = list(enumerate(entry.departure for entry in board.departures)) or [(None, None)]
    for index, notice in enumerate(board.contextual_notices):
        add(notice, f"contextual_notices[{index}]", "contextual", departures)
    for route_id, notices in board.route_notices.items():
        for index, notice in enumerate(notices):
            add(notice, f"route_notices[{route_id}][{index}]", "route", departures)

    main, on_request = [], []
    for record in records.values():
        best = min(record["assessments"], key=lambda item: _ORDER[item["category"]], default=None)
        record.update(category=best["category"] if best else "contextual",
                      reason=best["reason"] if best else "no_returned_departure_reference",
                      impact_confirmed=False)
        (main if record["category"] in {"journey_relevant", "serious_uncertain"} else on_request).append(record)
    main.sort(key=lambda item: _ORDER[item["category"]])
    return {"main": main, "on_request": on_request, "all_clear_supported": False}
