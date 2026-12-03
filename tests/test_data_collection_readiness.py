"""Readiness regressions: synthetic protobufs, isolated SQLite and virtual time only."""

from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import socket
import sqlite3
from unittest.mock import Mock

from google.transit import gtfs_realtime_pb2 as gtfs
import httpx
from pydantic import SecretStr
import pytest

from data_collection import experiment
from data_collection.collector import collect_once
from data_collection.config import CollectionError, CollectorConfig
from data_collection.decode import parse_feed
from data_collection.models import CollectionMetadata
from data_collection.raw_snapshots import RawSnapshotStore, RetentionPolicy
from data_collection.service_time import service_time_utc
from data_collection.storage import SQLiteStore, measurement_key
from data_collection.synthetic import MAPPING, REFERENCE_TIME, feed_bytes


KEY = "synthetic-private-key-21a2"
CONFIG = CollectorConfig(key=SecretStr(KEY))


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Readiness tests must never use a live provider or real credentials")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(experiment, "load_dotenv", forbidden)


def message(feed="vehicle_positions"):
    return gtfs.FeedMessage.FromString(feed_bytes(feed))


def parse(value, feed="vehicle_positions", **options):
    return parse_feed(value.SerializeToString(), feed, collected_at=REFERENCE_TIME, mapping=MAPPING, **options)


def rows(store, table):
    with closing(store.connect()) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


def capture(tmp_path, value=None, *, feed="vehicle_positions", store=None, raw=None, at=REFERENCE_TIME, config=CONFIG, handler=None):
    store = store or SQLiteStore(tmp_path / "test.sqlite3")
    value = value or message(feed)
    calls = []
    def respond(request):
        calls.append(request.url.path)
        return handler(request) if handler else httpx.Response(200, content=value.SerializeToString())
    result, = collect_once(config, store, MAPPING, feeds=(feed,), transport=httpx.MockTransport(respond),
                          raw_store=raw, clock=lambda: at, sleep=lambda _: pytest.fail("Unexpected retry"))
    return result, store, calls


def test_vehicle_preserves_positions_identifiers_status_and_all_clocks(tmp_path):
    value = message()
    vehicle = value.entity[0].vehicle
    vehicle.position.latitude, vehicle.position.longitude = -37.8, 145.1
    vehicle.position.bearing, vehicle.position.speed, vehicle.position.odometer = 180, 12.5, 1234
    vehicle.trip.direction_id, vehicle.trip.start_time = 0, "25:00:00"
    vehicle.trip.schedule_relationship = gtfs.TripDescriptor.ADDED
    vehicle.current_stop_sequence, vehicle.stop_id = 0, "stop-actual"
    vehicle.current_status = gtfs.VehiclePosition.STOPPED_AT
    vehicle.vehicle.id = "public-vehicle-1"
    result, store, _ = capture(tmp_path, value)
    row, = rows(store, "vehicle_observations")
    assert row["record_schema_version"] == "2.0"
    assert row["latitude"] == pytest.approx(-37.8) and row["longitude"] == pytest.approx(145.1)
    assert (row["bearing"], row["speed"], row["odometer"]) == (180, 12.5, 1234)
    assert row["direction_id"] == row["stop_sequence"] == 0
    assert row["stop_id"] == "stop-actual" and row["current_status"] == "STOPPED_AT"
    assert row["vehicle_id"] == "public-vehicle-1" and row["trip_id"] == "synthetic-trip-1"
    assert row["service_date"] == "2026-11-30" and row["trip_start_time"] == "25:00:00"
    assert row["collected_at_utc"] == row["feed_timestamp_utc"] == "2026-12-01T00:00:00Z"
    assert row["vehicle_observation_time_utc"] == "2026-11-30T23:59:55Z"
    assert row["schedule_relationship"] == "ADDED" and row["matching_status"] == "explicit_added"
    assert result.quality.pilot_added_services == 1


@pytest.mark.parametrize("field", ["latitude", "longitude", "bearing", "speed", "odometer"])
@pytest.mark.parametrize("supplied", [False, True])
def test_absent_and_legitimate_zero_position_fields(field, supplied):
    value = message()
    if supplied:
        value.entity[0].vehicle.position.latitude = 0
        value.entity[0].vehicle.position.longitude = 0
        setattr(value.entity[0].vehicle.position, field, 0)
    row, = parse(value).observations
    assert getattr(row, field) == (0 if supplied else None)


@pytest.mark.parametrize("field,value", [("latitude", 91), ("latitude", -91), ("longitude", 181),
    ("longitude", -181), ("speed", -1), ("odometer", -1),
    ("latitude", float("nan")), ("longitude", float("inf"))])
def test_invalid_position_is_counted_not_retained(field, value):
    feed = message()
    feed.entity[0].vehicle.position.latitude, feed.entity[0].vehicle.position.longitude = 0, 0
    setattr(feed.entity[0].vehicle.position, field, value)
    parsed = parse(feed)
    assert parsed.observations == () and parsed.quality.validation_failures == 1


@pytest.mark.parametrize("bearing", [-85.5, -1, 360, float("nan")])
def test_bad_optional_bearing_preserves_gps_and_flags_source_value(bearing):
    value = message()
    value.entity[0].vehicle.position.latitude, value.entity[0].vehicle.position.longitude = -37.8, 145
    value.entity[0].vehicle.position.bearing = bearing
    parsed = parse(value)
    row, = parsed.observations
    assert row.bearing is None and row.latitude == pytest.approx(-37.8)
    assert row.reported_bearing == (None if bearing != bearing else bearing)
    assert row.vehicle_field_issues == ("bearing_out_of_range",)
    assert parsed.quality.invalid_optional_vehicle_fields == 1


def test_carriage_occupancy_is_preserved_without_filling_aggregate(tmp_path):
    value = message()
    vehicle = value.entity[0].vehicle
    vehicle.multi_carriage_details.add(id="carriage-1", carriage_sequence=0, occupancy_status=gtfs.VehiclePosition.EMPTY, occupancy_percentage=0)
    vehicle.multi_carriage_details.add(id="carriage-2", carriage_sequence=1, occupancy_percentage=-1)
    _, store, _ = capture(tmp_path, value)
    row, = rows(store, "vehicle_observations")
    carriages = json.loads(row["carriage_occupancy"])
    assert carriages[0]["occupancy_status"] == "EMPTY" and carriages[0]["occupancy_percentage"] == 0
    assert carriages[1]["occupancy_percentage"] == -1 and carriages[1]["occupancy_status"] is None
    assert row["occupancy_status"] is row["occupancy_percentage"] is None


def legacy_database(path):
    # Independent representation of the shipped v1 columns. No v2 migration helper is used.
    shared = "record_schema_version collected_at_utc feed_timestamp_utc source_name source_schema_version entity_id trip_id service_date trip_start_time route_id static_feed_id".split()
    vehicle = shared + "observation_type vehicle_id vehicle_observation_time_utc occupancy_status occupancy_percentage".split()
    trip = shared + "observation_type stop_id stop_sequence scheduled_time_utc predicted_time_utc reported_delay_seconds trip_reported_delay_seconds prediction_uncertainty_seconds trip_observation_time_utc schedule_relationship stop_schedule_relationship event_evidence".split()
    metadata = "record_schema_version collection_id collection_started_utc collection_finished_utc feed_name feed_timestamp_utc feed_age_seconds freshness status records_seen records_selected records_retained duplicate_observations validation_failures error_category http_attempts payload_sha256 payload_bytes source_schema_version static_feed_id mapping_sha256 quality".split()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE schema_info (version INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO schema_info VALUES (1)")
        for table, columns in (("vehicle_observations", vehicle), ("trip_observations", trip), ("collections", metadata)):
            prefix = "observation_key TEXT PRIMARY KEY," if table != "collections" else ""
            suffix = ",PRIMARY KEY(collection_id,feed_name)" if table == "collections" else ""
            db.execute(f"CREATE TABLE {table} ({prefix}{','.join(name + ' TEXT' for name in columns)}{suffix})")
        old = dict(record_schema_version="1.0", collected_at_utc="2026-12-01T00:00:00Z", feed_timestamp_utc="2026-12-01T00:00:00Z",
            source_name="vehicle_positions", source_schema_version="2.0", entity_id="old-entity", trip_id="old-trip",
            service_date="2026-11-30", trip_start_time="25:00:00", route_id="synthetic-belgrave", static_feed_id="old-static",
            observation_type="vehicle_occupancy", vehicle_id="old-vehicle", vehicle_observation_time_utc="2026-11-30T23:59:55Z",
            occupancy_status="EMPTY", occupancy_percentage=0)
        db.execute(f"INSERT INTO vehicle_observations (observation_key,{','.join(old)}) VALUES ({','.join('?' for _ in range(len(old)+1))})", ["legacy-key", *old.values()])
        meta = CollectionMetadata(record_schema_version="1.0", collection_id="a"*32, feed_name="vehicle_positions", collection_started_utc=REFERENCE_TIME).model_dump(mode="json")
        meta = {name: value for name, value in meta.items() if name in metadata}
        meta["quality"] = json.dumps({"record_schema_version": "1.0", "feed_entities": 1})
        db.execute(f"INSERT INTO collections ({','.join(meta)}) VALUES ({','.join('?' for _ in meta)})", list(meta.values()))
    return old


def test_v1_migration_backs_up_and_preserves_all_original_facts(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    old = legacy_database(path)
    store = SQLiteStore(path)
    assert store.migration_backup.is_file()
    with closing(sqlite3.connect(store.migration_backup)) as backup:
        assert backup.execute("SELECT version FROM schema_info").fetchone()[0] == 1
        assert "latitude" not in {row[1] for row in backup.execute("PRAGMA table_info(vehicle_observations)")}
    row, = rows(store, "vehicle_observations")
    for field, value in old.items():
        assert str(row[field]) == str(value)
    assert row["latitude"] is row["longitude"] is row["direction_id"] is None
    assert len(rows(store, "measurements")) == 1 and rows(store, "collection_observations") == []
    assert store.metadata()[0].record_schema_version == "1.0" and store.metadata()[0].collector_version is None
    assert SQLiteStore(path).migration_backup is None  # Reopening v2 is idempotent.
    assert capture(tmp_path, store=store)[0].records_retained == 1


def test_migration_failure_rolls_back_schema_and_preserves_backup(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    legacy_database(path)
    monkeypatch.setattr(SQLiteStore, "_measurement", Mock(side_effect=RuntimeError("synthetic failure")))
    with pytest.raises(RuntimeError):
        SQLiteStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT version FROM schema_info").fetchone()[0] == 1
        assert "latitude" not in {row[1] for row in db.execute("PRAGMA table_info(vehicle_observations)")}
        assert db.execute("SELECT COUNT(*) FROM vehicle_observations").fetchone()[0] == 1
    assert len(list(tmp_path.glob("*.pre_v2_*.sqlite3"))) == 1


@pytest.mark.parametrize("compression", ["gzip", "none"])
def test_raw_full_network_lossless_objects_and_distinct_capture_manifests(tmp_path, compression):
    raw = RawSnapshotStore(tmp_path / "archive", RetentionPolicy(compression=compression))
    value = message()
    other = value.entity.add()
    other.CopyFrom(value.entity[0])
    other.id, other.vehicle.trip.route_id = "outside-pilot", "other-route"
    first, store, _ = capture(tmp_path, value, raw=raw)
    second, _, _ = capture(tmp_path, value, store=store, raw=raw)
    assert first.raw_snapshot_path == second.raw_snapshot_path
    assert first.capture_manifest_path != second.capture_manifest_path
    assert raw.read(first.raw_snapshot_path) == value.SerializeToString()
    manifest = json.loads((raw.root / first.capture_manifest_path).read_text())
    assert manifest["quality"]["feed_entities"] == 2 and manifest["records_selected"] == 1
    assert manifest["payload_sha256"] == sha256(value.SerializeToString()).hexdigest()
    assert manifest["collector_version"] == "21A.4" and manifest["static_feed_id"] == MAPPING.static_feed_id
    assert manifest["captured_at_utc"] and manifest["collection_finished_utc"]
    assert "records_retained" not in manifest and "duplicate_observations" not in manifest
    assert "pilot_measurements_seen_before" not in manifest["quality"]
    assert len(list((raw.root / "raw").rglob("*.pb*"))) == 1
    assert len(rows(store, "collection_observations")) == 2


@pytest.mark.parametrize("status,body,category", [(401, b"sensitive error", "authentication"),
    (200, b"not protobuf", "malformed_protobuf"), (200, KEY.encode(), "unsafe_payload")])
def test_failure_manifests_never_archive_error_or_malformed_bodies(tmp_path, status, body, category, caplog):
    raw = RawSnapshotStore(tmp_path / "archive")
    result, store, _ = capture(tmp_path, raw=raw, handler=lambda _: httpx.Response(status, content=body), config=replace(CONFIG, max_retries=0))
    assert result.status == "failed" and result.error_category == category
    assert result.raw_snapshot_path is None and not (raw.root / "raw").exists()
    manifest = (raw.root / result.capture_manifest_path).read_text()
    assert KEY not in manifest + caplog.text and "sensitive error" not in manifest
    assert rows(store, "vehicle_observations") == []


@pytest.mark.parametrize("policy", [RetentionPolicy(max_bytes=1), RetentionPolicy(max_captures=1)])
def test_retention_limits_stop_writes_without_deleting_prior_data(tmp_path, policy):
    raw = RawSnapshotStore(tmp_path / "archive", policy)
    if policy.max_captures == 1:
        _, store, _ = capture(tmp_path, raw=raw)
        before = {str(p): p.read_bytes() for p in raw.root.rglob("*") if p.is_file()}
        result, _, _ = capture(tmp_path, raw=raw, store=store)
        assert before == {str(p): p.read_bytes() for p in raw.root.rglob("*") if p.is_file()}
    else:
        result, store, _ = capture(tmp_path, raw=raw)
    assert result.error_category == "retention_limit" and result.status == "failed"
    assert store.metadata()[-1].error_category == "retention_limit"


def test_age_retention_requires_owner_action_without_deletion(tmp_path):
    raw = RawSnapshotStore(tmp_path / "archive", RetentionPolicy(max_age_days=1))
    first, store, _ = capture(tmp_path, raw=raw)
    original = (raw.root / first.capture_manifest_path).read_bytes()
    later, _, _ = capture(tmp_path, raw=raw, store=store, at=REFERENCE_TIME + timedelta(days=2))
    assert later.error_category == "retention_limit"
    assert (raw.root / first.capture_manifest_path).read_bytes() == original


def test_archive_corruption_is_detected_and_manifest_is_not_overwritten(tmp_path):
    raw = RawSnapshotStore(tmp_path / "archive")
    first, store, _ = capture(tmp_path, raw=raw)
    (raw.root / first.raw_snapshot_path).write_bytes(b"corrupt")
    second, _, _ = capture(tmp_path, raw=raw, store=store)
    assert second.error_category == "storage" and second.status == "failed"
    with pytest.raises(CollectionError):
        raw.read("../outside.pb")


def test_valid_gzip_with_wrong_content_hash_is_rejected(tmp_path):
    import gzip
    raw = RawSnapshotStore(tmp_path / "archive")
    first, _, _ = capture(tmp_path, raw=raw)
    (raw.root / first.raw_snapshot_path).write_bytes(gzip.compress(b"changed but valid gzip"))
    with pytest.raises(CollectionError, match="storage"):
        raw.read(first.raw_snapshot_path)


def test_unique_capture_ids_per_feed_and_shared_collection_id(tmp_path):
    store = SQLiteStore(tmp_path / "both.sqlite3")
    results = collect_once(CONFIG, store, MAPPING, clock=lambda: REFERENCE_TIME,
        raw_store=RawSnapshotStore(tmp_path / "archive"),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=feed_bytes(
            "trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"))))
    assert results[0].collection_id == results[1].collection_id
    assert results[0].capture_id != results[1].capture_id
    assert results[0].capture_manifest_path != results[1].capture_manifest_path


@pytest.mark.parametrize("changes", [{"compression": "zip"}, {"max_bytes": 0}, {"max_captures": True},
    {"max_age_days": -1}, {"max_payload_bytes": 33*1024*1024}])
def test_invalid_retention_configuration_fails_closed(changes):
    with pytest.raises(CollectionError, match="configuration"):
        RetentionPolicy(**changes)


def test_measurement_epoch_zero_is_present_not_missing():
    value = message()
    value.entity[0].vehicle.timestamp = 0
    parsed = parse(value)
    assert parsed.observations[0].vehicle_observation_time_utc.year == 1970
    assert parsed.quality.vehicle_measurement_timestamps == parsed.quality.stale_vehicle_measurements == 1
    assert parsed.quality.missing_vehicle_measurement_timestamps == 0


@pytest.mark.parametrize("feed", ["trip_updates", "vehicle_positions"])
def test_invalid_measurement_timestamp_is_not_counted_as_missing(feed):
    value = message(feed)
    update = value.entity[0].trip_update if feed == "trip_updates" else value.entity[0].vehicle
    update.timestamp = 2**62
    parsed = parse(value, feed)
    prefix = "trip" if feed == "trip_updates" else "vehicle"
    assert getattr(parsed.quality, "invalid_" + prefix + "_measurement_timestamps") == 1
    assert getattr(parsed.quality, "missing_" + prefix + "_measurement_timestamps") == 0
    assert parsed.observations == () and parsed.quality.validation_failures == 1


def test_repeated_measurements_changed_predictions_and_new_measurements(tmp_path):
    first, store, _ = capture(tmp_path)
    identical, _, _ = capture(tmp_path, store=store, at=REFERENCE_TIME + timedelta(seconds=30))
    value = message()
    value.header.timestamp += 60
    newer_feed, _, _ = capture(tmp_path, value, store=store, at=REFERENCE_TIME + timedelta(seconds=60))
    assert identical.records_retained == 0 and newer_feed.records_retained == 1
    assert identical.quality.pilot_measurements_seen_before == newer_feed.quality.pilot_measurements_seen_before == 1
    assert len(rows(store, "measurements")) == 1
    value.entity[0].vehicle.timestamp += 60
    value.entity[0].vehicle.position.latitude, value.entity[0].vehicle.position.longitude = 1, 2
    changed, _, _ = capture(tmp_path, value, store=store, at=REFERENCE_TIME + timedelta(seconds=60))
    assert changed.quality.pilot_measurements_seen_before == 0 and len(rows(store, "measurements")) == 2
    assert len(rows(store, "collections")) == len(rows(store, "collection_observations")) == 4
    assert min(row["first_available_utc"] for row in rows(store, "measurements")) == "2026-12-01T00:00:00Z"
    trip, _, _ = capture(tmp_path, feed="trip_updates", store=store)
    value = message("trip_updates")
    value.entity[0].trip_update.stop_time_update[0].departure.delay = 0
    revised, _, _ = capture(tmp_path, value, feed="trip_updates", store=store)
    assert trip.records_retained == revised.records_retained == 1 and revised.quality.pilot_measurements_seen_before == 0


def test_identity_never_crosses_static_snapshot_or_service_date():
    row, = parse(message()).observations
    assert measurement_key(row) != measurement_key(row.model_copy(update={"static_feed_id": "new-schedule"}))
    assert measurement_key(row) != measurement_key(row.model_copy(update={"service_date": date(2026, 12, 1)}))


@pytest.mark.parametrize("seconds,stale,future", [(0, 0, 0), (-91, 1, 0), (61, 0, 1), (None, 0, 0)])
@pytest.mark.parametrize("feed", ["trip_updates", "vehicle_positions"])
def test_measurement_freshness_independent_of_fresh_header(feed, seconds, stale, future):
    value = message(feed)
    update = value.entity[0].trip_update if feed == "trip_updates" else value.entity[0].vehicle
    update.ClearField("timestamp")
    if seconds is not None:
        update.timestamp = int(REFERENCE_TIME.timestamp()) + seconds
    quality = parse(value, feed).quality
    prefix = "trip" if feed == "trip_updates" else "vehicle"
    assert getattr(quality, "stale_" + prefix + "_measurements") == stale
    assert getattr(quality, "future_" + prefix + "_measurements") == future
    assert getattr(quality, "missing_" + prefix + "_measurement_timestamps") == (seconds is None)
    assert quality.measurement_age_max_seconds == (-seconds if seconds is not None else None)


def test_custom_thresholds_and_null_delays_are_recorded(tmp_path):
    value = message("trip_updates")
    value.entity[0].trip_update.timestamp = int(REFERENCE_TIME.timestamp()) - 95
    value.entity[0].trip_update.stop_time_update[0].departure.ClearField("delay")
    config = replace(CONFIG, measurement_stale_after_seconds=100, stale_after_seconds=240)
    result, _, _ = capture(tmp_path, value, feed="trip_updates", config=config)
    assert result.measurement_stale_after_seconds == 100 and result.feed_stale_after_seconds == 240
    assert result.quality.stale_trip_measurements == 0 and result.quality.missing_reported_delays == 1


@pytest.mark.parametrize("kind,expected", [("exact", "exact_static_trip_id"), ("added", "explicit_added"), ("other", "unmatched")])
def test_matching_cohorts_are_independent_of_scheduled_time_inference(kind, expected):
    value = message("trip_updates")
    mapping = MAPPING.model_copy(update={"trip_routes": {"synthetic-trip-1": "synthetic-belgrave"} if kind == "exact" else {}})
    if kind == "added":
        value.entity[0].trip_update.trip.schedule_relationship = gtfs.TripDescriptor.ADDED
    parsed = parse_feed(value.SerializeToString(), "trip_updates", collected_at=REFERENCE_TIME, mapping=mapping)
    row, = parsed.observations
    assert row.matching_status == expected and row.scheduled_time_utc is None
    assert parsed.quality.pilot_entities == 1
    assert parsed.quality.pilot_static_matches == (kind == "exact")
    assert parsed.quality.pilot_added_services == (kind == "added")
    assert parsed.quality.pilot_other_unmatched == (kind == "other")


def test_added_vehicle_association_requires_exact_current_cycle_instance(tmp_path):
    trip, vehicle = message("trip_updates"), message()
    trip.entity[0].trip_update.trip.schedule_relationship = gtfs.TripDescriptor.ADDED
    vehicle.entity[0].vehicle.trip.start_time = "25:00:00"
    def respond(request):
        value = trip if request.url.path.endswith("trip-updates") else vehicle
        return httpx.Response(200, content=value.SerializeToString())
    store = SQLiteStore(tmp_path / "both.sqlite3")
    results = collect_once(CONFIG, store, MAPPING, transport=httpx.MockTransport(respond), clock=lambda: REFERENCE_TIME)
    row, = rows(store, "vehicle_observations")
    assert row["schedule_relationship"] is None  # Original source stays absent.
    assert row["associated_trip_schedule_relationship"] == "ADDED" and row["matching_status"] == "explicit_added"
    assert results[1].quality.pilot_added_services == 1
    # A later independent capture must not silently inherit the old association.
    _, _, _ = capture(tmp_path, vehicle, store=store)
    assert rows(store, "vehicle_observations")[-1]["matching_status"] == "unmatched"


@pytest.mark.parametrize("day,text,expected", [
    (date(2026, 11, 30), "25:00:00", "2026-11-30T14:00:00+00:00"),
    (date(2026, 4, 5), "00:00:00", "2026-04-04T14:00:00+00:00"),
    (date(2026, 10, 4), "00:00:00", "2026-10-03T13:00:00+00:00"),
    # Oct 3 noon = 02:00 UTC; minus 12h plus 27h30 = Oct 3 17:30 UTC.
    (date(2026, 10, 3), "27:30:00", "2026-10-03T17:30:00+00:00")])
def test_gtfs_elapsed_service_day_conversion_across_midnight_and_dst(day, text, expected):
    assert service_time_utc(day, text).isoformat() == expected


@pytest.mark.parametrize("text", ["24:60:00", "-1:00:00", "12:00", "garbage"])
def test_malformed_gtfs_service_time_is_not_guessed(text):
    with pytest.raises(ValueError):
        service_time_utc(date(2026, 12, 1), text)


def run_virtual(tmp_path, *, handler=None, cycles=60, config=CONFIG, policy=None):
    virtual = experiment.VirtualClock(REFERENCE_TIME)
    calls = []
    synthetic = experiment.synthetic_transport(virtual.now)
    def respond(request):
        calls.append((virtual.elapsed, request.url.path))
        return handler(request, virtual) if handler else synthetic.handle_request(request)
    report = experiment.run_experiment(config, MAPPING, tmp_path / "experiment", transport=httpx.MockTransport(respond),
        max_cycles=cycles, clock=virtual.now, monotonic=virtual.monotonic, sleep=virtual.sleep, policy=policy)
    return report, calls


def test_experiment_60_cycles_120_calls_and_aligned_subsampling(tmp_path):
    report, calls = run_virtual(tmp_path)
    assert report["cycles_completed"] == 60 and report["http_requests"] == len(calls) == 120
    assert [instant for instant, _ in calls][::2] == list(range(0, 1800, 30))
    sampling = report["comparison"]["sampling"]
    assert [sampling[key]["aligned_cycles"] for key in ("30", "60", "300")] == [60, 30, 6]
    assert sampling["30"]["unique_vehicle_measurements"] == sampling["60"]["unique_vehicle_measurements"] == 30
    assert sampling["300"]["unique_vehicle_measurements"] == 6
    assert sampling["30"]["gps_measurement_intervals_seconds"]["median"] == 60
    assert sampling["300"]["gps_measurement_intervals_seconds"]["median"] == 300
    assert sampling["30"]["prediction_changes"] == 29 and sampling["300"]["prediction_changes"] == 5
    assert sampling["30"]["repeated_measurement_links"] == 60
    assert report["storage_bytes_before_report"]["raw_objects"] > 0
    saved = json.loads((tmp_path / "experiment/report.json").read_text())
    assert saved == report and KEY not in json.dumps(report)


@pytest.mark.parametrize("status,expected_calls,reason", [(401, 1, "authentication"), (403, 1, "authentication"),
    (429, 1, "rate_limited"), (503, 6, "repeated_failures")])
def test_experiment_stops_early_without_retries(tmp_path, status, expected_calls, reason):
    report, calls = run_virtual(tmp_path, handler=lambda request, clock: httpx.Response(status, content=KEY.encode()))
    assert report["http_requests"] == len(calls) == expected_calls and report["termination_reason"] == reason


def test_experiment_critical_failure_on_second_feed_is_not_retried(tmp_path):
    report, calls = run_virtual(tmp_path, handler=lambda request, clock: httpx.Response(429)
        if request.url.path.endswith("vehicle-positions") else httpx.Response(200, content=feed_bytes("trip_updates")))
    assert report["termination_reason"] == "rate_limited" and len(calls) == 2


def test_experiment_missing_header_and_measurement_times_are_unknown(tmp_path):
    def respond(request, clock):
        feed = "trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"
        value = message(feed)
        value.header.ClearField("timestamp")
        update = value.entity[0].trip_update if feed == "trip_updates" else value.entity[0].vehicle
        update.ClearField("timestamp")
        return httpx.Response(200, content=value.SerializeToString())
    report, _ = run_virtual(tmp_path, handler=respond, cycles=2)
    sample = report["comparison"]["sampling"]["30"]
    assert sample["feeds"]["vehicle_positions"]["unique_feed_timestamps"] == 0
    assert sample["feeds"]["vehicle_positions"]["freshness_counts"]["unknown"] == 2
    assert sample["missing_vehicle_measurement_timestamps"] == 2
    assert sample["vehicle_measurement_age_seconds"]["median"] is None


def test_experiment_interrupt_has_completion_report_and_no_restart(tmp_path):
    report, calls = run_virtual(tmp_path, handler=lambda request, clock: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert report["termination_reason"] == "interrupted" and len(calls) == 1
    assert (tmp_path / "experiment/report.json").exists()
    assert SQLiteStore(tmp_path / "experiment/observations.sqlite3").metadata()[0].status == "started"


def test_experiment_slow_cycles_skip_slots_and_never_overlap(tmp_path):
    def respond(request, clock):
        clock.sleep(40)
        return httpx.Response(200, content=feed_bytes("trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"))
    report, calls = run_virtual(tmp_path, handler=respond)
    assert report["termination_reason"] == "duration_limit" and report["cycles_completed"] <= 20
    assert all(right[0] - left[0] >= 40 for left, right in zip(calls, calls[1:]))
    assert all(instant < 1800 for instant, _ in calls)


def test_experiment_raw_limits_stop_further_collection(tmp_path):
    report, calls = run_virtual(tmp_path, policy=RetentionPolicy(max_captures=1))
    assert report["termination_reason"] == "retention_limit" and len(calls) == 2


def test_experiment_request_budget_has_independent_hard_cap():
    requests = Mock(return_value=httpx.Response(200))
    inner = httpx.MockTransport(requests)
    budget = experiment.RequestBudget(inner)
    request = httpx.Request("GET", "https://synthetic.example/feed")
    for _ in range(120):
        budget.handle_request(request)
    with pytest.raises(CollectionError):
        budget.handle_request(request)
    assert budget.requests == requests.call_count == 120


def test_experiment_refuses_implicit_network_and_oversized_runs(tmp_path):
    with pytest.raises(CollectionError):
        experiment.run_experiment(CONFIG, MAPPING, tmp_path / "network")
    with pytest.raises(CollectionError):
        experiment.run_experiment(CONFIG, MAPPING, tmp_path / "too-many", transport=httpx.MockTransport(Mock()), max_cycles=61)
    assert not (tmp_path / "network").exists() and not (tmp_path / "too-many").exists()


def test_cli_default_never_loads_credentials_and_real_mode_requires_mapping(tmp_path, capsys):
    assert experiment.main(["--output", str(tmp_path / "offline"), "--cycles", "2"]) == 0
    assert '"live": false' in capsys.readouterr().out
    assert experiment.main(["--live-experiment", "--output", str(tmp_path / "not-created")]) == 1
    assert not (tmp_path / "not-created").exists()


def test_explicit_live_cli_path_is_testable_without_network(tmp_path, monkeypatch):
    path = tmp_path / "reviewed.json"
    path.write_text(MAPPING.model_dump_json())
    load, run = Mock(), Mock(return_value={"termination_reason": "cycle_limit"})
    monkeypatch.setattr(experiment, "load_dotenv", load)
    monkeypatch.setattr(experiment, "run_experiment", run)
    monkeypatch.setattr(CollectorConfig, "from_env", Mock(return_value=CONFIG))
    assert experiment.main(["--live-experiment", "--mapping", str(path), "--output", str(tmp_path / "live")]) == 0
    load.assert_called_once_with(override=False)
    assert run.call_args.kwargs["live"] is True
    assert run.call_args.kwargs["max_cycles"] == 60


def test_experiment_existing_output_is_never_overwritten(tmp_path):
    output = tmp_path / "old"
    output.mkdir()
    record = output / "saved.json"
    record.write_text("preserve")
    with pytest.raises(FileExistsError):
        experiment.run_experiment(CONFIG, MAPPING, output, transport=httpx.MockTransport(Mock()))
    assert record.read_text() == "preserve"
