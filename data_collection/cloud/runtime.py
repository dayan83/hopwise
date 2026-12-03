"""Minute dispatcher and short SQS worker; no sleeping or recurring local loop.

Import is inert. Only explicitly configured Lambda handlers construct SDK clients.
All core functions accept injected clients, clocks and transports for offline use.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
import re
import time
from uuid import uuid4

from pydantic import SecretStr

from data_collection.cloud.bronze import FEEDS, S3BronzeStore, digest, encoded, iso, utc
from data_collection.cloud.coordination import DynamoCoordinator, SSMSecret
from data_collection.config import CollectionError, CollectorConfig
from data_collection.http_capture import fetch_feed


@dataclass(frozen=True)
class CloudConfig:
    bucket: str
    table: str
    queue_url: str
    parameter: str
    static_feed_id: str
    mapping_sha256: str
    static_manifest_sha256: str
    interval_seconds: int = 30
    # Optional UTC operating hours. None means 24/7; research default is unchanged.
    start_hour_utc: int | None = None
    end_hour_utc: int | None = None

    def __post_init__(self):
        digest(self.mapping_sha256)
        digest(self.static_manifest_sha256)
        if (not isinstance(self.static_feed_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", self.static_feed_id)
                or type(self.interval_seconds) is not int or self.interval_seconds not in {30, 60}
                or not isinstance(self.queue_url, str)
                or not re.fullmatch(r"https://sqs\.ap-southeast-2\.amazonaws\.com/[0-9]{12}/[A-Za-z0-9_-]+", self.queue_url)):
            raise CollectionError("configuration")
        hours = (self.start_hour_utc, self.end_hour_utc)
        if hours != (None, None) and (any(type(h) is not int or not 0 <= h <= 23 for h in hours) or hours[0] == hours[1]):
            raise CollectionError("configuration")
        # Reuse adapter configuration validation without any service operations.
        S3BronzeStore(None, self.bucket)
        DynamoCoordinator(None, self.table)
        SSMSecret(None, self.parameter)

    @property
    def static_reference(self):
        return {"static_feed_id": self.static_feed_id, "mapping_sha256": self.mapping_sha256,
                "manifest_key": f"bronze/static/sha256={self.static_manifest_sha256}/provenance",
                "manifest_sha256": self.static_manifest_sha256}

    def operating(self, at):
        if self.start_hour_utc is None:
            return True
        hour = utc(at).hour
        start, end = self.start_hour_utc, self.end_hour_utc
        return start <= hour < end if start < end else hour >= start or hour < end


def parse_scheduled(value):
    try:
        if not isinstance(value, str) or len(value) > 32:
            raise ValueError
        at = utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        if at.microsecond or at.second:
            raise ValueError
        return at
    except (TypeError, ValueError):
        raise CollectionError("configuration") from None


def dispatch(event, *, config, queue, clock=lambda: datetime.now(timezone.utc)):
    """Use actual readiness as this minute's phase; reject late duplicate dispatch.

    Scheduler offers minute precision, not :00 delivery. A cycle pair anchors at
    dispatcher readiness and 30s later, with SQS delay 0/30.
    A late duplicate may enqueue duplicate messages, but never duplicate HTTP.
    """
    try:
        at = parse_scheduled(event["scheduled_time"])
        now = utc(clock())
        age = (now - at).total_seconds()
        if not 0 <= age < 60:
            return {"status": "stale", "enqueued": 0}
        if not config.operating(now):
            return {"status": "outside_hours", "enqueued": 0}
        # Stable identities come from the logical Scheduler minute, not delivery
        # time. Record readiness separately; second target is readiness +30s.
        entries = []
        for offset in range(0, 60, config.interval_seconds):
            due = now.timestamp() + offset
            entries.append({"Id": str(offset), "DelaySeconds": offset,
                "MessageBody": encoded({"schema_version": "1.0", "slot": int(at.timestamp()) + offset,
                    "due_utc": iso(datetime.fromtimestamp(due, timezone.utc))}).decode()})
        result = queue.send_message_batch(QueueUrl=config.queue_url, Entries=entries)
        return {"status": "partial" if result.get("Failed") else "enqueued",
                "enqueued": len(result.get("Successful", [])), "failed": len(result.get("Failed", []))}
    except CollectionError:
        raise
    except Exception:
        raise CollectionError("configuration") from None


def parse_slot(message, now, interval):
    try:
        if not isinstance(message, dict) or set(message) != {"schema_version", "slot", "due_utc"}:
            raise ValueError
        slot = message["slot"]
        if (message["schema_version"] != "1.0" or type(slot) is not int or slot % interval
                or not isinstance(message["due_utc"], str) or len(message["due_utc"]) > 40):
            raise ValueError
        due = utc(datetime.fromisoformat(message["due_utc"].replace("Z", "+00:00")))
        # Dispatcher readiness must lie within its scheduled minute; the second
        # slot preserves that same offset, never permitting arbitrary future jobs.
        if not 0 <= due.timestamp() - slot < 60:
            raise ValueError
        age = (utc(now) - due).total_seconds()
        if not 0 <= age <= 20:
            return None
        return slot
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise CollectionError("configuration") from None


class BronzeWorker:
    def __init__(self, config, coordinator, store, secret, *, transport=None,
                 clock=lambda: datetime.now(timezone.utc), monotonic=time.monotonic,
                 emit=None):
        self.config, self.coordinator, self.store, self.secret = config, coordinator, store, secret
        self.transport, self.clock, self.monotonic = transport, clock, monotonic
        self.emit = emit or (lambda event: logging.getLogger("hopwise.bronze").info(encoded(event).decode()))

    def run(self, message, *, remaining_seconds=20):
        started, start_tick = utc(self.clock()), self.monotonic()
        owner = uuid4().hex
        event = {"schema_version": "1.0", "run_id": owner, "started_at_utc": iso(started),
            "status": "configuration", "attempted_feeds": 0, "committed_captures": 0,
            "successful_fetches": 0, "payload_bytes": 0, "compressed_bytes": 0,
            "captures": [], "duration_seconds": None, "actual_interval_seconds": None,
            "missing_logical_slots": None}
        acquired, slot, stop = False, None, False
        deadline = start_tick + min(18, max(0, remaining_seconds - 2))

        def enough(seconds=1):
            return self.monotonic() + seconds < deadline

        def allowed():
            return enough() and self.coordinator.permitted(owner, int(utc(self.clock()).timestamp()))

        try:
            slot = parse_slot(message, started, self.config.interval_seconds)
            event["slot"] = slot
            if slot is None:
                event["status"] = "stale"
                return event
            if not self.config.operating(started):
                event["status"] = "outside_hours"
                return event
            if not enough(4):
                event["status"] = "deadline"
                return event
            previous = self.coordinator.read("control")
            result = self.coordinator.acquire(slot, int(started.timestamp()), owner)
            event["status"] = result
            if result != "accepted":
                return event
            acquired = True
            if "next_start" in previous:
                event["actual_interval_seconds"] = started.timestamp() - (int(previous["next_start"]["N"]) - 25)
            if "last_slot" in previous:
                event["missing_logical_slots"] = max(0, (slot - int(previous["last_slot"]["N"])) // self.config.interval_seconds - 1)
            # A static provenance archive must exist before any paid/provider work.
            reference = self.config.static_reference
            source = self.store.get(reference["manifest_key"], limit=65536)
            from hashlib import sha256
            if sha256(source).hexdigest() != reference["manifest_sha256"]:
                raise CollectionError("configuration")
            try:
                provenance = json.loads(source)
                if (provenance.get("review_status") != "reviewed"
                        or provenance.get("static_feed_id") != reference["static_feed_id"]
                        or provenance.get("mapping_sha256") != reference["mapping_sha256"]):
                    raise ValueError
            except (ValueError, AttributeError):
                raise CollectionError("configuration") from None
            key = self.secret.get()
            fetch_config = CollectorConfig(key=SecretStr(key), max_retries=0, timeout_seconds=4)
            event["status"] = "complete"
            for feed in FEEDS:
                if not allowed():
                    event["status"] = "deadline_or_stopped"
                    break
                feed_started = utc(self.clock())
                self.coordinator.checkpoint(slot, owner, feed, {"state": "attempting", "started_at_utc": iso(feed_started)})
                # Recheck stop and time immediately before each provider request.
                if not enough(4) or not allowed():
                    event["status"] = "deadline_or_stopped"
                    break
                event["attempted_feeds"] += 1
                payload, failure, attempts, status, captured = None, None, 1, None, None
                try:
                    payload, attempts = fetch_feed(fetch_config, feed, transport=self.transport,
                        monotonic=self.monotonic, deadline=min(deadline - 4, self.monotonic() + 5))
                    captured = utc(self.clock())
                    status = 200
                    if key.encode() in payload:
                        payload = None
                        raise CollectionError("unsafe_payload")
                    event["successful_fetches"] += 1
                except CollectionError as error:
                    failure = error.category
                    status = getattr(error, "http_status", None)
                    if failure in {"authentication", "rate_limited"}:
                        stop = True
                        self.coordinator.halt(owner)
                manifest, compressed = self.store.prepare(slot=slot, feed=feed, started=feed_started,
                    captured=captured, payload=payload, error=failure, attempts=attempts,
                    http_status=status, static_reference=reference)
                self.coordinator.checkpoint(slot, owner, feed, manifest)
                if not enough():
                    event["status"] = "storage_incomplete"
                    break
                self.store.commit(manifest, compressed)
                event["committed_captures"] += 1
                event["payload_bytes"] += manifest["payload_bytes"] or 0
                event["compressed_bytes"] += manifest["compressed_bytes"] or 0
                event["captures"].append({"feed": feed, "status": manifest["status"],
                    "error_category": manifest["error_category"], "freshness": manifest.get("freshness"),
                    "feed_age_seconds": manifest.get("feed_age_seconds"), "quality": manifest["quality"]})
                if failure or manifest["status"] != "success":
                    event["status"] = "partial"
                if stop:
                    event["status"] = "emergency_stopped"
                    break
        except CollectionError as error:
            event["status"] = error.category
            # Do not keep hitting SSM/configuration/storage failures each minute.
            stop = acquired
        except Exception:
            event["status"] = "unexpected"
            stop = acquired
        finally:
            if acquired:
                try:
                    self.coordinator.finish(slot, owner, int(utc(self.clock()).timestamp()), stop=stop,
                        failed=event["successful_fetches"] == 0, outcome=event["status"])
                except Exception:
                    # Lease expires after hard Lambda timeout. Never retry HTTP.
                    event["status"] = "coordination_incomplete"
            event["duration_seconds"] = round(max(0, self.monotonic() - start_tick), 4)
            try:
                self.emit(event)
            except Exception:
                pass  # Telemetry is best effort; capture state is durable.
        return event


def handle_sqs(event, context, worker):
    """Batch size one. Acknowledge controlled failures; never retry feed fetches.

    Abrupt termination can redeliver the message; durable claim rejects duplicate
    HTTP. Receipts can be reconciled separately without a network refetch.
    """
    try:
        records = event["Records"]
        if len(records) != 1 or len(records[0]["body"]) > 512:
            raise ValueError
        message = json.loads(records[0]["body"])
    except (KeyError, TypeError, ValueError):
        return {"batchItemFailures": []}  # Malformed work cannot reach providers.
    remaining = context.get_remaining_time_in_millis() / 1000
    if remaining > 20:
        # A longer hard timeout invalidates the global lease's safety argument.
        return {"batchItemFailures": []}
    worker.run(message, remaining_seconds=remaining)
    return {"batchItemFailures": []}


def _sdk_log_safety():
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_bronze_sdk_safety", False):
        return

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        if record.name.split(".")[0] in {"boto3", "botocore", "s3transfer", "urllib3"}:
            record.msg, record.args = "AWS transport details omitted", ()
            record.exc_info = record.exc_text = record.stack_info = None
        return record
    factory._bronze_sdk_safety = True
    # Preserve the shared HTTP wrapper's idempotence marker as well as its
    # behaviour. Installing AWS redaction must not reinstall existing guards.
    factory._hopwise_http_safety = getattr(previous, "_hopwise_http_safety", False)
    logging.setLogRecordFactory(factory)


def configured_clients(services):
    """Only the deployed Lambda handler calls this, never offline CLI/tests.

    Deployment still requires separate approval. No application-provided access
    keys, no .env, no retries, no dynamic region or endpoint override.
    """
    try:
        config = CloudConfig(**{name: os.environ["BRONZE_" + name.upper()] for name in (
            "bucket", "table", "queue_url", "parameter", "static_feed_id", "mapping_sha256", "static_manifest_sha256")},
            interval_seconds=int(os.environ.get("BRONZE_INTERVAL_SECONDS", "30")),
            start_hour_utc=int(os.environ["BRONZE_START_HOUR_UTC"]) if "BRONZE_START_HOUR_UTC" in os.environ else None,
            end_hour_utc=int(os.environ["BRONZE_END_HOUR_UTC"]) if "BRONZE_END_HOUR_UTC" in os.environ else None)
        if os.environ.get("AWS_REGION") != "ap-southeast-2":
            raise ValueError
        _sdk_log_safety()
        import boto3  # Runtime/deployment dependency; no credential lookup at import.
        from botocore.config import Config
        sdk = Config(region_name="ap-southeast-2", retries={"total_max_attempts": 1},
                     connect_timeout=2, read_timeout=3)
        clients = {name: boto3.client(name, config=sdk) for name in services}
        return config, clients
    except Exception:
        raise CollectionError("configuration") from None


def dispatcher_handler(event, context):
    if os.environ.get("BRONZE_ENABLED") != "true":
        return {"status": "disabled"}
    try:
        config, clients = configured_clients(("sqs",))
        return dispatch(event, config=config, queue=clients["sqs"])
    except Exception:
        return {"status": "configuration_or_dispatch_error"}


def worker_handler(event, context):
    if os.environ.get("BRONZE_ENABLED") != "true":
        return {"batchItemFailures": []}
    try:
        config, clients = configured_clients(("s3", "dynamodb", "ssm"))
        worker = BronzeWorker(config, DynamoCoordinator(clients["dynamodb"], config.table),
            S3BronzeStore(clients["s3"], config.bucket), SSMSecret(clients["ssm"], config.parameter))
        return handle_sqs(event, context, worker)
    except Exception:
        # Fail closed and avoid raw Lambda exception diagnostics/retry loops.
        logging.getLogger("hopwise.bronze").error('{"status":"startup_configuration_error"}')
        return {"batchItemFailures": []}
