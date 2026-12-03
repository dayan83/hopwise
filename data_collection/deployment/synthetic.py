"""One bounded cloud packaging smoke test. No boto3, credentials or HTTP calls."""

from datetime import datetime, timezone
from hashlib import sha256
import gzip

from google.transit import gtfs_realtime_pb2 as gtfs

from data_collection.cloud.bronze import profile


def handler(event, context):
    # No user-controlled URLs, feed bodies, keys, loops or collection enablement.
    if event != {"operation": "synthetic-smoke"}:
        return {"status": "invalid_event", "provider_requests": 0}
    at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    results = []
    for name in ("trip_updates", "vehicle_positions"):
        feed = gtfs.FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.timestamp = int(at.timestamp())
        for index in range(200):
            entity = feed.entity.add(id=f"synthetic-{index}")
            if name == "trip_updates":
                update = entity.trip_update
                update.trip.trip_id = f"synthetic-trip-{index}"
                stop = update.stop_time_update.add(stop_id="synthetic-stop", stop_sequence=0)
                stop.departure.time = int(at.timestamp()) + 300
                stop.departure.delay = 0
            else:
                entity.vehicle.trip.trip_id = f"synthetic-trip-{index}"
                entity.vehicle.timestamp = int(at.timestamp())
        payload = feed.SerializeToString()
        compressed = gzip.compress(payload, mtime=0)
        assert gzip.decompress(compressed) == payload
        result = profile(payload, name, at)
        results.append({"feed": name, "entities": result["quality"]["entity_count"],
                        "sha256": sha256(payload).hexdigest(), "raw_bytes": len(payload),
                        "compressed_bytes": len(compressed)})
    return {"status": "success", "mode": "synthetic-only", "provider_requests": 0, "feeds": results}
