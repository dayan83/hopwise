"""One bounded capture cycle; safe to invoke from a future external scheduler."""

from datetime import datetime, timezone
from hashlib import sha256
import logging
import time
from uuid import uuid4

import httpx

import safe_logging  # Install the existing stable HTTP-log redaction once.
from data_collection import COLLECTOR_VERSION
from data_collection.config import CollectionError
from data_collection.decode import parse_feed
from data_collection.models import CollectionMetadata


from data_collection.http_capture import CONTENT_TYPES, fetch_feed


def utc_now(clock):
    value = clock()
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise CollectionError("configuration")
    return value.astimezone(timezone.utc)


def collect_once(config, store, mapping, *, feeds=("trip_updates", "vehicle_positions"),
                 transport=None, clock=lambda: datetime.now(timezone.utc), sleep=time.sleep,
                 raw_store=None, stop_on_critical=False):
    """Capture full-feed quality before pilot filtering; continue after a feed failure.

    A persisted 'started' entry remains auditable after interruption. Re-running
    produces new run metadata and idempotently retries observation inserts.
    """
    if not feeds or len(set(feeds)) != len(feeds) or any(feed not in {"trip_updates", "vehicle_positions"} for feed in feeds):
        raise CollectionError("configuration")
    collection_id, results = uuid4().hex, []
    for feed in feeds:
        started = utc_now(clock)
        metadata = CollectionMetadata(collection_id=collection_id, collection_started_utc=started,
            capture_id=uuid4().hex,
            feed_name=feed, static_feed_id=mapping.static_feed_id, mapping_sha256=mapping.fingerprint,
            collector_version=COLLECTOR_VERSION,
            feed_stale_after_seconds=config.stale_after_seconds,
            measurement_stale_after_seconds=config.measurement_stale_after_seconds, future_skew_seconds=config.future_skew_seconds)
        store.started(metadata)
        observations, payload = (), None
        try:
            payload, attempts = fetch_feed(config, feed, transport=transport, sleep=sleep)
            collected = utc_now(clock)
            metadata = metadata.model_copy(update={"http_attempts": attempts,
                "captured_at_utc": collected, "fetch_outcome": "success",
                "payload_sha256": sha256(payload).hexdigest(), "payload_bytes": len(payload)})
            # Never archive a response that echoes the actual credential.
            if config.key.get_secret_value().encode() in payload:
                raise CollectionError("unsafe_payload")
            parsed = parse_feed(payload, feed, collected_at=collected, mapping=mapping,
                measurement_stale_after_seconds=config.measurement_stale_after_seconds,
                future_skew_seconds=config.future_skew_seconds,
                trip_relationships=store.trip_relationships(collection_id) if feed == "vehicle_positions" else None)
            age = (collected - parsed.feed_timestamp_utc).total_seconds() if parsed.feed_timestamp_utc is not None else None
            freshness = ("unknown" if age is None else "future" if age < -config.future_skew_seconds else
                         "stale" if age > config.stale_after_seconds else "fresh")
            observations = parsed.observations
            metadata = metadata.model_copy(update={"feed_timestamp_utc": parsed.feed_timestamp_utc,
                "feed_age_seconds": age, "freshness": freshness, "source_schema_version": parsed.source_schema_version,
                "records_seen": parsed.records_seen, "records_selected": len(observations), "decode_outcome": "success",
                "quality": parsed.quality, "validation_failures": parsed.quality.validation_failures,
                "status": "partial" if parsed.quality.validation_failures or parsed.quality.invalid_optional_vehicle_fields or freshness != "fresh" else "success"})
        except CollectionError as error:
            metadata = metadata.model_copy(update={"status": "failed", "error_category": error.category,
                "fetch_outcome": "failed" if metadata.fetch_outcome != "success" else "success",
                "decode_outcome": "failed" if metadata.fetch_outcome == "success" else "not_attempted",
                "http_attempts": error.attempts or metadata.http_attempts})
        except Exception:
            # Never send raw exception objects, source payloads or URLs to logs.
            metadata = metadata.model_copy(update={"status": "failed", "error_category": "unexpected"})
        metadata = metadata.model_copy(update={"collection_finished_utc": utc_now(clock)})
        if raw_store is not None:
            try:
                raw_key, manifest_key = raw_store.save(metadata, payload if metadata.decode_outcome == "success" else None)
                metadata = metadata.model_copy(update={"raw_snapshot_path": raw_key, "capture_manifest_path": manifest_key})
            except CollectionError as error:
                observations = ()
                metadata = metadata.model_copy(update={"status": "failed", "error_category": error.category})
        metadata = store.finish(metadata, observations)
        logging.getLogger("hopwise.collection").info(
            "collection_id=%s feed=%s status=%s retained=%s error_category=%s",
            collection_id, feed, metadata.status, metadata.records_retained, metadata.error_category)
        results.append(metadata)
        if stop_on_critical and metadata.error_category in {"authentication", "rate_limited"}:
            break
    return tuple(results)
