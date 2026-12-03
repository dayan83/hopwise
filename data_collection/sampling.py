"""Compare aligned subsets of existing captures. This module has no HTTP path."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json
from statistics import median


def moment(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def distribution(values):
    return {"count": len(values), "min": min(values) if values else None,
            "median": median(values) if values else None, "max": max(values) if values else None}


def compare_sampling(store, cycles):
    results = {}
    with closing(store.connect()) as connection:
        import sqlite3
        connection.row_factory = sqlite3.Row
        for period in (30, 60, 300):
            chosen = [cycle for cycle in cycles if cycle["scheduled_offset_seconds"] % period == 0]
            rows, metadata = [], []
            for cycle in chosen:
                for capture in cycle["collections"]:
                    metadata.append(capture)
                    table = "trip_observations" if capture["feed_name"] == "trip_updates" else "vehicle_observations"
                    for row in connection.execute(f"SELECT o.*,c.collection_id FROM {table} o JOIN collection_observations c "
                        "ON o.observation_key=c.observation_key AND c.observation_table=? "
                        "WHERE c.collection_id=? AND c.feed_name=? ORDER BY c.observation_index",
                        (table, capture["collection_id"], capture["feed_name"])):
                        rows.append((dict(row), capture))
            feeds = {}
            for feed in ("trip_updates", "vehicle_positions"):
                captures = [item for item in metadata if item["feed_name"] == feed]
                hashes = {item["payload_sha256"]: item["payload_bytes"] for item in captures if item["payload_sha256"]}
                feeds[feed] = {"captures": len(captures), "successful_decodes": sum(item["decode_outcome"] == "success" for item in captures),
                    "freshness_counts": {state: sum(item["freshness"] == state for item in captures)
                                         for state in ("fresh", "stale", "future", "unknown")},
                    "unique_feed_timestamps": len({item["feed_timestamp_utc"] for item in captures if item["feed_timestamp_utc"]}),
                    "unique_payloads": len(hashes),
                    "repeated_payloads": sum(bool(item["payload_sha256"]) for item in captures) - len(hashes),
                    "decompressed_bytes_captured": sum(item["payload_bytes"] for item in captures),
                    "unique_payload_bytes": sum(hashes.values())}
            vehicle_keys, observation_keys, measured_keys = set(), set(), set()
            ages, gps_times, prior, changes, missing_vehicle_times = [], defaultdict(set), {}, 0, 0
            gps_rows, missing_delays, event_rows, missing_trip_times, stale_vehicle_rows = 0, 0, 0, 0, 0
            for row, capture in rows:
                observation_keys.add((row["source_name"], row["observation_key"]))
                measured_keys.add(row["measurement_key"])
                if row["source_name"] == "vehicle_positions":
                    vehicle_keys.add(row["measurement_key"])
                    measured = moment(row["vehicle_observation_time_utc"])
                    missing_vehicle_times += measured is None
                    if measured is not None:
                        age = (moment(capture["captured_at_utc"]) - measured).total_seconds()
                        ages.append(age)
                        stale_vehicle_rows += age > capture["measurement_stale_after_seconds"]
                    if row["latitude"] is not None and row["longitude"] is not None:
                        gps_rows += 1
                        if measured is not None:
                            identity = (row["static_feed_id"], row["vehicle_id"] or row["trip_id"],
                                        row["service_date"], row["trip_start_time"])
                            # Unidentified vehicles must not be joined into one track.
                            if identity[1] is not None:
                                gps_times[identity].add(measured)
                else:
                    missing_trip_times += row["trip_observation_time_utc"] is None
                    if row["observation_type"] not in {"arrival", "departure"}:
                        continue
                    event_rows += 1
                    missing_delays += row["reported_delay_seconds"] is None
                    identity = tuple(row[name] for name in ("static_feed_id", "trip_id", "service_date", "trip_start_time",
                                                           "stop_id", "stop_sequence", "observation_type"))
                    facts = (row["predicted_time_utc"], row["reported_delay_seconds"])
                    if row["trip_id"] is not None:
                        changes += identity in prior and prior[identity] != facts
                        prior[identity] = facts
            intervals = []
            for times in gps_times.values():
                ordered = sorted(times)
                intervals.extend((right - left).total_seconds() for left, right in zip(ordered, ordered[1:]))
            results[str(period)] = {"sampling_seconds": period, "aligned_cycles": len(chosen), "feeds": feeds,
                "observation_links": len(rows), "unique_snapshot_observations": len(observation_keys),
                "repeated_snapshot_observation_links": len(rows) - len(observation_keys),
                "unique_reported_measurements": len(measured_keys), "repeated_measurement_links": len(rows) - len(measured_keys),
                "unique_vehicle_measurements": len(vehicle_keys), "vehicle_rows_with_gps": gps_rows,
                "vehicle_measurement_age_seconds": distribution(ages), "gps_measurement_intervals_seconds": distribution(intervals),
                "missing_vehicle_measurement_timestamps": missing_vehicle_times, "missing_trip_measurement_timestamps_rows": missing_trip_times,
                "stale_vehicle_measurement_rows": stale_vehicle_rows,
                "trip_event_rows": event_rows, "missing_reported_delay_rows": missing_delays, "prediction_changes": changes}
    return {"comparison_schema_version": "1.0", "sampling": results,
            "limitations": ["Aligned observed slots only; no forward fill or extra requests.",
                "Normalized measures cover the pilot; raw payload sizes and feed timestamps cover the full network.",
                "Reported predictions and GPS samples do not establish actual station events or passenger loads."]}
