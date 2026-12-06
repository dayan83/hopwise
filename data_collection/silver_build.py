"""Small Silver dimensions and retrospective summaries, using verified local inputs."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import time
from uuid import uuid4
import zipfile

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from data_collection.deployment.static import file_hash
from data_collection.historical import instant, publish, read_json, require
from data_collection.schedule_match import StaticVersion, consensus, identity, scheduled
from data_collection.schedule_matching import json_bytes, peak_memory, reference, referenced, write_rows
from data_collection.static_schedule import ScheduleIndex, rows
from data_collection.silver import SilverDataset, MEASUREMENT_FIELDS, measurement_identity, T, LOCAL, VIEWS

ALGORITHM = "silver_views_compact_dimensions_v1"
S = pa.string(); I = pa.int64(); B = pa.bool_(); LS = pa.list_(S)
SERVICE_SCHEMA = pa.schema([
    ("service_instance_id", S), ("static_trip_id", S), ("service_date", pa.date32()),
    ("route_id", S), ("route_name", S), ("static_direction_id", I),
    ("scheduled_start_utc", T), ("scheduled_end_utc", T),
    ("scheduled_start_local", LOCAL), ("scheduled_end_local", LOCAL),
    ("origin_stop_id", S), ("destination_stop_id", S), ("scheduled_stop_count", I),
    ("pattern_sha256", S), ("candidate_archives", LS), ("candidate_ids", LS),
    ("matching_outcomes", LS), ("static_attribute_conflicts", LS),
    ("timetable_version_ambiguous", B), ("potential_left_censored", B), ("potential_right_censored", B),
    ("retrospective_static_association", B), ("historical_version_verified", B), ("point_in_time_validated", B),
])
SCHEDULED_STOP_SCHEMA = pa.schema([
    ("stop_occurrence_id", S), ("service_instance_id", S), ("stop_id", S), ("stop_sequence", I),
    ("stop_name", S), ("parent_station", S), ("station_group_id", S), ("station_name", S),
    ("platform_code", S), ("scheduled_arrival_utc", T), ("scheduled_departure_utc", T),
    ("scheduled_arrival_local", LOCAL), ("scheduled_departure_local", LOCAL),
    ("service_date", pa.date32()), ("route_id", S), ("static_direction_id", I),
    ("pickup_type", S), ("drop_off_type", S), ("candidate_archives", LS),
    ("static_attribute_conflicts", LS), ("equivalent_scheduled_facts", B), ("retrospective_static_association", B),
])
SERVICE_LINK_SCHEMA = pa.schema([("match_id", S), ("service_instance_id", S), ("match_status", S), ("association_reason", S)])
STOP_LINK_SCHEMA = pa.schema([("stop_match_id", S), ("match_id", S), ("stop_occurrence_id", S), ("association_reason", S)])
COVERAGE_SCHEMA = pa.schema([
    ("service_instance_id", S), ("route_id", S), ("service_date", pa.date32()),
    ("trip_observations", I), ("trip_captures", I), ("stop_observations", I), ("stop_captures", I),
    ("distinct_reported_scheduled_stops", I), ("vehicle_observations", I), ("vehicle_captures", I),
    ("distinct_vehicle_measurements", I), ("stale_vehicle_observations", I),
    ("arrival_calculated_available", I), ("departure_calculated_available", I),
    ("arrival_eligible", I), ("departure_eligible", I),
    ("first_capture_utc", T), ("last_capture_utc", T), ("trip_reporting_gaps", I),
    ("largest_trip_observation_gap_seconds", I), ("potential_left_censored", B), ("potential_right_censored", B),
    ("retrospective_summary", B),
])


def validate_matching(directory):
    """Verify the existing proof and checksum chain without rerunning decoding or matching."""
    directory = Path(directory).resolve()
    m = read_json(directory / "manifest.json")
    proof = read_json(directory / "verification.json")
    require(proof["integrity"] == "verified" and proof["manifest_sha256"] == file_hash(directory / "manifest.json"), "matching_verification_changed")
    require(m["configuration"]["sample_limit_per_observation_table"] is None, "silver_requires_full_matching_input")
    for item in m["tables"].values():
        p = directory / item["file"]
        require(p.name == item["file"] and p.stat().st_size == item["bytes"] and file_hash(p) == item["sha256"], "matching_input_checksum")
        require(pq.ParquetFile(p).metadata.num_rows == item["rows"], "matching_input_row_count")
    for name, digest in m["inputs"]["files"].items():
        require(file_hash(referenced(name)) == digest, "matching_source_lineage_changed")
    proof_file = m["identity_validation"]
    require(file_hash(directory / proof_file["file"]) == proof_file["sha256"], "matching_identity_proof_changed")
    for name, item in m["reconciliation"].items():
        require(item["input_rows"] == item["output_rows"] == item["unique_identities"] == proof["rows"][name], "matching_identity_reconciliation")
    return m


def static_metadata(m, candidates):
    """Read only the associated patterns; calendar/instance resolution stays in 22B."""
    wanted = {r["static_trip_id"] for r in candidates if r["eligibility"] == "eligible"}
    result = {}
    for version in m["versions"]:
        matches = [referenced(p) for p, h in m["inputs"]["files"].items() if h == version["metro_sha256"] and p.endswith(".zip")]
        require(len(matches) == 1, "unambiguous_static_metadata_required")
        with zipfile.ZipFile(matches[0]) as z:
            zones = {r["agency_timezone"] for r in rows(z, "agency.txt")}
            require(len(zones) == 1, "ambiguous_static_timezone")
            trips = {r["trip_id"]: r for r in rows(z, "trips.txt") if r["trip_id"] in wanted}
            routes = {r["route_id"]: r for r in rows(z, "routes.txt")}
            stops = {r["stop_id"]: r for r in rows(z, "stops.txt")}
            patterns = {}
            for r in rows(z, "stop_times.txt"):
                if r["trip_id"] in wanted:
                    seq = int(r["stop_sequence"])
                    require(seq not in patterns.setdefault(r["trip_id"], {}), "duplicate_static_stop_sequence")
                    patterns[r["trip_id"]][seq] = r
        result[version["archive_sha256"]] = StaticVersion(version["archive_sha256"], version["metro_sha256"],
            ScheduleIndex({}, trips, {}), patterns, routes, stops, zone=next(iter(zones)))
    return result


def dimensions(matching, m):
    candidates = pq.read_table(matching / "trip_candidates.parquet").to_pylist()
    by_match = defaultdict(list)
    for c in candidates: by_match[c["match_id"]].append(c)
    static = static_metadata(m, candidates)
    services = {}; links = []; representatives = {}
    window = m["inputs"]["source_window"]
    start, end = instant(window["start_utc"]), instant(window["grace_utc"])
    for trip in pq.read_table(matching / "trip_instances.parquet").to_pylist():
        good = [c for c in by_match[trip["match_id"]] if c["eligibility"] == "eligible"]
        sid = None
        if trip["status"] in {"unique_eligible_match", "multiple_equivalent_matches"} and good:
            signatures = {c["pattern_sha256"] for c in good}
            dates = {c["service_date"] for c in good}
            require(len(signatures) == len(dates) == 1 and None not in signatures, "resolved_service_has_conflicting_candidates")
            for c in good:
                v = static[c["archive_sha256"]]
                require(v.signature(c["static_trip_id"], c["template_offset_seconds"]) == c["pattern_sha256"], "static_pattern_lineage_changed")
            c = good[0]; v = static[c["archive_sha256"]]
            pattern = v.stop_times[c["static_trip_id"]]
            first, last = pattern[min(pattern)], pattern[max(pattern)]
            at = lambda value: scheduled(c["service_date"], value, v.zone, c["template_offset_seconds"])
            begins = at(first.get("departure_time") or first.get("arrival_time"))
            ends = at(last.get("arrival_time") or last.get("departure_time"))
            sid = identity(("transport_victoria.scheduled_instance.v1", c["static_trip_id"], c["service_date"], c["static_route_id"], begins, c["pattern_sha256"]))
            item = services.setdefault(sid, {"service_instance_id": sid, "static_trip_id": c["static_trip_id"],
                "service_date": c["service_date"], "route_id": c["static_route_id"],
                "static_direction_id": trip["agreed_static_direction_id"], "scheduled_start_utc": begins,
                "scheduled_end_utc": ends, "scheduled_start_local": begins, "scheduled_end_local": ends,
                "origin_stop_id": first["stop_id"], "destination_stop_id": last["stop_id"], "scheduled_stop_count": len(pattern),
                "pattern_sha256": c["pattern_sha256"], "potential_left_censored": begins < start if begins else None,
                "potential_right_censored": ends > end if ends else None, "retrospective_static_association": True,
                "historical_version_verified": False, "point_in_time_validated": False,
                "_archives": set(), "_candidates": set(), "_outcomes": set()})
            item["_archives"].update(c["archive_sha256"] for c in good)
            item["_candidates"].update(c["candidate_id"] for c in good)
            item["_outcomes"].add(trip["status"])
            representatives.setdefault(sid, {})
            for c in good: representatives[sid][c["archive_sha256"]] = c
        links.append({"match_id": trip["match_id"], "service_instance_id": sid, "match_status": trip["status"],
                      "association_reason": "agreed_exact_scheduled_instance" if sid else "unresolved_or_special_instance_retained_in_22b"})
    stops = []; stop_index = {}
    for sid, item in sorted(services.items()):
        choices = list(representatives[sid].values())
        route_names = [static[c["archive_sha256"]].routes[c["static_route_id"]].get("route_short_name") for c in choices]
        item["route_name"], conflict = consensus(route_names)
        item["static_attribute_conflicts"] = ["route_name"] if conflict else []
        item["candidate_archives"] = sorted(item.pop("_archives"))
        item["candidate_ids"] = sorted(item.pop("_candidates"))
        item["matching_outcomes"] = sorted(item.pop("_outcomes"))
        item["timetable_version_ambiguous"] = len(item["candidate_archives"]) > 1
        c = choices[0]; v = static[c["archive_sha256"]]
        for seq, r in sorted(v.stop_times[c["static_trip_id"]].items()):
            oid = identity(("scheduled_stop_occurrence.v1", sid, seq, r["stop_id"]))
            stop_index[(sid, seq, r["stop_id"])] = oid
            details = [static[x["archive_sha256"]].stops.get(r["stop_id"], {}) for x in choices]
            metadata = {}; conflicts = []
            for name in ["stop_name", "parent_station", "platform_code"]:
                metadata[name], conflicting = consensus(d.get(name) or None for d in details)
                if conflicting: conflicts.append(name)
            parent = metadata["parent_station"]
            station_name, conflicting = consensus(static[x["archive_sha256"]].stops.get(parent or r["stop_id"], {}).get("stop_name") for x in choices)
            if conflicting: conflicts.append("station_name")
            arr = scheduled(c["service_date"], r.get("arrival_time"), v.zone, c["template_offset_seconds"])
            dep = scheduled(c["service_date"], r.get("departure_time"), v.zone, c["template_offset_seconds"])
            stops.append({"stop_occurrence_id": oid, "service_instance_id": sid, "stop_id": r["stop_id"], "stop_sequence": seq,
                "stop_name": metadata["stop_name"], "parent_station": parent, "station_group_id": parent or r["stop_id"],
                "station_name": station_name, "platform_code": metadata["platform_code"],
                "scheduled_arrival_utc": arr, "scheduled_departure_utc": dep, "scheduled_arrival_local": arr, "scheduled_departure_local": dep,
                "service_date": c["service_date"], "route_id": c["static_route_id"], "static_direction_id": item["static_direction_id"],
                "pickup_type": r.get("pickup_type"), "drop_off_type": r.get("drop_off_type"),
                "candidate_archives": item["candidate_archives"], "static_attribute_conflicts": conflicts,
                "equivalent_scheduled_facts": True, "retrospective_static_association": True})
    service_by_match = {r["match_id"]: r["service_instance_id"] for r in links}
    stop_links = []
    for stop in pq.read_table(matching / "stop_resolutions.parquet").to_pylist():
        sid = service_by_match[stop["match_id"]]
        oid = stop_index.get((sid, stop["static_stop_sequence"], stop["static_stop_id"])) if not stop["stop_identity_conflict"] else None
        stop_links.append({"stop_match_id": stop["stop_match_id"], "match_id": stop["match_id"], "stop_occurrence_id": oid,
                           "association_reason": "agreed_scheduled_occurrence_not_actual_stop" if oid else "unresolved_occurrence_retained_in_22b"})
    return sorted(services.values(), key=lambda r: r["service_instance_id"]), stops, links, stop_links


def summarize(data, services):
    stats = {r["service_instance_id"]: {"service_instance_id": r["service_instance_id"], "route_id": r["route_id"],
        "service_date": r["service_date"], "potential_left_censored": r["potential_left_censored"],
        "potential_right_censored": r["potential_right_censored"], "retrospective_summary": True,
        "_trip_captures": set(), "_stop_captures": set(), "_vehicle_captures": set(), "_stops": set(),
        "_measurements": set(), "_trip_slots": set()} for r in services}
    totals = {}; measurements = {}; variants = defaultdict(set)
    for kind, view in (("trip", "trip_observations"), ("stop", "stop_prediction_history"), ("vehicle", "vehicle_observations")):
        counts = Counter(observations=0, resolved_service=0, unresolved_service=0)
        columns = ["capture_id", "captured_at_utc", "slot_utc", "service_instance_id"]
        if kind == "stop":
            columns += ["stop_occurrence_id", "calculated_arrival_delay_seconds", "calculated_departure_delay_seconds",
                "eligible_arrival_delay", "eligible_departure_delay", "arrival_delay_discrepancy", "departure_delay_discrepancy"]
        if kind == "vehicle":
            columns += list(dict.fromkeys([*MEASUREMENT_FIELDS, "match_id", "measurement_age_seconds", "stale_measurement", "eligible_vehicle_measurement"]))
        for table in data.batches(view, columns=columns):
            counts["observations"] += len(table)
            for r in table.to_pylist():
                sid = r["service_instance_id"]
                counts["resolved_service" if sid else "unresolved_service"] += 1
                if kind == "stop":
                    for event in ("arrival", "departure"):
                        value = r["calculated_" + event + "_delay_seconds"]
                        counts[event + "_calculated_available"] += value is not None
                        counts[event + "_eligible"] += bool(r["eligible_" + event + "_delay"])
                        counts[event + "_extreme"] += value is not None and abs(value) > data.extreme_seconds
                        counts[event + "_discrepancy"] += r[event + "_delay_discrepancy"] is True
                mid = None
                if kind == "vehicle":
                    counts["vehicle_eligible"] += bool(r["eligible_vehicle_measurement"])
                    counts["stale_observations"] += r["stale_measurement"] == 1
                    base, mid = measurement_identity(r)
                    counts["measurement_identifiable" if mid else "measurement_unidentifiable"] += 1
                    if mid:
                        variants[base].add(mid)
                        measure = measurements.setdefault(mid, {**{f: r[f] for f in MEASUREMENT_FIELDS},
                            "measurement_id": mid, "measurement_timestamp_group_id": base, "first_capture_utc": r["captured_at_utc"],
                            "last_capture_utc": r["captured_at_utc"], "first_capture_id": r["capture_id"], "last_capture_id": r["capture_id"],
                            "observation_count": 0, "stale_observations": 0, "min_measurement_age_seconds": None,
                            "max_measurement_age_seconds": None, "_services": set(), "_match_ids": set()})
                        measure["observation_count"] += 1; measure["stale_observations"] += r["stale_measurement"] == 1
                        measure["_services"].add(sid); measure["_match_ids"].add(r["match_id"])
                        at = r["captured_at_utc"]
                        if at < measure["first_capture_utc"]: measure.update(first_capture_utc=at, first_capture_id=r["capture_id"])
                        if at > measure["last_capture_utc"]: measure.update(last_capture_utc=at, last_capture_id=r["capture_id"])
                        age = r["measurement_age_seconds"]
                        if age is not None:
                            for key, fn in (("min_measurement_age_seconds", min), ("max_measurement_age_seconds", max)):
                                measure[key] = age if measure[key] is None else fn(age, measure[key])
                if sid is None: continue
                item = stats[sid]
                item[kind + "_observations"] = item.get(kind + "_observations", 0) + 1
                item["_" + kind + "_captures"].add(r["capture_id"])
                at = r["captured_at_utc"]
                item["first_capture_utc"] = min(item.get("first_capture_utc", at), at)
                item["last_capture_utc"] = max(item.get("last_capture_utc", at), at)
                if kind == "trip": item["_trip_slots"].add(r["slot_utc"])
                if kind == "stop":
                    if r["stop_occurrence_id"]: item["_stops"].add(r["stop_occurrence_id"])
                    for event in ("arrival", "departure"):
                        for suffix, value in (("calculated_available", r["calculated_" + event + "_delay_seconds"] is not None),
                                              ("eligible", bool(r["eligible_" + event + "_delay"]))):
                            key = event + "_" + suffix; item[key] = item.get(key, 0) + value
                if kind == "vehicle":
                    if mid: item["_measurements"].add(mid)
                    item["stale_vehicle_observations"] = item.get("stale_vehicle_observations", 0) + (r["stale_measurement"] == 1)
        totals[view] = dict(counts)
    coverage = []
    for item in stats.values():
        for kind in ("trip", "stop", "vehicle"): item[kind + "_captures"] = len(item.pop("_" + kind + "_captures"))
        item["distinct_reported_scheduled_stops"] = len(item.pop("_stops"))
        item["distinct_vehicle_measurements"] = len(item.pop("_measurements"))
        slots = sorted(s for s in item.pop("_trip_slots") if s is not None)
        gaps = [(b - a).total_seconds() for a, b in zip(slots, slots[1:])]
        item["trip_reporting_gaps"] = sum(g > 30 for g in gaps)
        item["largest_trip_observation_gap_seconds"] = int(max(gaps, default=0))
        for field in COVERAGE_SCHEMA:
            if pa.types.is_integer(field.type): item.setdefault(field.name, 0)
        coverage.append(item)
    for row in measurements.values():
        linked = row.pop("_services")
        row["service_instance_id"] = next(iter(linked)) if len(linked) == 1 and None not in linked else None
        row["source_match_ids"] = sorted(row.pop("_match_ids"))
        row["payload_variants_at_timestamp"] = len(variants[row["measurement_timestamp_group_id"]])
        row["conflicting_payloads"] = row["payload_variants_at_timestamp"] > 1
        row["retrospective_summary"] = True
    totals["vehicle_observations"].update(distinct_measurements=len(measurements),
        repeated_measurement_observations=totals["vehicle_observations"].get("measurement_identifiable", 0) - len(measurements),
        conflicting_timestamp_groups=sum(len(ids) > 1 for ids in variants.values()))
    return sorted(coverage, key=lambda r: r["service_instance_id"]), sorted(measurements.values(), key=lambda r: r["measurement_id"]), totals


def build(matching, root):
    matching = Path(matching).resolve(); root = Path(root).resolve()
    started = time.monotonic(); m = validate_matching(matching)
    code = {reference(Path(__file__)): file_hash(__file__), reference(Path(__file__).with_name("silver.py")): file_hash(Path(__file__).with_name("silver.py"))}
    config = {"algorithm": ALGORITHM, "schema_version": "1.0", "interval_seconds": 30,
              "extreme_seconds": m["configuration"]["extreme_delta_review_seconds"], "timezone": "Australia/Melbourne",
              "summary_scope": "retrospective_study_window", "new_freshness_threshold": False}
    digest = file_hash(matching / "manifest.json")
    dataset_id = "silver_" + identity((digest, code, config))[:20]
    output = root / dataset_id
    if output.exists(): return {"directory": str(output), "reused": True, **verify(output)}
    root.mkdir(parents=True, exist_ok=True)
    partial = root / ("partial_" + dataset_id + "_" + uuid4().hex); partial.mkdir()
    services, stops, links, stop_links = dimensions(matching, m)
    tables = {}
    def save(name, records, schema):
        p = partial / (name + ".parquet"); write_rows(p, records, schema)
        # Parquet canonicalizes list child names (item -> element); record its persisted schema.
        tables[name] = {"file": p.name, "rows": len(records), "bytes": p.stat().st_size, "sha256": file_hash(p), "schema": str(pq.read_schema(p))}
    save("scheduled_services", services, SERVICE_SCHEMA)
    save("scheduled_stops", stops, SCHEDULED_STOP_SCHEMA)
    save("service_links", links, SERVICE_LINK_SCHEMA)
    save("stop_links", stop_links, STOP_LINK_SCHEMA)
    metadata = {"schema_version": "1.0", "dataset_id": dataset_id, "source_dataset_id": m["source_dataset_id"],
        "matching_directory": reference(matching), "matching_manifest_sha256": digest,
        "source_window": m["inputs"]["source_window"], "configuration": config, "algorithm_files": code, "tables": tables}
    data = SilverDataset(partial, manifest=metadata)
    coverage, measurements, totals = summarize(data, services)
    save("service_coverage", coverage, COVERAGE_SCHEMA)
    vehicle_schema = pq.read_schema(matching / "matched_vehicle_observations.parquet")
    measure_schema = pa.schema([*(vehicle_schema.field(f) for f in MEASUREMENT_FIELDS),
        ("measurement_id", S), ("measurement_timestamp_group_id", S), ("service_instance_id", S),
        ("source_match_ids", LS), ("first_capture_utc", T), ("last_capture_utc", T),
        ("first_capture_id", S), ("last_capture_id", S), ("observation_count", I), ("stale_observations", I),
        ("min_measurement_age_seconds", pa.float64()), ("max_measurement_age_seconds", pa.float64()),
        ("payload_variants_at_timestamp", I), ("conflicting_payloads", B), ("retrospective_summary", B)])
    save("vehicle_measurements", measurements, measure_schema)
    names = {"trip_observations": "trip_observations", "stop_prediction_history": "stop_observations", "vehicle_observations": "vehicle_observations"}
    for view, original in names.items():
        require(totals[view]["observations"] == m["reconciliation"][original]["output_rows"], "silver_observation_reconciliation")
    for event in ("arrival", "departure"):
        require(totals["stop_prediction_history"].get(event + "_calculated_available", 0) == m["summary"]["facts_and_delays"].get(event + "_calculated_available", 0), "silver_delay_reconciliation")
    metadata.update(reconciliation=totals, collection_integrity=m["inputs"]["source_integrity"],
        logical_views={**VIEWS, "collection_slots": "original 22A slots.parquet", "prediction_revisions": "on-demand ordered stop prediction view"},
        completed_utc=datetime.now(timezone.utc).isoformat(), elapsed_seconds=round(time.monotonic()-started, 3),
        peak_process_memory=peak_memory(), total_materialized_bytes=sum(t["bytes"] for t in tables.values()),
        historical_version_verified=False, point_in_time_validated=False)
    publish(partial / "manifest.json", json_bytes(metadata))
    verified = verify(partial, check_source=False)
    require(not output.exists(), "concurrent_silver_publication"); partial.rename(output)
    return {"directory": str(output), "reused": False, **verified}


def verify(directory, *, check_source=True):
    directory = Path(directory); m = read_json(directory / "manifest.json")
    for name, digest in m["algorithm_files"].items():
        require(file_hash(referenced(name)) == digest, "silver_implementation_changed_rebuild_versioned_output")
    matching = referenced(m["matching_directory"])
    require(file_hash(matching / "manifest.json") == m["matching_manifest_sha256"], "silver_matching_lineage_changed")
    if check_source: validate_matching(matching)
    for item in m["tables"].values():
        p = directory / item["file"]
        require(p.name == item["file"] and file_hash(p) == item["sha256"] and p.stat().st_size == item["bytes"], "silver_output_checksum")
        require(pq.ParquetFile(p).metadata.num_rows == item["rows"] and str(pq.read_schema(p)) == item["schema"], "silver_output_schema_count")
    data = SilverDataset(directory)
    services = data.read("scheduled_services"); stops = data.read("scheduled_stops")
    for table, key in ((services, "service_instance_id"), (stops, "stop_occurrence_id"),
                       (data.links, "match_id"), (data.stop_links, "stop_match_id"),
                       (data.read("vehicle_measurements"), "measurement_id")):
        require(pc.count_distinct(table[key]).as_py() == len(table), "silver_duplicate_identifier")
    for values in (data.links["service_instance_id"], stops["service_instance_id"], data.read("service_coverage")["service_instance_id"]):
        require(pc.all(pc.is_in(pc.drop_null(values), value_set=services["service_instance_id"])).as_py() is not False, "silver_service_reference")
    linked = pc.drop_null(data.stop_links["stop_occurrence_id"])
    require(pc.all(pc.is_in(linked, value_set=stops["stop_occurrence_id"])).as_py() is not False, "silver_stop_reference")
    measures = data.read("vehicle_measurements")
    require((pc.sum(measures["observation_count"]).as_py() or 0) == m["reconciliation"]["vehicle_observations"].get("measurement_identifiable", 0), "silver_measurement_reconciliation")
    for counts in m["reconciliation"].values():
        require(counts["resolved_service"] + counts.get("unresolved_service", 0) == counts["observations"], "silver_link_count_reconciliation")
    return {"dataset_id": m["dataset_id"], "integrity": "verified", "rows": {k: v["observations"] for k, v in m["reconciliation"].items()},
            "materialized_bytes": m["total_materialized_bytes"]}


def report(directory):
    directory = Path(directory); checked = verify(directory); m = read_json(directory / "manifest.json")
    out = directory / "reports" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"); out.mkdir(parents=True)
    counts = m["reconciliation"]; stop = counts["stop_prediction_history"]; vehicle = counts["vehicle_observations"]
    table_rows = "\n".join(f"| {k} | {v['rows']:,} | {v['bytes']:,} |" for k, v in m["tables"].items())
    observation_rows = "\n".join(f"| {k} | {v['observations']:,} | {v['resolved_service']:,} | {v.get('unresolved_service',0):,} |" for k,v in counts.items())
    text = f"""# Increment 22C — Silver analytical dataset

Dataset `{m['dataset_id']}`; source `{m['source_dataset_id']}`. Matching manifest SHA256
`{m['matching_manifest_sha256']}`. Full source lineage is inherited from that immutable
22B manifest. No retrieval, decoding or schedule matching was repeated.

## Logical observation views

| View | Source/output observations | Resolved service link | Unresolved/special retained |
| --- | ---: | ---: | ---: |
{observation_rows}

These views read original matched Parquet with projection and predicate pushdown.
Original columns/timestamps/nulls are unchanged. Unique mapping lookups append nullable
analytical identifiers; candidate cross-products never join into observations.
Unresolved rows remain accessible without an eligibility filter.

## Compact materialized tables

| Table | Rows | Bytes |
| --- | ---: | ---: |
{table_rows}

Total new Parquet: {m['total_materialized_bytes']:,} bytes. Processing before final verification:
{m['elapsed_seconds']} seconds. Peak process memory: {m['peak_process_memory']}.
Services are schedule associations with observations, not all scheduled or operated trains.
Stop dimensions include the full associated pattern; represented stop counts are separate.
Parent grouping uses only explicit static parent_station, preserving platform stop ID/sequence.

## Eligibility and exclusions

All {stop['observations']:,} stop observations survive. Raw calculated arrival availability:
{stop.get('arrival_calculated_available',0):,}; departure: {stop.get('departure_calculated_available',0):,}, reconciled with 22B.
Arrival-delay eligibility includes {stop.get('arrival_eligible',0):,} and excludes
{stop['observations']-stop.get('arrival_eligible',0):,}. Departure-delay eligibility includes
{stop.get('departure_eligible',0):,} and excludes {stop['observations']-stop.get('departure_eligible',0):,}.
Require a defensible calculation, no stop/event conflict, no explicit delay discrepancy,
and absolute delay <= the existing {m['configuration']['extreme_seconds']}-second review threshold.
Extreme arrival/departure counts: {stop.get('arrival_extreme',0):,}/{stop.get('departure_extreme',0):,};
discrepancy counts: {stop.get('arrival_discrepancy',0):,}/{stop.get('departure_discrepancy',0):,}.
Reason counts can overlap; excluded observations remain in the unfiltered view.

Vehicle-measurement eligibility: {vehicle.get('vehicle_eligible',0):,}/{vehicle['observations']:,}.
Require vehicle ID, measurement timestamp, valid coordinates, nonnegative age and the existing
source stale flag to be false. No new freshness threshold; the source uses >90 seconds.
Trip association is separately nullable and is not required for vehicle-only investigation.

## Measurements, revisions, coverage and limitations

Identifiable vehicle observations: {vehicle.get('measurement_identifiable',0):,}; distinct
payload measurements: {vehicle.get('distinct_measurements',0):,}; repeated references:
{vehicle.get('repeated_measurement_observations',0):,}; conflicting timestamp groups:
{vehicle.get('conflicting_timestamp_groups',0):,}. Same coordinates alone never identify a measurement;
same vehicle/timestamp with different payloads produces retained variants. Capture-level ages,
statuses and quality flags remain in the logical history. First/last/counts are retrospective.

Prediction revisions are on-demand within resolved service/stop identities. First/repeated/changed,
missing, ineligible and reappearing-after-gap reports remain distinct. No delta bridges an
unobserved slot, missing prediction or conflicting same-capture report. First means first in
this study/query window, not first ever. No prediction is an actual event or final outcome.

Collection completeness is inherited separately: `{m['collection_integrity']}`.
Service reporting gaps are differences between observed service slots, not inferred cancellations.
Window censoring compares scheduled endpoints with the approved start and in-flight grace end.
An uncensored schedule does not establish complete observation or operation.

Both archive candidates can be equivalent while operational version identity remains unknown.
All static associations and whole-window summaries are retrospective. No point-in-time ML
eligibility, actual arrival labels, GPS reconstruction, model training or crowding inference.
No AWS/live requests or passenger changes. Data and operational reports remain local/ignored.
See `docs/silver_analytical.md` and `notebooks/01_silver_data_walkthrough.ipynb` for usage.
"""
    publish(out / "REPORT.md", text.encode())
    publish(out / "summary.json", json_bytes({"verified": checked, "manifest": m}))
    publish(out / "SHAREABLE_SUMMARY.md", (f"22C completed offline: {sum(x['observations'] for x in counts.values()):,} observations remain logical views over 22B. "
        f"Materialized compact services/stops/links/measurements/coverage occupy {m['total_materialized_bytes']:,} bytes. "
        f"Predicted-delay eligibility: arrival {stop.get('arrival_eligible',0):,}; departure {stop.get('departure_eligible',0):,}. "
        "Static associations and window summaries remain retrospective, actual outcomes unknown. No live/AWS calls.\n").encode())
    publish(out / "CHECKSUMS.json", json_bytes({p.name: file_hash(p) for p in out.iterdir() if p.is_file()}))
    return {"report": str(out / "REPORT.md"), "summary": str(out / "SHAREABLE_SUMMARY.md")}
