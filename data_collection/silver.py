"""Offline analytical views over immutable 22B Parquet; no network entry points."""
import argparse
from datetime import date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from data_collection.historical import read_json, require
from data_collection.schedule_match import identity
from data_collection.schedule_matching import ROOT, referenced

MATCHING = ROOT / "data_collection/local_data/schedule_matching/match_e738fdf422b4599edb06"
OUTPUT = ROOT / "data_collection/local_data/silver"
VIEWS = {
    "trip_observations": "matched_trip_observations",
    "stop_prediction_history": "matched_stop_observations",
    "vehicle_observations": "matched_vehicle_observations",
    "capture_quality": "capture_index",
    "match_instances": "trip_instances",
    "match_candidates": "trip_candidates",
    "stop_match_resolutions": "stop_resolutions",
    "stop_match_candidates": "stop_candidates",
}
T = pa.timestamp("us", tz="UTC")
LOCAL = pa.timestamp("us", tz="Australia/Melbourne")
MEASUREMENT_FIELDS = [
    "vehicle_id", "vehicle_label", "vehicle_timestamp_utc", "trip_id", "route_id",
    "service_date", "start_date", "start_time", "direction_id", "trip_relationship",
    "latitude", "longitude", "bearing", "speed", "odometer", "current_stop_sequence",
    "stop_id", "current_status", "current_status_code", "congestion_level",
    "congestion_level_code", "occupancy_status", "occupancy_status_code", "occupancy_percentage",
]


def measurement_identity(row):
    """Timestamp groups may have multiple payload variants; coordinates alone are insufficient."""
    vehicle, timestamp = row.get("vehicle_id"), row.get("vehicle_timestamp_utc")
    if not vehicle or timestamp is None:
        return None, None
    base = identity(("transport_victoria.vehicle.timestamp.v1", vehicle, timestamp))
    return base, identity((base, [row.get(f) for f in MEASUREMENT_FIELDS]))


def observation_id(dataset, kind, row):
    # The source dataset namespace keeps entity_pk safe across separately decoded windows.
    return identity(("silver.observation.v1", dataset, kind, row["capture_id"],
                     row["entity_pk"], row.get("stop_index")))


def prediction_revisions(rows, event="arrival", interval_seconds=30):
    """Classify observations in ONE resolved service/stop, without bridging reporting gaps.

    First means first in the supplied study/query window. Same-capture duplicates
    are unresolved, not an arbitrary ordering of revisions. All input rows survive.
    """
    require(event in {"arrival", "departure"}, "unknown_prediction_event")
    rows = sorted(rows, key=lambda r: (r["captured_at_utc"], r["observation_id"]))
    identities = {(r.get("service_instance_id"), r.get("stop_occurrence_id")) for r in rows}
    require(not rows or (len(identities) == 1 and all(next(iter(identities)))), "revision_requires_resolved_identity")
    counts = {}
    for row in rows:
        counts[row["capture_id"]] = counts.get(row["capture_id"], 0) + 1
    seen = False
    previous = None
    previous_slot = None
    missing = False
    output = []
    for source in rows:
        row = dict(source)
        value = row.get(event + "_effective_prediction_utc")
        eligible = row.get("eligible_" + event + "_delay", False)
        slot = row.get("slot_utc")
        gap = previous_slot is not None and slot is not None and (slot - previous_slot).total_seconds() > interval_seconds
        delta = None
        if counts[row["capture_id"]] > 1:
            status = "ambiguous_same_capture"
            missing = True
        elif value is None:
            status = "missing_prediction"
            missing = True
        elif not eligible:
            status = "ineligible_prediction"
            missing = True
        elif not seen:
            status = "first_observed_prediction"
            seen = True
            previous = value
            missing = False
        elif gap or missing:
            status = "prediction_reappeared_after_gap"
            previous = value
            missing = False
        else:
            delta = (value - previous).total_seconds()
            status = "repeated_prediction" if delta == 0 else "changed_prediction"
            previous = value
        row.update(revision_status=status, revision_delta_seconds=delta,
                   reporting_gap_before=gap, summary_scope="observed_query_window_not_actual_outcomes")
        output.append(row)
        previous_slot = slot
    return output


def _field(name, dtype, dependencies):
    return name, (dtype, dependencies)


COMMON = dict([
    _field("observation_id", pa.string(), ["capture_id", "entity_pk"]),
    _field("service_instance_id", pa.string(), ["match_id"]),
    _field("capture_local", LOCAL, ["captured_at_utc"]),
    _field("capture_local_date", pa.date32(), ["captured_at_utc"]),
    _field("capture_local_hour", pa.int64(), ["captured_at_utc"]),
    _field("capture_local_weekday", pa.int64(), ["captured_at_utc"]),
    _field("capture_status", pa.string(), ["capture_id"]),
    _field("capture_has_quality_flags", pa.bool_(), ["capture_id"]),
    _field("quality_unmatched_trip", pa.bool_(), ["trip_match_status"]),
    _field("quality_start_time_conflict", pa.bool_(), ["trip_match_status"]),
    _field("quality_version_ambiguity", pa.bool_(), ["match_version_count"]),
    _field("quality_equivalent_schedule", pa.bool_(), ["trip_match_status"]),
    _field("quality_unsupported_relationship", pa.bool_(), ["trip_match_status"]),
    _field("quality_cancelled", pa.bool_(), ["trip_relationship"]),
])
STOP = dict([
    _field("stop_occurrence_id", pa.string(), ["stop_match_id"]),
    _field("trip_update_timestamp_utc", T, ["capture_id", "entity_pk"]),
    _field("quality_skipped", pa.bool_(), ["stop_relationship"]),
])
for _event in ("arrival", "departure"):
    for _name, _time in (("scheduled", "static_scheduled_" + _event + "_utc"),
                         ("prediction", _event + "_effective_prediction_utc")):
        STOP["until_" + _event + "_" + _name + "_seconds"] = (pa.float64(), [_time, "captured_at_utc"])
    STOP[_event + "_scheduled_time_passed_at_capture"] = (pa.bool_(), ["static_scheduled_" + _event + "_utc", "captured_at_utc"])
    STOP["eligible_" + _event + "_delay"] = (pa.bool_(), ["match_can_calculate_delay", "stop_identity_conflict",
        _event + "_fact_conflict", "calculated_" + _event + "_delay_seconds", _event + "_delay_discrepancy"])
VEHICLE = {
    "measurement_id": (pa.string(), MEASUREMENT_FIELDS),
    "measurement_timestamp_group_id": (pa.string(), MEASUREMENT_FIELDS),
    "eligible_vehicle_measurement": (pa.bool_(), ["vehicle_id", "vehicle_timestamp_utc", "latitude", "longitude",
                                                 "stale_measurement", "measurement_age_seconds"]),
}


class SilverDataset:
    """Projection/predicate reads; source fields are passed through unchanged.

    Filters are Arrow expressions on source fields. service_instance_id is translated
    into exact 22B match keys before scanning; right-side lookups are unique and
    preserve source row order/cardinality. read() is intended for bounded exploration;
    batches() supports whole-population summaries without loading millions of rows.
    """
    def __init__(self, directory, *, manifest=None):
        self.directory = Path(directory).resolve()
        self.manifest = manifest or read_json(self.directory / "manifest.json")
        self.matching = referenced(self.manifest["matching_directory"])
        self.matching_manifest = read_json(self.matching / "manifest.json")
        self.source_id = self.matching_manifest["source_dataset_id"]
        self.extreme_seconds = self.matching_manifest["configuration"]["extreme_delta_review_seconds"]
        self.links = pq.read_table(self.directory / "service_links.parquet")
        self.stop_links = pq.read_table(self.directory / "stop_links.parquet")
        require(len(set(self.links["match_id"].to_pylist())) == len(self.links), "duplicate_service_link")
        require(len(set(self.stop_links["stop_match_id"].to_pylist())) == len(self.stop_links), "duplicate_stop_link")
        self.captures = pq.read_table(self.matching / "capture_index.parquet")
        self._parent = None

    @classmethod
    def open(cls, directory, *, verify=True):
        if verify:
            from data_collection.silver_build import verify as verify_silver
            verify_silver(directory)
        return cls(directory)

    @property
    def tables(self):
        return [*VIEWS, "collection_slots", *self.manifest["tables"]]

    def _path(self, view):
        if view in VIEWS:
            return self.matching / (VIEWS[view] + ".parquet")
        if view == "collection_slots":
            return referenced(self.matching_manifest["inputs"]["parquet_manifest"]).parent / "slots.parquet"
        require(view in self.manifest["tables"], "unknown_silver_table")
        return self.directory / self.manifest["tables"][view]["file"]

    def extras(self, view):
        if view not in {"trip_observations", "stop_prediction_history", "vehicle_observations"}:
            return {}
        return {**COMMON, **(STOP if view == "stop_prediction_history" else VEHICLE if view == "vehicle_observations" else {})}

    def schema(self, view):
        original = pq.read_schema(self._path(view))
        return pa.schema([*original, *(pa.field(k, v[0]) for k, v in self.extras(view).items())])

    @staticmethod
    def _lookup(keys, table, key, value):
        return pc.take(table[value], pc.index_in(keys, value_set=table[key]))

    def _enrich(self, view, table, requested):
        import json
        computed = {}
        n = len(table)
        get = lambda key: table[key]
        for name in requested:
            if name in table.column_names:
                continue
            if name == "observation_id":
                fields = ["capture_id", "entity_pk"] + (["stop_index"] if view == "stop_prediction_history" else [])
                computed[name] = pa.array([observation_id(self.source_id, view, r) for r in table.select(fields).to_pylist()])
            elif name == "service_instance_id":
                computed[name] = self._lookup(get("match_id"), self.links, "match_id", name)
            elif name == "stop_occurrence_id":
                computed[name] = self._lookup(get("stop_match_id"), self.stop_links, "stop_match_id", name)
            elif name.startswith("capture_local"):
                local = pc.cast(get("captured_at_utc"), LOCAL)
                computed[name] = {"capture_local": lambda: local,
                    "capture_local_date": lambda: pc.cast(pc.local_timestamp(local), pa.date32()),
                    "capture_local_hour": lambda: pc.hour(local),
                    "capture_local_weekday": lambda: pc.day_of_week(local, week_start=1)}[name]()
            elif name in {"capture_status", "capture_has_quality_flags"}:
                column = "status" if name == "capture_status" else "quality_flags"
                values = self._lookup(get("capture_id"), self.captures, "capture_id", column)
                computed[name] = values if name == "capture_status" else pa.array(
                    [bool(json.loads(v)) if v is not None else None for v in values.to_pylist()], type=pa.bool_())
            elif name == "trip_update_timestamp_utc":
                if self._parent is None:
                    self._parent = pq.read_table(self.matching / "matched_trip_observations.parquet",
                        columns=["capture_id", "entity_pk", "trip_timestamp_utc"])
                    self._parent_keys = pc.binary_join_element_wise(self._parent["capture_id"], pc.cast(self._parent["entity_pk"], pa.string()), ":")
                    require(pc.count_distinct(self._parent_keys).as_py() == len(self._parent), "duplicate_parent_observation")
                keys = pc.binary_join_element_wise(get("capture_id"), pc.cast(get("entity_pk"), pa.string()), ":")
                computed[name] = pc.take(self._parent["trip_timestamp_utc"], pc.index_in(keys, value_set=self._parent_keys))
            elif name.startswith("until_") or name.endswith("_scheduled_time_passed_at_capture"):
                deps = STOP[name][1]
                seconds = pc.divide(pc.cast(pc.subtract(get(deps[0]), get(deps[1])), pa.int64()), 1_000_000.0)
                computed[name] = pc.less_equal(seconds, 0) if name.endswith("_passed_at_capture") else seconds
            elif name in {"eligible_arrival_delay", "eligible_departure_delay"}:
                event = name.split("_")[1]
                value = get("calculated_" + event + "_delay_seconds")
                checks = [get("match_can_calculate_delay"), pc.invert(get("stop_identity_conflict")),
                    pc.invert(get(event + "_fact_conflict")), pc.is_valid(value),
                    pc.less_equal(pc.abs(value), self.extreme_seconds),
                    pc.invert(pc.fill_null(get(event + "_delay_discrepancy"), False))]
                eligible = checks[0]
                for check in checks[1:]: eligible = pc.and_kleene(eligible, check)
                computed[name] = pc.fill_null(eligible, False)
            elif name in {"measurement_id", "measurement_timestamp_group_id"}:
                values = [measurement_identity(r) for r in table.select(MEASUREMENT_FIELDS).to_pylist()]
                computed[name] = pa.array([v[1 if name == "measurement_id" else 0] for v in values], type=pa.string())
            elif name == "eligible_vehicle_measurement":
                checks = [pc.is_valid(get("vehicle_id")), pc.not_equal(get("vehicle_id"), ""),
                    pc.is_valid(get("vehicle_timestamp_utc")), pc.greater_equal(get("latitude"), -90),
                    pc.less_equal(get("latitude"), 90), pc.greater_equal(get("longitude"), -180),
                    pc.less_equal(get("longitude"), 180), pc.equal(get("stale_measurement"), 0),
                    pc.greater_equal(get("measurement_age_seconds"), 0)]
                eligible = checks[0]
                for check in checks[1:]: eligible = pc.and_kleene(eligible, check)
                computed[name] = pc.fill_null(eligible, False)
            elif name == "quality_version_ambiguity":
                computed[name] = pc.greater(get("match_version_count"), 1)
            else:
                expected = {"quality_unmatched_trip": ("trip_match_status", "unmatched_trip"),
                    "quality_start_time_conflict": ("trip_match_status", "start_time_conflict"),
                    "quality_equivalent_schedule": ("trip_match_status", "multiple_equivalent_matches"),
                    "quality_unsupported_relationship": ("trip_match_status", "unsupported_schedule_relationship"),
                    "quality_cancelled": ("trip_relationship", "CANCELED"),
                    "quality_skipped": ("stop_relationship", "SKIPPED")}
                key, value = expected[name]
                computed[name] = pc.equal(get(key), value)
        fields = self.schema(view)
        arrays = [pc.cast(computed[name] if name in computed else table[name], fields.field(name).type) for name in requested]
        return pa.Table.from_arrays(arrays, schema=pa.schema([fields.field(name) for name in requested]))

    def batches(self, view, *, columns=None, filter=None, route_id=None, service_date=None,
                start=None, end=None, service_instance_id=None, stop_occurrence_id=None,
                eligibility=None, batch_size=32768):
        schema = self.schema(view)
        requested = list(columns) if columns is not None else schema.names
        require(len(set(requested)) == len(requested) and all(c in schema.names for c in requested), "unknown_or_duplicate_silver_column")
        require(1 <= batch_size <= 65536, "silver_batch_size")
        conditions = []
        if filter is not None: conditions.append(filter)
        if route_id is not None: conditions.append(ds.field("route_id") == route_id)
        if service_date is not None:
            conditions.append(ds.field("service_date") == (date.fromisoformat(service_date) if isinstance(service_date, str) else service_date))
        for value, op in ((start, "start"), (end, "end")):
            if value is not None:
                require(isinstance(value, datetime) and value.utcoffset() is not None, "aware_query_timestamp_required")
                conditions.append(ds.field("captured_at_utc") >= value if op == "start" else ds.field("captured_at_utc") < value)
        if service_instance_id is not None:
            keys = self.links.filter(pc.equal(self.links["service_instance_id"], service_instance_id))["match_id"]
            conditions.append(ds.field("match_id").isin(keys.combine_chunks()))
        if stop_occurrence_id is not None:
            require(view == "stop_prediction_history", "stop_filter_requires_predictions")
            keys = self.stop_links.filter(pc.equal(self.stop_links["stop_occurrence_id"], stop_occurrence_id))["stop_match_id"]
            conditions.append(ds.field("stop_match_id").isin(keys.combine_chunks()))
        predicate = None
        for condition in conditions: predicate = condition if predicate is None else predicate & condition
        extra = self.extras(view)
        eligible_column = {"arrival_delay": "eligible_arrival_delay", "departure_delay": "eligible_departure_delay",
                           "vehicle_measurement": "eligible_vehicle_measurement"}.get(eligibility)
        require(eligibility is None or eligible_column in extra, "unknown_or_inapplicable_eligibility")
        enrich = list(dict.fromkeys(requested + ([eligible_column] if eligible_column else [])))
        original = pq.read_schema(self._path(view)).names
        dependencies = set()
        for name in enrich:
            dependencies.update(extra[name][1] if name in extra else [name])
        if "observation_id" in enrich and view == "stop_prediction_history": dependencies.add("stop_index")
        # A nonempty projection keeps row counts meaningful for dimension-only queries.
        projection = [c for c in original if c in dependencies]
        dataset = ds.dataset(self._path(view), format="parquet")
        for batch in dataset.scanner(columns=projection, filter=predicate, batch_size=batch_size).to_batches():
            table = self._enrich(view, pa.Table.from_batches([batch]), enrich)
            if eligible_column: table = table.filter(table[eligible_column])
            yield table.select(requested)

    def read(self, view, *, limit=None, **kwargs):
        require(limit is None or type(limit) is int and limit >= 0, "invalid_silver_limit")
        columns = kwargs.get("columns") or self.schema(view).names
        parts = []; n = 0
        if limit != 0:
            for table in self.batches(view, **kwargs):
                if limit is not None: table = table.slice(0, max(0, limit - n))
                parts.append(table); n += len(table)
                if limit is not None and n >= limit: break
        return pa.concat_tables(parts) if parts else pa.Table.from_batches([], schema=pa.schema([self.schema(view).field(c) for c in columns]))

    def revisions(self, service_instance_id, stop_occurrence_id, event="arrival"):
        require(event in {"arrival", "departure"}, "unknown_prediction_event")
        columns = ["observation_id", "capture_id", "entity_pk", "stop_index", "service_instance_id", "stop_occurrence_id",
            "captured_at_utc", "slot_utc", "feed_timestamp_utc", "trip_update_timestamp_utc",
            "static_scheduled_" + event + "_utc", event + "_time_utc", event + "_effective_prediction_utc",
            event + "_prediction_origin", event + "_delay", "calculated_" + event + "_delay_seconds",
            event + "_uncertainty", "eligible_" + event + "_delay", "quality_flags"]
        rows = self.read("stop_prediction_history", columns=columns, service_instance_id=service_instance_id,
                         stop_occurrence_id=stop_occurrence_id).to_pylist()
        return prediction_revisions(rows, event, self.manifest["configuration"]["interval_seconds"])


def main(argv=None):
    from data_collection.silver_build import build, verify, report
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matching", type=Path, default=MATCHING)
    parser.add_argument("--output-root", type=Path, default=OUTPUT)
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("build")
    for name in ("verify", "report", "inspect"):
        p = subs.add_parser(name); p.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    if args.command == "build": result = build(args.matching, args.output_root)
    elif args.command == "verify": result = verify(args.directory)
    elif args.command == "report": result = report(args.directory)
    else:
        data = SilverDataset.open(args.directory)
        result = {"tables": {t: str(data.schema(t)) for t in data.tables}}
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
