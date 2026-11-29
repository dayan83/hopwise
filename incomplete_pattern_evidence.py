"""Observe existing incomplete verdicts; never make destination decisions."""

from models import IncompletePatternEvidence


def describe_incomplete(pattern, boarding_stop_id, destination_stop_id):
    """Called only after the verifier has decided unknown/incomplete_pattern.

    The three phases correspond to its three existing return sites. Flags describe
    missing evidence, not an upstream outage or an assertion about actual stops.
    """
    rows = pattern.departures or []
    flags = set()
    for field, flag in (
        ("stop_id", "missing_departure_stop_id"),
        ("departure_sequence", "missing_departure_sequence"),
        ("run_ref", "missing_departure_run_ref"),
        ("route_id", "missing_departure_route_id"),
    ):
        if any(getattr(row, field) is None for row in rows):
            flags.add(flag)
    missing_fields = bool(flags)
    if any(stop.stop_id is None for row in rows for stop in row.skipped_stops or []):
        flags.add("missing_skipped_stop_id")
    if flags:
        boarding = [row.departure_sequence for row in rows if row.stop_id == boarding_stop_id
                    and row.departure_sequence is not None]
        destination = [row.departure_sequence for row in rows if row.stop_id == destination_stop_id
                       and row.departure_sequence is not None]
        # Observed ordering is NOT a served verdict: structural validation failed.
        positive_pair = len(boarding) == len(destination) == 1 and destination[0] > boarding[0]
        return IncompletePatternEvidence(
            phase="departure_fields" if missing_fields else "skipped_stop_identifiers",
            evidence_context="positive_stop_pair_observed" if positive_pair else "stop_pair_not_established",
            subreasons=sorted(flags))

    ordered = sorted(rows, key=lambda row: row.departure_sequence)
    run = pattern.run
    if run is None:
        flags.add("missing_run_metadata")
    else:
        for field, flag in (("run_ref", "missing_run_ref"), ("route_id", "missing_run_route_id"),
                            ("route_type", "missing_run_route_type"), ("final_stop_id", "missing_final_stop_id")):
            if getattr(run, field) is None:
                flags.add(flag)
        if run.final_stop_id is not None and run.final_stop_id != ordered[-1].stop_id:
            flags.add("final_stop_not_last_departure")
    if ordered[-1].skipped_stops:
        flags.add("trailing_skipped_stops")
    if pattern.stops is None:
        flags.add("missing_stop_expansion")
    else:
        accounted = {row.stop_id for row in rows} | {
            stop.stop_id for row in rows for stop in row.skipped_stops or []}
        if accounted - set(pattern.stops):
            flags.add("expanded_stops_missing_accounted_ids")
        if set(pattern.stops) - accounted:
            flags.add("expanded_stops_include_unaccounted_ids")
        if any(stop.stop_id is None for stop in pattern.stops.values()):
            flags.add("missing_expanded_stop_id")
        if any(stop.route_type is None for stop in pattern.stops.values()):
            flags.add("missing_expanded_stop_route_type")
    return IncompletePatternEvidence(phase="negative_completeness",
        evidence_context="negative_completeness_required", subreasons=sorted(flags))
