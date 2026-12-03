"""AWS-compatible fakes + MockTransport only; no boto3/credential-chain access."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
import gzip
import io
import json
import logging
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace, ModuleType

from google.transit import gtfs_realtime_pb2 as gtfs
import httpx
import pytest

from data_collection.cloud.bronze import S3BronzeStore, encoded, iso, profile
from data_collection.cloud.coordination import DynamoCoordinator, SSMSecret, n, s
from data_collection.cloud.runtime import (BronzeWorker, CloudConfig, dispatch, handle_sqs,
    dispatcher_handler, worker_handler, _sdk_log_safety)
from data_collection.config import CollectionError, CollectorConfig
from data_collection.http_capture import fetch_feed
from data_collection.synthetic import REFERENCE_TIME, feed_bytes
from pydantic import SecretStr


KEY = "synthetic-gtfs-test-only"
AT = REFERENCE_TIME
SLOT = int(AT.timestamp())
PROVENANCE = encoded({"review_status": "reviewed", "static_feed_id": "synthetic-static-v1",
                      "mapping_sha256": "a" * 64})
CONFIG = CloudConfig(bucket="synthetic-bronze", table="synthetic-coordination",
    queue_url="https://sqs.ap-southeast-2.amazonaws.com/000000000000/synthetic",
    parameter="/synthetic/key", static_feed_id="synthetic-static-v1", mapping_sha256="a" * 64,
    static_manifest_sha256=sha256(PROVENANCE).hexdigest())


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Cloud tests must not access credentials or live services")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.delenv("BRONZE_ENABLED", raising=False)


class AWSFailure(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}
        super().__init__("synthetic raw diagnostic must not escape")


class S3:
    def __init__(self):
        self.objects, self.calls = {}, []
        self.fail = None
        self.lock = threading.Lock()

    def put_object(self, **args):
        self.calls.append(("put", args["Key"]))
        assert args["IfNoneMatch"] == "*"
        assert args["ServerSideEncryption"] == "AES256"
        if self.fail and self.fail(args["Key"]):
            raise AWSFailure("ServiceUnavailable")
        with self.lock:
            if args["Key"] in self.objects:
                raise AWSFailure("PreconditionFailed")
            self.objects[args["Key"]] = bytes(args["Body"])

    def get_object(self, **args):
        self.calls.append(("get", args["Key"]))
        if args["Key"] not in self.objects:
            raise AWSFailure("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[args["Key"]])}


class Dynamo:
    """Emulate the specific atomic conditions, including transaction rollback."""
    def __init__(self):
        self.items = {"control": {"pk": s("control"), "enabled": {"BOOL": True}}}
        self.lock = threading.Lock()
        self.calls = []

    def get_item(self, **args):
        assert args["ConsistentRead"]
        self.calls.append("read")
        return {"Item": deepcopy(self.items.get(args["Key"]["pk"]["S"], {}))}

    def transact_write_items(self, **args):
        self.calls.append("claim")
        update, put = args["TransactItems"][0]["Update"], args["TransactItems"][1]["Put"]
        assert "enabled=:true" in update["ConditionExpression"]
        assert "failed_cycles<:three" in update["ConditionExpression"]
        for condition in ("lease_until<=:now", "next_start<=:now", "last_slot<:slot"):
            assert condition in update["ConditionExpression"]
        assert put["ConditionExpression"] == "attribute_not_exists(pk)"
        values = update["ExpressionAttributeValues"]
        now, slot = int(values[":now"]["N"]), int(values[":slot"]["N"])
        with self.lock:
            c = self.items.get("control", {})
            if (c.get("enabled") != {"BOOL": True} or int(c.get("failed_cycles", n(0))["N"]) >= 3
                    or int(c.get("lease_until", n(0))["N"]) > now
                    or int(c.get("next_start", n(0))["N"]) > now
                    or int(c.get("last_slot", n(0))["N"]) >= slot
                    or put["Item"]["pk"]["S"] in self.items):
                raise AWSFailure("TransactionCanceledException")
            c.update(lease_until=values[":lease"], next_start=values[":next"],
                     last_slot=values[":slot"], owner=values[":owner"])
            self.items[put["Item"]["pk"]["S"]] = deepcopy(put["Item"])

    def put_item(self, **args):
        self.calls.append("checkpoint")
        with self.lock:
            key = args["Item"]["pk"]["S"]
            previous = self.items.get(key)
            if previous and previous.get("owner") != args["ExpressionAttributeValues"][":owner"]:
                raise AWSFailure("ConditionalCheckFailedException")
            self.items[key] = deepcopy(args["Item"])

    def update_item(self, **args):
        self.calls.append("update")
        with self.lock:
            item = self.items.get(args["Key"]["pk"]["S"], {})
            v = args["ExpressionAttributeValues"]
            if item.get("owner") != v[":owner"]:
                raise AWSFailure("ConditionalCheckFailedException")
            if ":done" in v:
                item["state"] = v[":done"]
            if ":outcome" in v:
                item["outcome"] = v[":outcome"]
            if ":now" in v:
                item["lease_until"] = v[":now"]
            if ":failures" in v:
                item["failed_cycles"] = v[":failures"]
            if ":false" in v:
                item["enabled"] = v[":false"]


class SSM:
    def get_parameter(self, **args):
        assert args == {"Name": "/synthetic/key", "WithDecryption": True}
        return {"Parameter": {"Type": "SecureString", "Value": KEY}}


def rig(respond=None, *, config=CONFIG):
    s3, dynamo, events, calls = S3(), Dynamo(), [], []
    s3.objects[config.static_reference["manifest_key"]] = PROVENANCE
    now = [AT]
    tick = [0.0]
    def handler(request):
        calls.append(request.url.path)
        assert request.headers["KeyID"] == KEY
        if respond:
            return respond(request)
        feed = "trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"
        return httpx.Response(200, content=feed_bytes(feed))
    store, coordinator = S3BronzeStore(s3, config.bucket), DynamoCoordinator(dynamo, config.table)
    worker = BronzeWorker(config, coordinator, store, SSMSecret(SSM(), config.parameter),
        transport=httpx.MockTransport(handler), clock=lambda: now[0], monotonic=lambda: tick[0], emit=events.append)
    return SimpleNamespace(worker=worker, store=store, coordinator=coordinator, s3=s3, dynamo=dynamo,
        calls=calls, events=events, now=now, tick=tick)


def message(offset=0):
    return {"schema_version": "1.0", "slot": SLOT + offset, "due_utc": iso(AT + timedelta(seconds=offset))}


def manifests(r):
    return [json.loads(body) for key, body in r.s3.objects.items() if key.startswith("bronze/captures/")]


def test_capture_integrity_provenance_and_independent_commit():
    r = rig()
    event = r.worker.run(message())
    assert event["status"] == "complete"
    assert event["attempted_feeds"] == event["committed_captures"] == 2
    assert len(r.calls) == 2
    for m in manifests(r):
        body = feed_bytes(m["feed_name"])
        assert gzip.decompress(r.s3.objects[m["raw_key"]]) == body
        assert m["payload_sha256"] == sha256(body).hexdigest()
        assert m["captured_at_utc"] == iso(AT)
        assert m["static_reference"] == CONFIG.static_reference
        assert m["http_attempts"] == 1 and m["http_status"] == 200
        assert m["feed_timestamp_utc"] == iso(AT)
        assert "year=2026/month=12/day=01/hour=00" in m["manifest_key"]
    assert len([c for c in r.s3.calls if c[0] == "put"]) == 4
    assert len(r.coordinator.receipts(SLOT)) == 2


def test_duplicate_slot_and_deduplicated_raw_across_distinct_slots():
    r = rig()
    r.worker.run(message())
    assert r.worker.run(message())["status"] == "duplicate"
    assert len(r.calls) == 2
    r.now[0] += timedelta(seconds=30)
    event = r.worker.run(message(30))
    assert event["actual_interval_seconds"] == 30
    assert event["missing_logical_slots"] == 0
    assert len(manifests(r)) == 4
    assert len([k for k in r.s3.objects if k.startswith("bronze/raw/")]) == 2


@pytest.mark.parametrize("age", [-1, 21, 300])
def test_stale_or_early_events_do_not_touch_provider(age):
    r = rig()
    r.now[0] += timedelta(seconds=age)
    assert r.worker.run(message())["status"] == "stale"
    assert r.calls == [] and r.dynamo.calls == []


@pytest.mark.parametrize("change", [{"slot": True}, {"slot": SLOT + 1}, {"schema_version": "bad"},
    {"due_utc": "2026-12-01"}, {"due_utc": iso(AT + timedelta(seconds=60))}, {"extra": "injected"}])
def test_malformed_events_fail_closed(change):
    r = rig()
    assert r.worker.run({**message(), **change})["status"] == "configuration"
    assert not r.calls


def test_concurrent_invocations_share_global_lease():
    r = rig()
    assert r.coordinator.acquire(SLOT, SLOT, "owner-a") == "accepted"
    results = []
    def attempt():
        results.append(r.coordinator.acquire(SLOT + 30, SLOT + 30, "owner-b"))
    threads = [threading.Thread(target=attempt) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == ["busy_or_rate_limited"] * 5
    assert r.coordinator.permitted("owner-a", SLOT + 39)
    assert not r.coordinator.permitted("owner-a", SLOT + 40)
    assert r.coordinator.acquire(SLOT + 60, SLOT + 60, "owner-b") == "accepted"
    with pytest.raises(CollectionError):
        r.coordinator.finish(SLOT, "owner-a", SLOT + 61)
    assert r.dynamo.items["control"]["owner"] == s("owner-b")


def test_persistent_stop_and_rate_protection():
    r = rig()
    r.dynamo.items["control"]["enabled"] = {"BOOL": False}
    assert r.worker.run(message())["status"] == "stopped"
    assert not r.calls
    r.dynamo.items["control"]["enabled"] = {"BOOL": True}
    r.worker.run(message())
    assert r.coordinator.acquire(SLOT + 30, SLOT + 24, "b") == "busy_or_rate_limited"
    assert r.coordinator.acquire(SLOT + 30, SLOT + 25, "b") == "accepted"


@pytest.mark.parametrize("status,category", [(401, "authentication"), (403, "authentication"), (429, "rate_limited")])
def test_critical_provider_failures_stop_persistently_without_retry(status, category):
    r = rig(lambda _: httpx.Response(status))
    result = r.worker.run(message())
    assert result["status"] == "emergency_stopped"
    assert len(r.calls) == 1
    m, = manifests(r)
    assert m["error_category"] == category and m["http_status"] == status
    assert m["raw_key"] is None
    r.now[0] += timedelta(seconds=30)
    assert r.worker.run(message(30))["status"] == "stopped"
    assert len(r.calls) == 1


def test_partial_feed_failure_does_not_lose_other_feed():
    r = rig(lambda request: httpx.Response(503) if request.url.path.endswith("trip-updates")
            else httpx.Response(200, content=feed_bytes("vehicle_positions")))
    event = r.worker.run(message())
    assert event["status"] == "partial"
    assert event["attempted_feeds"] == 2 and event["successful_fetches"] == 1
    assert {m["status"] for m in manifests(r)} == {"success", "failed"}


def test_three_fully_failed_cycles_trip_persistent_breaker():
    r = rig(lambda _: httpx.Response(503))
    for offset in (0, 30, 60):
        r.now[0] = AT + timedelta(seconds=offset)
        r.worker.run(message(offset))
    r.now[0] = AT + timedelta(seconds=90)
    assert r.worker.run(message(90))["status"] == "busy_or_rate_limited"
    assert len(r.calls) == 6


def test_deadline_without_request_and_between_feeds():
    r = rig()
    assert r.worker.run(message(), remaining_seconds=5)["status"] == "deadline"
    assert not r.calls
    def slow(_):
        r.tick[0] = 14.5
        return httpx.Response(200, content=feed_bytes("trip_updates"))
    r = rig(slow)
    result = r.worker.run(message())
    assert len(r.calls) == 1
    assert result["status"] == "deadline_or_stopped"
    assert len(manifests(r)) == 1


def test_interrupted_raw_manifest_write_recovers_without_provider():
    r = rig()
    r.s3.fail = lambda key: key.startswith("bronze/captures/")
    assert r.worker.run(message())["status"] == "storage"
    assert len(r.calls) == 1 and not manifests(r)
    receipt, = r.coordinator.receipts(SLOT)
    assert receipt["raw_key"] in r.s3.objects
    r.s3.fail = None
    assert r.store.reconcile([receipt])[0]["status"] == "committed"
    assert r.store.reconcile([receipt])[0]["status"] == "committed"
    assert len(manifests(r)) == 1 and len(r.calls) == 1


def test_response_lost_before_raw_write_cannot_be_reconstructed():
    r = rig()
    r.s3.fail = lambda key: key.startswith("bronze/raw/")
    r.worker.run(message())
    receipt, = r.coordinator.receipts(SLOT)
    assert r.store.reconcile([receipt])[0]["status"] == "unrecoverable_or_storage_unavailable"
    assert not manifests(r) and len(r.calls) == 1


@pytest.mark.parametrize("damage", ["raw", "manifest"])
def test_existing_conflicting_objects_are_never_overwritten(damage):
    r = rig()
    m, body = r.store.prepare(slot=SLOT, feed="trip_updates", started=AT, captured=AT,
        static_reference=CONFIG.static_reference, payload=feed_bytes("trip_updates"), attempts=1)
    key = m["raw_key"] if damage == "raw" else m["manifest_key"]
    r.s3.objects[key] = b"wrong evidence"
    with pytest.raises(CollectionError, match="storage"):
        r.store.commit(m, body)
    assert r.s3.objects[key] == b"wrong evidence"


def test_missing_credentials_or_static_provenance_fail_before_http():
    r = rig()
    r.worker.secret = SSMSecret(SimpleNamespace(get_parameter=lambda **_: {"Parameter": {"Type": "String", "Value": KEY}}), CONFIG.parameter)
    assert r.worker.run(message())["status"] == "configuration"
    assert not r.calls
    r = rig()
    r.s3.objects.clear()
    assert r.worker.run(message())["status"] == "storage"
    assert not r.calls


@pytest.mark.parametrize("payload", [b"not protobuf", b"", b"\x80"])
def test_invalid_protobuf_is_flagged_and_preserved_as_bounded_evidence(payload):
    r = rig(lambda _: httpx.Response(200, content=payload))
    event = r.worker.run(message())
    assert event["status"] == "partial"
    for m in manifests(r):
        assert m["decode_outcome"] == "failed"
        assert gzip.decompress(r.s3.objects[m["raw_key"]]) == payload


def test_secret_echo_is_not_archived_or_logged():
    r = rig(lambda _: httpx.Response(200, content=KEY.encode()))
    r.worker.run(message())
    assert all(m["raw_key"] is None for m in manifests(r))
    assert KEY not in json.dumps(r.events)
    assert not any(KEY.encode() in body for body in r.s3.objects.values())
    assert "KeyID" not in json.dumps(r.events)


def test_profile_preserves_absence_vs_explicit_zero_and_skipped_quality():
    feed = gtfs.FeedMessage.FromString(feed_bytes("vehicle_positions"))
    vehicle = feed.entity[0].vehicle
    assert profile(feed.SerializeToString(), "vehicle_positions", AT)["quality"]["occupancy_status_present"] == 0
    vehicle.occupancy_status, vehicle.occupancy_percentage = 0, 0
    vehicle.timestamp = 0
    q = profile(feed.SerializeToString(), "vehicle_positions", AT)["quality"]
    assert q["occupancy_status_present"] == q["occupancy_percentage_present"] == 1
    assert q["vehicle_timestamps_present"] == q["vehicle_timestamps_stale"] == 1
    feed = gtfs.FeedMessage.FromString(feed_bytes("trip_updates"))
    feed.entity[0].trip_update.stop_time_update[0].schedule_relationship = gtfs.TripUpdate.StopTimeUpdate.SKIPPED
    p = profile(feed.SerializeToString(), "trip_updates", AT)
    assert p["quality"]["skipped_stops"] == p["quality"]["skipped_timing_messages"] == 1
    assert "skipped_timing_present" in p["quality_flags"]


@pytest.mark.parametrize("age,freshness", [(-61, "future"), (0, "fresh"), (301, "stale")])
def test_feed_freshness(age, freshness):
    assert profile(feed_bytes("trip_updates"), "trip_updates", AT + timedelta(seconds=age))["freshness"] == freshness


def test_dispatch_delays_no_wait_and_partial_send_no_retry():
    calls = []
    queue = SimpleNamespace(send_message_batch=lambda **kwargs: calls.append(kwargs) or {"Successful": [{"Id": "0"}], "Failed": [{"Id": "30"}]})
    result = dispatch({"scheduled_time": iso(AT)}, config=CONFIG, queue=queue, clock=lambda: AT + timedelta(seconds=7))
    assert result == {"status": "partial", "enqueued": 1, "failed": 1}
    assert [e["DelaySeconds"] for e in calls[0]["Entries"]] == [0, 30]
    bodies = [json.loads(e["MessageBody"]) for e in calls[0]["Entries"]]
    assert [m["slot"] for m in bodies] == [SLOT, SLOT + 30]
    assert bodies[1]["due_utc"] == iso(AT + timedelta(seconds=37))
    assert len(calls) == 1


@pytest.mark.parametrize("offset", [-1, 60, 300])
def test_stale_dispatch_does_not_enqueue(offset):
    queue = SimpleNamespace(send_message_batch=lambda **_: pytest.fail("Must not enqueue"))
    assert dispatch({"scheduled_time": iso(AT)}, config=CONFIG, queue=queue,
        clock=lambda: AT + timedelta(seconds=offset))["enqueued"] == 0


def test_hour_window_and_sixty_second_mode():
    r = rig(config=replace(CONFIG, start_hour_utc=1, end_hour_utc=3))
    assert r.worker.run(message())["status"] == "outside_hours"
    assert not r.calls
    calls = []
    queue = SimpleNamespace(send_message_batch=lambda **kwargs: calls.append(kwargs) or {"Successful": [{}]})
    dispatch({"scheduled_time": iso(AT)}, config=replace(CONFIG, interval_seconds=60), queue=queue, clock=lambda: AT)
    assert len(calls[0]["Entries"]) == 1
    overnight = replace(CONFIG, start_hour_utc=23, end_hour_utc=1)
    assert overnight.operating(AT) and not overnight.operating(AT + timedelta(hours=2))


def test_static_archive_is_immutable_and_lossless():
    r = rig()
    manifest = r.store.archive_static(b"synthetic zip", kind="schedule", provenance={"downloaded_at_utc": None})
    assert r.s3.objects[manifest["raw_key"]] == b"synthetic zip"
    assert manifest["sha256"] == sha256(b"synthetic zip").hexdigest()
    assert r.store.archive_static(b"synthetic zip", kind="schedule", provenance={"downloaded_at_utc": None}) == manifest


def test_default_handlers_are_inert_and_sqs_ack_does_not_retry_controlled_failure(monkeypatch):
    monkeypatch.setattr("data_collection.cloud.runtime.configured_clients", lambda: pytest.fail("No opt-in"))
    assert dispatcher_handler({}, None) == {"status": "disabled"}
    assert worker_handler({}, None) == {"batchItemFailures": []}
    r = rig(lambda _: httpx.Response(401))
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 20000)
    event = {"Records": [{"body": json.dumps(message())}]}
    assert handle_sqs(event, context, r.worker) == {"batchItemFailures": []}
    assert handle_sqs(event, context, r.worker) == {"batchItemFailures": []}
    assert len(r.calls) == 1


def test_sdk_log_redaction_and_best_effort_telemetry(caplog, monkeypatch):
    monkeypatch.setattr(logging, "_logRecordFactory", logging.getLogRecordFactory())
    _sdk_log_safety()
    original = logging.getLogRecordFactory()
    _sdk_log_safety()
    import safe_logging
    safe_logging.install_http_log_safety()
    assert logging.getLogRecordFactory() is original
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("botocore.endpoint").debug("credential=%s", KEY)
    assert KEY not in caplog.text and "details omitted" in caplog.text
    r = rig()
    r.worker.emit = lambda _: (_ for _ in ()).throw(RuntimeError(KEY))
    assert r.worker.run(message())["committed_captures"] == 2


def test_external_http_deadline_and_no_retries():
    config = CollectorConfig(key=SecretStr(KEY), max_retries=0)
    calls = []
    def fail(request):
        calls.append(request)
        raise httpx.ReadTimeout("sensitive diagnostic")
    with pytest.raises(CollectionError, match="timeout"):
        fetch_feed(config, "trip_updates", deadline=5, monotonic=lambda: 0,
            transport=httpx.MockTransport(fail))
    assert len(calls) == 1
    with pytest.raises(CollectionError, match="timeout"):
        fetch_feed(config, "trip_updates", deadline=0, monotonic=lambda: 0,
            transport=httpx.MockTransport(lambda _: pytest.fail("Expired")))


def test_cold_import_does_not_load_normalizer_ui_or_credentials():
    code = "import sys; import data_collection.cloud.runtime; assert not {'boto3', 'openai', 'streamlit', 'sqlite3', 'data_collection.decode', 'data_collection.models'} & set(sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_recovery_of_attempt_without_durable_response_reports_unknown():
    r = rig()
    result = r.store.reconcile([{"state": "attempting", "started_at_utc": iso(AT)}])
    assert result == [{"capture_id": None, "status": "response_not_durable"}]
    assert not r.calls


def test_second_feed_storage_failure_preserves_first_commit():
    r = rig()
    r.s3.fail = lambda key: key.startswith("bronze/raw/vehicle_positions/")
    assert r.worker.run(message())["status"] == "storage"
    first, = manifests(r)
    assert first["feed_name"] == "trip_updates"
    assert len(r.calls) == 2
    assert len(r.coordinator.receipts(SLOT)) == 2


def test_emergency_stop_between_feeds_prevents_second_request():
    r = rig()
    def respond(_):
        r.dynamo.items["control"]["enabled"] = {"BOOL": False}
        return httpx.Response(200, content=feed_bytes("trip_updates"))
    r = rig(respond)
    assert r.worker.run(message())["status"] == "deadline_or_stopped"
    assert len(r.calls) == 1 and len(manifests(r)) == 1


@pytest.mark.parametrize("body", [{}, {"Records": []}, {"Records": [{"body": "bad json"}]},
    {"Records": [{"body": "{}"}, {"body": "{}"}]}, {"Records": [{"body": "x" * 513}]}])
def test_invalid_sqs_batches_never_execute(body):
    r = rig()
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 20000)
    assert handle_sqs(body, context, r.worker) == {"batchItemFailures": []}
    assert not r.calls


def test_long_lambda_timeout_is_rejected_before_work():
    r = rig()
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 30000)
    assert handle_sqs({"Records": [{"body": json.dumps(message())}]}, context, r.worker) == {"batchItemFailures": []}
    assert not r.calls


def test_missing_slots_and_actual_capture_jitter_are_recorded():
    r = rig()
    r.worker.run(message())
    r.now[0] += timedelta(seconds=65)
    event = r.worker.run(message(60))
    assert event["missing_logical_slots"] == 1 and event["actual_interval_seconds"] == 65
    latest = [m for m in manifests(r) if m["slot_utc"] != iso(AT)]
    assert all(m["captured_at_utc"] == iso(r.now[0]) for m in latest)


@pytest.mark.parametrize("schema,incrementality,flag", [("9.0", 0, "unsupported_schema"),
    ("2.0", 1, "unsupported_incrementality")])
def test_unsupported_envelopes_remain_raw_evidence(schema, incrementality, flag):
    feed = gtfs.FeedMessage.FromString(feed_bytes("trip_updates"))
    feed.header.gtfs_realtime_version, feed.header.incrementality = schema, incrementality
    assert flag in profile(feed.SerializeToString(), "trip_updates", AT)["quality_flags"]


def test_receipt_cannot_write_arbitrary_s3_keys():
    r = rig()
    m, body = r.store.prepare(slot=SLOT, feed="trip_updates", started=AT, captured=AT,
        static_reference=CONFIG.static_reference, payload=feed_bytes("trip_updates"), attempts=1)
    m["raw_key"] = "outside/unsafe"
    with pytest.raises(CollectionError, match="storage"):
        r.store.commit(m, body)
    assert not r.calls and not any(c[0] == "put" for c in r.s3.calls)


def test_sdk_construction_is_region_fixed_no_retry_and_limited_to_required_services(monkeypatch):
    from data_collection.cloud.runtime import configured_clients
    for name in ("bucket", "table", "queue_url", "parameter", "static_feed_id", "mapping_sha256", "static_manifest_sha256"):
        monkeypatch.setenv("BRONZE_" + name.upper(), getattr(CONFIG, name))
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    calls = []
    fake_boto = ModuleType("boto3")
    fake_boto.client = lambda service, **args: calls.append((service, args)) or object()
    fake_config = ModuleType("botocore.config")
    fake_config.Config = lambda **args: args
    monkeypatch.setitem(sys.modules, "boto3", fake_boto)
    monkeypatch.setitem(sys.modules, "botocore.config", fake_config)
    monkeypatch.setattr(logging, "_logRecordFactory", logging.getLogRecordFactory())
    config, clients = configured_clients(("sqs",))
    assert config == CONFIG and list(clients) == ["sqs"]
    assert calls[0][1]["config"] == {"region_name": "ap-southeast-2", "retries": {"total_max_attempts": 1},
                                     "connect_timeout": 2, "read_timeout": 3}
    calls.clear()
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    with pytest.raises(CollectionError, match="configuration"):
        configured_clients(("sqs",))
    assert not calls


@pytest.mark.parametrize("field,value", [("interval_seconds", 1), ("interval_seconds", True),
    ("bucket", "../unsafe"), ("table", "*"), ("parameter", "not-a-path"),
    ("mapping_sha256", "bad"), ("queue_url", "https://example.invalid"),
    ("start_hour_utc", 24), ("static_feed_id", "../../outside")])
def test_configuration_rejects_unsafe_values(field, value):
    with pytest.raises(CollectionError):
        replace(CONFIG, **{field: value})


def test_ten_shared_worker_invocations_still_allow_only_one_live_fetcher():
    entered, release = threading.Event(), threading.Event()
    active, peak = [0], [0]
    guard = threading.Lock()

    def respond(request):
        with guard:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        try:
            entered.set()
            assert release.wait(10), "test must release the synthetic feed"
            feed = "trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"
            return httpx.Response(200, content=feed_bytes(feed))
        finally:
            with guard:
                active[0] -= 1

    r = rig(respond)
    def independent_worker():
        return BronzeWorker(CONFIG, DynamoCoordinator(r.dynamo, CONFIG.table), r.store,
            SSMSecret(SSM(), CONFIG.parameter), transport=r.worker.transport,
            clock=lambda: r.now[0], monotonic=lambda: r.tick[0], emit=r.events.append)
    with ThreadPoolExecutor(max_workers=10) as pool:
        first = pool.submit(independent_worker().run, message())
        try:
            assert entered.wait(5)
            others = [pool.submit(independent_worker().run, message()) for _ in range(9)]
            assert [f.result(timeout=5)["status"] for f in others] == ["duplicate"] * 9
            assert len(r.calls) == 1  # Only the first feed is in flight.
        finally:
            release.set()
        assert first.result(timeout=5)["status"] == "complete"
    assert peak[0] == 1 and len(r.calls) == 2
    assert len(manifests(r)) == 2 and len(r.coordinator.receipts(SLOT)) == 2


def test_duplicate_shared_dispatchers_only_create_two_collectable_slots():
    class Queue:
        def __init__(self):
            self.entries, self.lock = [], threading.Lock()
        def send_message_batch(self, **kwargs):
            with self.lock:
                self.entries.extend(deepcopy(kwargs["Entries"]))
            return {"Successful": [{"Id": e["Id"]} for e in kwargs["Entries"]]}
    queue = Queue()
    def send(offset):
        return dispatch({"scheduled_time": iso(AT)}, config=CONFIG, queue=queue,
            clock=lambda: AT + timedelta(seconds=offset))
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(send, range(10)))
    assert all(result["enqueued"] == 2 for result in results)
    assert len(queue.entries) == 20  # No dispatcher-level deduplication claimed.
    messages = [json.loads(entry["MessageBody"]) for entry in queue.entries]
    assert {m["slot"] for m in messages} == {SLOT, SLOT + 30}
    r = rig()
    outcomes = []
    for m in sorted(messages, key=lambda m: m["due_utc"]):
        r.now[0] = datetime.fromisoformat(m["due_utc"].replace("Z", "+00:00"))
        outcomes.append(r.worker.run(m)["status"])
    assert outcomes.count("complete") == 2 and outcomes.count("duplicate") == 18
    assert len(r.calls) == 4 and len(manifests(r)) == 4


def test_distinct_slots_cannot_bypass_rate_gate_after_lease_released():
    r = rig()
    r.now[0] = AT + timedelta(seconds=29)
    initial = {**message(), "due_utc": iso(r.now[0])}
    assert r.worker.run(initial)["status"] == "complete"
    for second in range(30, 54):
        r.now[0] = AT + timedelta(seconds=second)
        candidate = {**message(30), "due_utc": iso(r.now[0])}
        assert r.worker.run(candidate)["status"] == "busy_or_rate_limited"
    assert len(r.calls) == 2
    r.now[0] = AT + timedelta(seconds=54)
    assert r.worker.run({**message(30), "due_utc": iso(r.now[0])})["status"] == "complete"
    assert len(r.calls) == 4


def test_throttled_backlog_is_stale_and_does_not_catch_up_when_pool_recovers():
    def fresh_response(request):
        name = "trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"
        feed = gtfs.FeedMessage.FromString(feed_bytes(name))
        feed.header.timestamp += 3000
        if name == "vehicle_positions":
            feed.entity[0].vehicle.timestamp += 3000
        else:
            feed.entity[0].trip_update.stop_time_update[0].departure.time += 3000
        return httpx.Response(200, content=feed.SerializeToString())
    r = rig(fresh_response)
    r.now[0] = AT + timedelta(seconds=3000)
    assert all(r.worker.run(message(offset))["status"] == "stale" for offset in range(0, 3000, 30))
    assert r.calls == [] and r.dynamo.calls == []
    assert r.worker.run(message(3000))["status"] == "complete"
    assert len(r.calls) == 2


def test_stop_during_inflight_request_prevents_next_feed_and_future_workers():
    def respond(request):
        # The already authorised first HTTP response may finish after stop.
        with r.dynamo.lock:
            r.dynamo.items["control"]["enabled"] = {"BOOL": False}
        return httpx.Response(200, content=feed_bytes("trip_updates"))
    r = rig(respond)
    assert r.worker.run(message())["status"] == "deadline_or_stopped"
    assert len(r.calls) == 1 and len(manifests(r)) == 1
    for offset in (30, 60):
        r.now[0] = AT + timedelta(seconds=offset)
        assert r.worker.run(message(offset))["status"] == "stopped"
    assert len(r.calls) == 1


def test_interrupted_claim_cannot_be_replayed_or_stolen_before_lease_expiry():
    r = rig()
    assert r.coordinator.acquire(SLOT, SLOT, "terminated-invocation") == "accepted"
    assert r.worker.run(message())["status"] == "duplicate"
    r.now[0] = AT + timedelta(seconds=30)
    assert r.worker.run(message(30))["status"] == "busy_or_rate_limited"
    assert r.calls == []
    r.now[0] = AT + timedelta(seconds=60)
    assert r.worker.run(message(60))["status"] == "complete"
    assert len(r.calls) == 2
    assert r.worker.run(message())["status"] == "stale"
    assert r.dynamo.items[f"slot#{SLOT}"]["state"] == s("started")
