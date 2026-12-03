"""Immutable S3 objects; an independently committed manifest per feed attempt.

AWS clients are injected. No boto3 import, credentials lookup, SQLite or local
filesystem is involved. Prepared receipts belong in durable coordination state
before upload, so storage-only recovery never re-fetches historical feeds.
"""

from datetime import datetime, timezone
import base64
import gzip
from hashlib import sha256
import io
import json
import re

from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2 as gtfs

from data_collection.cloud import CLOUD_VERSION
from data_collection.config import CollectionError


FEEDS = ("trip_updates", "vehicle_positions")
ATTRIBUTION = "Victoria Department of Transport and Planning; GTFS Realtime; CC BY 4.0"


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise CollectionError("configuration")
    return value.astimezone(timezone.utc)


def iso(value):
    return utc(value).isoformat().replace("+00:00", "Z")


def digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise CollectionError("configuration")
    return value


def aws_code(error):
    """Only used for control flow; neither errors nor response objects are logged."""
    try:
        return error.response["Error"]["Code"]
    except (AttributeError, KeyError, TypeError):
        return None


def profile(payload, feed, at):
    """Small full-network envelope profile, not normalization or outcome labels.

    Count protobuf field presence (including explicit zero); retain original
    bytes even when schema/incrementality are unsuitable for later analytics.
    """
    message = gtfs.FeedMessage()
    try:
        message.ParseFromString(payload)
        if not message.IsInitialized() or len(message.entity) > 50000:
            raise ValueError
    except (DecodeError, ValueError):
        raise CollectionError("malformed_protobuf") from None
    header = message.header
    try:
        source_time = datetime.fromtimestamp(header.timestamp, timezone.utc) if header.HasField("timestamp") else None
    except (ValueError, OverflowError, OSError):
        source_time = None
    age = (utc(at) - source_time).total_seconds() if source_time is not None else None
    quality = {"entity_count": len(message.entity), "expected_entities": 0,
               "vehicle_timestamps_present": 0, "vehicle_timestamps_invalid": 0,
               "vehicle_timestamps_stale": 0, "vehicle_timestamps_future": 0,
               "vehicle_age_min_seconds": None, "vehicle_age_max_seconds": None,
               "occupancy_status_present": 0, "occupancy_percentage_present": 0,
               "arrival_time_present": 0, "departure_time_present": 0,
               "reported_delay_present": 0, "explicit_cancelled_trips": 0,
               "skipped_stops": 0, "skipped_timing_messages": 0}
    expected = "trip_update" if feed == "trip_updates" else "vehicle"
    for entity in message.entity:
        if not entity.HasField(expected):
            continue
        quality["expected_entities"] += 1
        value = getattr(entity, expected)
        if feed == "vehicle_positions":
            for field in ("occupancy_status", "occupancy_percentage"):
                quality[field + "_present"] += int(value.HasField(field))
            if value.HasField("timestamp"):
                quality["vehicle_timestamps_present"] += 1
                try:
                    measurement_age = (utc(at) - datetime.fromtimestamp(value.timestamp, timezone.utc)).total_seconds()
                    quality["vehicle_timestamps_stale"] += int(measurement_age > 90)
                    quality["vehicle_timestamps_future"] += int(measurement_age < -60)
                    for name, operation in (("vehicle_age_min_seconds", min), ("vehicle_age_max_seconds", max)):
                        previous = quality[name]
                        quality[name] = measurement_age if previous is None else operation(previous, measurement_age)
                except (ValueError, OverflowError, OSError):
                    quality["vehicle_timestamps_invalid"] += 1
        else:
            quality["explicit_cancelled_trips"] += int(value.trip.schedule_relationship == gtfs.TripDescriptor.CANCELED)
            for stop in value.stop_time_update:
                skipped = stop.schedule_relationship == gtfs.TripUpdate.StopTimeUpdate.SKIPPED
                quality["skipped_stops"] += int(skipped)
                for name in ("arrival", "departure"):
                    if stop.HasField(name):
                        event = getattr(stop, name)
                        quality[name + "_time_present"] += int(event.HasField("time"))
                        quality["reported_delay_present"] += int(event.HasField("delay"))
                        quality["skipped_timing_messages"] += int(skipped)
    flags = []
    if header.gtfs_realtime_version not in {"1.0", "2.0"}:
        flags.append("unsupported_schema")
    if header.incrementality != gtfs.FeedHeader.FULL_DATASET:
        flags.append("unsupported_incrementality")
    freshness = "unknown" if age is None else "future" if age < -60 else "stale" if age > 300 else "fresh"
    if freshness != "fresh":
        flags.append("feed_" + freshness)
    if quality["skipped_timing_messages"]:
        flags.append("skipped_timing_present")
    return {"source_schema_version": header.gtfs_realtime_version[:16],
            "feed_timestamp_utc": iso(source_time) if source_time else None,
            "feed_age_seconds": age, "freshness": freshness, "quality": quality, "quality_flags": flags}


class S3BronzeStore:
    def __init__(self, client, bucket, *, max_bytes=8 * 1024 * 1024):
        if not isinstance(bucket, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise CollectionError("configuration")
        self.client, self.bucket, self.max_bytes = client, bucket, max_bytes

    def get(self, key, *, limit=None):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            stream = response["Body"]
            try:
                body = stream.read((limit or self.max_bytes + 65536) + 1)
            finally:
                stream.close()
            if len(body) > (limit or self.max_bytes + 65536):
                raise CollectionError("storage")
            return body
        except Exception:
            raise CollectionError("storage") from None

    def put(self, key, body, content_type):
        """No HEAD before PUT. A collision is accepted only after byte comparison.

        HTTP 409/unknown write outcomes are left for reconciliation, not retried
        blindly. ChecksumSHA256 checks transmitted compressed bytes as well.
        """
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=body,
                IfNoneMatch="*", ServerSideEncryption="AES256", ContentType=content_type,
                ChecksumSHA256=base64.b64encode(sha256(body).digest()).decode())
            return True
        except Exception as error:
            if aws_code(error) == "PreconditionFailed" and self.get(key, limit=len(body)) == body:
                return False
            raise CollectionError("storage") from None

    def prepare(self, *, slot, feed, started, captured, static_reference, payload=None,
                error=None, attempts=0, http_status=None):
        if (type(slot) is not int or slot % 30 or feed not in FEEDS or attempts not in {0, 1}
                or (error is not None and error not in {"authentication", "rate_limited", "provider_error",
                    "http_error", "timeout", "connection", "content_type", "payload_too_large",
                    "unsafe_payload", "unexpected", "deadline", "stopped", "configuration"})):
            raise CollectionError("configuration")
        partition = datetime.fromtimestamp(slot, timezone.utc).strftime("year=%Y/month=%m/day=%d/hour=%H")
        capture_id = sha256(f"{slot}:{feed}".encode()).hexdigest()
        key = f"bronze/captures/{partition}/{capture_id}.json"
        manifest = {"manifest_schema_version": "2.0", "collector_version": CLOUD_VERSION,
            "capture_id": capture_id, "slot_utc": iso(datetime.fromtimestamp(slot, timezone.utc)),
            "feed_name": feed, "started_at_utc": iso(started),
            "captured_at_utc": iso(captured) if captured is not None else None,
            "static_reference": static_reference, "source_attribution": ATTRIBUTION,
            "http_attempts": attempts, "http_status": http_status,
            "fetch_outcome": "failed" if error else "success", "error_category": error,
            "status": "failed" if error else "success", "raw_key": None,
            "payload_sha256": None, "payload_bytes": None, "compressed_bytes": None,
            "decode_outcome": "not_attempted", "quality": None, "quality_flags": [],
            "manifest_key": key}
        body = None
        if payload is not None:
            if len(payload) > self.max_bytes or error is not None:
                raise CollectionError("storage")
            checksum = sha256(payload).hexdigest()
            # Global content addressing deduplicates across UTC partitions.
            raw_key = f"bronze/raw/{feed}/sha256={checksum[:2]}/{checksum}.pb.gz"
            body = gzip.compress(payload, compresslevel=6, mtime=0)
            manifest.update(raw_key=raw_key, payload_sha256=checksum, payload_bytes=len(payload),
                            compressed_bytes=len(body), compression="gzip")
            try:
                manifest.update(profile(payload, feed, captured))
                manifest["decode_outcome"] = "success"
                if manifest["quality_flags"]:
                    manifest["status"] = "partial"
            except CollectionError as problem:
                # A bounded protobuf response is evidence even if decoding fails.
                manifest.update(status="partial", decode_outcome="failed", error_category=problem.category,
                                quality_flags=[problem.category])
        if len(encoded(manifest)) > 12000:
            raise CollectionError("storage")
        return manifest, body

    def commit(self, manifest, compressed=None):
        self.validate_receipt(manifest)
        if manifest["raw_key"] is not None:
            if compressed is None:
                compressed = self.get(manifest["raw_key"])
            self.verify(manifest, compressed)
            if compressed is not None:
                self.put(manifest["raw_key"], compressed, "application/gzip")
        self.put(manifest["manifest_key"], encoded(manifest), "application/json")

    def verify(self, manifest, compressed):
        try:
            if len(compressed) != manifest["compressed_bytes"]:
                raise ValueError
            with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
                payload = stream.read(self.max_bytes + 1)
            if (len(payload) > self.max_bytes or len(payload) != manifest["payload_bytes"]
                    or sha256(payload).hexdigest() != manifest["payload_sha256"]):
                raise ValueError
        except Exception:
            raise CollectionError("storage") from None

    def validate_receipt(self, manifest):
        try:
            capture = digest(manifest["capture_id"])
            if not re.fullmatch(r"bronze/captures/year=\d{4}/month=\d{2}/day=\d{2}/hour=\d{2}/" + capture + r"\.json", manifest["manifest_key"]):
                raise ValueError
            if manifest["raw_key"] is not None:
                checksum = digest(manifest["payload_sha256"])
                if manifest["feed_name"] not in FEEDS or manifest["raw_key"] != f"bronze/raw/{manifest['feed_name']}/sha256={checksum[:2]}/{checksum}.pb.gz":
                    raise ValueError
        except (KeyError, TypeError, ValueError, CollectionError):
            raise CollectionError("storage") from None

    def reconcile(self, manifests):
        """Storage-only replay of durable receipts; never calls the feed provider.

        Does not claim to recover a response lost before its raw object persisted.
        Inspect missing slots/attempting states in the coordinator separately.
        """
        results = []
        for manifest in manifests:
            try:
                if manifest.get("state") == "attempting":
                    results.append({"capture_id": None, "status": "response_not_durable"})
                    continue
                self.validate_receipt(manifest)
                if manifest["raw_key"] is not None:
                    self.verify(manifest, self.get(manifest["raw_key"]))
                self.put(manifest["manifest_key"], encoded(manifest), "application/json")
                results.append({"capture_id": manifest["capture_id"], "status": "committed"})
            except CollectionError:
                results.append({"capture_id": manifest.get("capture_id"), "status": "unrecoverable_or_storage_unavailable"})
        return results

    def archive_static(self, payload, *, kind, provenance):
        """Explicit owner operation, never called from the scheduled worker.

        Store an original ZIP, mapping or provenance file without altering bytes.
        The caller supplies reviewed provenance; unknown download dates stay null.
        """
        if kind not in {"schedule", "mapping", "provenance"}:
            raise CollectionError("configuration")
        checksum = sha256(payload).hexdigest()
        key = f"bronze/static/sha256={checksum}/{kind}"
        self.put(key, payload, "application/octet-stream")
        manifest = {"schema_version": "1.0", "sha256": checksum, "bytes": len(payload),
                    "raw_key": key, "source_attribution": ATTRIBUTION, "provenance": provenance}
        self.put(key + ".json", encoded(manifest), "application/json")
        return manifest
