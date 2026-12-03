"""Synthetic protobuf/HTTP/SQLite regressions. Never contact provider endpoints."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from google.transit import gtfs_realtime_pb2 as gtfs
import httpx
import httpx2
from pydantic import SecretStr
import pytest

from data_collection import collect
from data_collection.collector import collect_once, fetch_feed
from data_collection.config import CollectionError, CollectorConfig
from data_collection.corridor import CorridorMapping
from data_collection.decode import parse_feed
from data_collection.models import TripObservation
from data_collection.storage import SQLiteStore
from data_collection.synthetic import MAPPING, REFERENCE_TIME, feed_bytes


SECRET = "private-synthetic-gtfs-key"
CONFIG = CollectorConfig(key=SecretStr(SECRET))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Collector tests must never access live providers or environment credentials")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(collect, "load_dotenv", forbidden)


def message(feed="trip_updates"):
    value = gtfs.FeedMessage()
    value.ParseFromString(feed_bytes(feed))
    return value


def decoded(value=None, *, feed="trip_updates", mapping=MAPPING):
    return parse_feed((value or message(feed)).SerializeToString(), feed,
                      collected_at=REFERENCE_TIME, mapping=mapping)


def database_rows(store, table="trip_observations"):
    with closing(store.connect()) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


def capture(tmp_path, value=None, *, feed="trip_updates", store=None, config=CONFIG, handler=None):
    store = store or SQLiteStore(tmp_path / "capture.sqlite3")
    requests, waits = [], []

    def respond(request):
        requests.append(request)
        assert request.headers["KeyID"] == SECRET
        assert not request.url.query and request.url.scheme == "https"
        if handler is not None:
            return handler(request)
        return httpx.Response(200, content=(value or message(feed)).SerializeToString(),
                              headers={"Content-Type": "application/x-protobuf"})

    result, = collect_once(config, store, MAPPING, feeds=(feed,),
        transport=httpx.MockTransport(respond), clock=lambda: REFERENCE_TIME, sleep=waits.append)
    return result, store, requests, waits


def test_normal_capture_preserves_prediction_and_independent_reported_delay(tmp_path):
    result, store, requests, waits = capture(tmp_path)
    row, = database_rows(store)
    assert result.status == "success" and result.records_seen == result.records_retained == 1
    assert row["trip_id"] == "synthetic-trip-1" and row["stop_sequence"] == 4
    assert row["predicted_time_utc"] == "2026-12-01T00:02:00Z"
    assert row["scheduled_time_utc"] is None  # Never reverse-engineer it from delay.
    assert row["reported_delay_seconds"] == 30 and row["event_evidence"] == "prediction_or_status_only"
    assert result.quality.trip_updates == result.quality.stop_time_observations == 1
    assert result.quality.with_reported_delay == result.quality.with_usable_timestamps == 1
    assert row["record_schema_version"] == "2.0" and row["source_schema_version"] == "2.0"
    assert len(requests) == 1 and waits == [] and store.metadata() == [result]


@pytest.mark.parametrize("delay", [None, 0, -30, 120])
def test_missing_zero_negative_and_positive_delays_are_distinct(delay):
    value = message()
    event = value.entity[0].trip_update.stop_time_update[0].departure
    event.ClearField("delay")
    if delay is not None:
        event.delay = delay
    result = decoded(value)
    assert result.observations[0].reported_delay_seconds == delay
    assert result.quality.with_reported_delay == (delay is not None)
    assert result.observations[0].predicted_time_utc is not None


def test_trip_delay_is_not_propagated_into_unreported_stop_delay():
    value = message()
    value.entity[0].trip_update.delay = 90
    value.entity[0].trip_update.stop_time_update[0].departure.ClearField("delay")
    row, = decoded(value).observations
    assert row.trip_reported_delay_seconds == 90 and row.reported_delay_seconds is None


def test_both_arrival_and_departure_are_separate_predictions():
    value = message()
    stop = value.entity[0].trip_update.stop_time_update[0]
    stop.arrival.time = stop.departure.time - 60
    stop.arrival.delay = -30
    result = decoded(value)
    assert [row.observation_type for row in result.observations] == ["arrival", "departure"]
    assert [row.reported_delay_seconds for row in result.observations] == [-30, 30]
    assert all(row.event_evidence == "prediction_or_status_only" for row in result.observations)


def test_explicit_cancellation_is_kept_without_invented_events():
    value = message()
    value.entity[0].trip_update.trip.schedule_relationship = gtfs.TripDescriptor.CANCELED
    # Even supplied stop predictions do not override the explicit trip status.
    row, = decoded(value).observations
    assert row.schedule_relationship == "CANCELED" and row.observation_type == "trip_status"
    assert row.predicted_time_utc is row.reported_delay_seconds is None
    assert decoded(value).quality.explicit_cancellations == 1
    value.entity[0].trip_update.ClearField("stop_time_update")
    assert decoded(value).observations[0].schedule_relationship == "CANCELED"


def test_entity_deletion_and_feed_absence_are_not_cancellations():
    value = message()
    value.entity[0].is_deleted = True
    result = decoded(value)
    assert result.observations == () and result.quality.explicit_cancellations == 0
    assert result.quality.deleted_entities == 1
    value.ClearField("entity")
    assert decoded(value).observations == ()


@pytest.mark.parametrize("status,percentage", [(None, None), (gtfs.VehiclePosition.EMPTY, None),
    (gtfs.VehiclePosition.MANY_SEATS_AVAILABLE, None), (None, 0), (None, 125),
    (gtfs.VehiclePosition.STANDING_ROOM_ONLY, 80)])
def test_vehicle_occupancy_presence_is_not_filled_or_clamped(status, percentage):
    value = message("vehicle_positions")
    vehicle = value.entity[0].vehicle
    if status is not None:
        vehicle.occupancy_status = status
    if percentage is not None:
        vehicle.occupancy_percentage = percentage
    result = decoded(value, feed="vehicle_positions")
    row, = result.observations
    assert row.occupancy_status == (gtfs.VehiclePosition.OccupancyStatus.Name(status) if status is not None else None)
    assert row.occupancy_percentage == percentage
    assert row.vehicle_observation_time_utc == REFERENCE_TIME - timedelta(seconds=5)
    assert result.quality.with_occupancy_status == (status is not None)
    assert result.quality.with_occupancy_percentage == (percentage is not None)


@pytest.mark.parametrize("timestamp,age,freshness", [(0, 0, "fresh"), (-301, 301, "stale"), (61, -61, "future"), (None, None, "unknown")])
def test_feed_freshness_is_independent_of_collection_clock(tmp_path, timestamp, age, freshness):
    value = message()
    if timestamp is None:
        value.header.ClearField("timestamp")
    else:
        value.header.timestamp += timestamp
    result, store, _, _ = capture(tmp_path, value)
    assert result.feed_age_seconds == age and result.freshness == freshness
    assert result.status == ("success" if freshness == "fresh" else "partial")
    assert len(database_rows(store)) == 1


@pytest.mark.parametrize("missing_feed_time", [False, True])
def test_duplicate_collections_keep_run_history_but_not_duplicate_rows(tmp_path, missing_feed_time):
    value = message()
    if missing_feed_time:
        value.header.ClearField("timestamp")
    first, store, _, _ = capture(tmp_path, value)
    second, _, _, _ = capture(tmp_path, value, store=store)
    assert first.collection_id != second.collection_id
    assert first.records_retained == 1 and second.records_retained == 0
    assert second.records_selected == second.duplicate_observations == 1
    assert len(store.metadata()) == 2 and len(database_rows(store)) == 1


def test_same_trip_at_different_source_times_and_same_time_revisions_survive(tmp_path):
    first, store, _, _ = capture(tmp_path)
    value = message()
    value.header.timestamp += 60
    second, _, _, _ = capture(tmp_path, value, store=store)
    value.entity[0].trip_update.stop_time_update[0].departure.delay = 90
    third, _, _, _ = capture(tmp_path, value, store=store)
    assert first.records_retained == second.records_retained == third.records_retained == 1
    assert len(database_rows(store)) == 3


def test_duplicate_entities_in_a_feed_are_measured(tmp_path):
    value = message()
    value.entity.add().CopyFrom(value.entity[0])
    result, store, _, _ = capture(tmp_path, value)
    assert result.records_seen == result.records_selected == 2
    assert result.records_retained == result.duplicate_observations == 1
    assert result.quality.feed_entities == result.quality.trip_updates == 2


@pytest.mark.parametrize("utc,local,service_date", [
    ("2026-11-30T13:30:00+00:00", "2026-12-01T00:30:00+11:00", "20261130"),
    ("2026-04-04T15:30:00+00:00", "2026-04-05T02:30:00+11:00", "20260404"),
    ("2026-04-04T16:30:00+00:00", "2026-04-05T02:30:00+10:00", "20260404"),
    ("2026-10-03T16:30:00+00:00", "2026-10-04T03:30:00+11:00", "20261003"),
])
def test_service_date_is_preserved_across_midnight_and_dst(utc, local, service_date):
    value = message()
    value.entity[0].trip_update.trip.start_date = service_date
    value.entity[0].trip_update.stop_time_update[0].departure.time = int(datetime.fromisoformat(utc).timestamp())
    row, = decoded(value).observations
    assert row.predicted_time_utc.astimezone(ZoneInfo("Australia/Melbourne")).isoformat() == local
    assert row.service_date.strftime("%Y%m%d") == service_date and row.trip_start_time == "25:00:00"


def test_missing_identity_and_timing_fields_stay_null_and_are_measured():
    value = message()
    update = value.entity[0].trip_update
    update.trip.ClearField("trip_id")
    update.trip.ClearField("start_date")
    update.trip.ClearField("schedule_relationship")
    update.stop_time_update[0].departure.Clear()
    result = decoded(value)
    row, = result.observations
    assert row.trip_id is row.service_date is row.schedule_relationship is None
    assert row.predicted_time_utc is row.reported_delay_seconds is None
    assert result.quality.missing_trip_identifiers == 1 and result.quality.with_usable_timestamps == 0


def test_full_feed_coverage_is_counted_before_corridor_filtering():
    value = message()
    other = value.entity.add()
    other.CopyFrom(value.entity[0])
    other.id = "outside-pilot"
    other.trip_update.trip.route_id = "unrelated-gtfs-route"
    missing = value.entity.add()
    missing.CopyFrom(value.entity[0])
    missing.id = "missing-route"
    missing.trip_update.trip.ClearField("route_id")
    result = decoded(value)
    assert result.records_seen == result.quality.trip_updates == 3 and len(result.observations) == 1
    assert result.quality.outside_corridor == result.quality.unmapped_route == result.quality.missing_route_identifiers == 1


def test_local_static_trip_mapping_resolves_missing_routes_and_rejects_conflicts(tmp_path):
    path, trips = tmp_path / "mapping.json", tmp_path / "trips.txt"
    path.write_text(MAPPING.model_dump_json(), encoding="utf-8")
    trips.write_text("trip_id,route_id\nsynthetic-trip-1,synthetic-belgrave\noutside,other-route\n", encoding="utf-8")
    mapping = CorridorMapping.from_file(path, trips_path=trips)
    value = message()
    value.entity[0].trip_update.trip.ClearField("route_id")
    assert decoded(value, mapping=mapping).observations[0].route_id == "synthetic-belgrave"
    assert "outside" not in mapping.trip_routes
    value.entity[0].trip_update.trip.route_id = "synthetic-lilydale"
    result = decoded(value, mapping=mapping)
    assert result.observations == () and result.quality.validation_failures == 1


@pytest.mark.parametrize("case,category", [(b"not protobuf", "malformed_protobuf"), (b"", "malformed_protobuf")])
def test_malformed_protobuf_is_a_controlled_error(case, category):
    with pytest.raises(CollectionError) as error:
        parse_feed(case, "trip_updates", collected_at=REFERENCE_TIME, mapping=MAPPING)
    assert error.value.category == category


@pytest.mark.parametrize("change,category", [("schema", "unsupported_schema"), ("incrementality", "unsupported_incrementality"),
                                          ("static_version", "static_version_mismatch")])
def test_feed_contract_mismatches_fail_closed(change, category):
    value, mapping = message(), MAPPING
    if change == "schema":
        value.header.gtfs_realtime_version = "9.0"
    elif change == "incrementality":
        value.header.incrementality = gtfs.FeedHeader.DIFFERENTIAL
    else:
        value.header.feed_version = "different-static-version"
        mapping = MAPPING.model_copy(update={"gtfs_feed_version": "reviewed-static-version"})
    with pytest.raises(CollectionError) as error:
        decoded(value, mapping=mapping)
    assert error.value.category == category


@pytest.mark.parametrize("status,category,attempts", [(401, "authentication", 1), (403, "authentication", 1),
    (500, "provider_error", 3), (503, "provider_error", 3), (429, "rate_limited", 3), (404, "http_error", 1), (302, "http_error", 1)])
def test_http_failures_are_bounded_and_do_not_become_empty_success(tmp_path, status, category, attempts):
    result, store, requests, waits = capture(tmp_path, handler=lambda request: httpx.Response(status,
        json={"error": SECRET}, headers={"Location": "https://different.example/"}))
    assert result.status == "failed" and result.error_category == category
    assert len(requests) == result.http_attempts == attempts and len(waits) == attempts - 1
    assert database_rows(store) == [] and SECRET not in result.model_dump_json()


@pytest.mark.parametrize("header,attempts", [("0", 3), ("5", 3), ("60", 1), ("tomorrow", 1),
    ("Tue, 01 Dec 2026 12:00:00 GMT", 1), ("999999999999999999999", 1)])
def test_retry_after_never_causes_an_unbounded_or_premature_wait(tmp_path, header, attempts):
    result, _, requests, waits = capture(tmp_path, handler=lambda request: httpx.Response(429, headers={"Retry-After": header}))
    assert result.error_category == "rate_limited" and len(requests) == attempts
    assert all(0 <= wait <= 5 for wait in waits)


@pytest.mark.parametrize("kind", ["timeout", "connection"])
def test_transport_failures_retry_with_bounded_backoff(tmp_path, kind):
    def handler(request):
        error = httpx.ReadTimeout if kind == "timeout" else httpx.ConnectError
        raise error(SECRET, request=request)
    result, _, requests, waits = capture(tmp_path, handler=handler)
    assert result.error_category == kind and len(requests) == 3 and waits == [0.5, 1.0]


def test_transient_failure_recovers_without_duplicate_writes(tmp_path):
    attempts = []
    def handler(request):
        attempts.append(1)
        return httpx.Response(503) if len(attempts) == 1 else httpx.Response(200, content=feed_bytes("trip_updates"))
    result, store, _, waits = capture(tmp_path, handler=handler)
    assert result.status == "success" and result.http_attempts == 2 and waits == [0.5]
    assert len(database_rows(store)) == 1


def test_failure_of_one_feed_does_not_hide_the_other(tmp_path):
    transport = httpx.MockTransport(lambda request: httpx.Response(401) if request.url.path.endswith("trip-updates")
        else httpx.Response(200, content=feed_bytes("vehicle_positions")))
    results = collect_once(CONFIG, SQLiteStore(tmp_path / "both.sqlite3"), MAPPING,
                           transport=transport, clock=lambda: REFERENCE_TIME)
    assert [row.status for row in results] == ["failed", "success"]
    assert results[0].collection_id == results[1].collection_id


def test_content_type_and_size_limits_precede_protobuf_processing():
    for response, config, category in [
        (httpx.Response(200, content=b"<html/>", headers={"Content-Type": "text/html"}), CONFIG, "content_type"),
        (httpx.Response(200, content=b"oversized"), replace(CONFIG, max_bytes=4), "payload_too_large"),
    ]:
        with pytest.raises(CollectionError) as error:
            fetch_feed(config, "trip_updates", transport=httpx.MockTransport(lambda request: response))
        assert error.value.category == category


def test_failure_and_interrupted_transaction_can_resume_safely(tmp_path, monkeypatch):
    store = SQLiteStore(tmp_path / "resume.sqlite3")
    original = store._metadata
    def interrupted(connection, metadata):
        if metadata.status != "started":
            raise KeyboardInterrupt
        return original(connection, metadata)
    monkeypatch.setattr(store, "_metadata", interrupted)
    with pytest.raises(KeyboardInterrupt):
        capture(tmp_path, store=store)
    assert database_rows(store) == [] and store.metadata()[0].status == "started"
    monkeypatch.setattr(store, "_metadata", original)
    recovered, _, _, _ = capture(tmp_path, store=store)
    assert recovered.status == "success" and len(database_rows(store)) == 1
    assert len(store.metadata()) == 2


def test_no_credentials_urls_or_raw_errors_in_logs_metadata_or_database(tmp_path, caplog):
    with caplog.at_level("DEBUG"):
        result, store, _, _ = capture(tmp_path, handler=lambda request: httpx.Response(403,
            content=(SECRET + " sensitive SDK message").encode()))
    with closing(store.connect()) as connection:
        dump = "\n".join(connection.iterdump())
    output = caplog.text + result.model_dump_json() + repr(CONFIG) + dump
    assert SECRET not in output and "sensitive SDK message" not in output
    assert CONFIG.trip_updates_url not in caplog.text and "KeyID" not in caplog.text


@pytest.mark.parametrize("url", ["http://example.com/feed", "https://name:password@example.com/feed",
    "https://example.com/feed?key=private", "https://example.com/feed#private", "not a URL"])
def test_unsafe_feed_urls_are_rejected_without_echoing_them(url):
    with pytest.raises(CollectionError) as error:
        replace(CONFIG, trip_updates_url=url)
    assert error.value.category == "configuration" and url not in str(error.value)


def test_missing_credentials_never_use_the_legacy_ptv_key(monkeypatch):
    monkeypatch.delenv("GTFS_RT_KEY", raising=False)
    monkeypatch.setenv("PTV_API_KEY", SECRET)
    with pytest.raises(CollectionError, match="configuration"):
        CollectorConfig.from_env()


def test_default_and_dry_run_cli_are_offline_and_idempotent(tmp_path, capsys):
    database = tmp_path / "dry.sqlite3"
    for flags in ([], ["--dry-run"]):
        assert collect.main([*flags, "--db", str(database)]) == 0
    assert len(database_rows(SQLiteStore(database))) == 1
    output = capsys.readouterr().out
    assert '"synthetic": true' in output and SECRET not in output


def test_live_cli_requires_deliberate_flag_mapping_and_credentials(tmp_path, monkeypatch, capsys):
    from_env, fetch = Mock(), Mock()
    monkeypatch.setattr(CollectorConfig, "from_env", from_env)
    monkeypatch.setattr(collect, "collect_once", fetch)
    assert collect.main(["--live-probe", "--db", str(tmp_path / "never.sqlite3")]) == 1
    from_env.assert_not_called()
    fetch.assert_not_called()
    assert '"error_category": "configuration"' in capsys.readouterr().out
    assert not (tmp_path / "never.sqlite3").exists()


def test_collector_import_has_no_openai_agent_or_streamlit_dependency():
    code = ("import sys; import data_collection.collect; "
            "assert not {'openai', 'agent', 'streamlit', 'ptv'}.intersection(sys.modules)")
    result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_missing_vehicle_measurement_time_is_not_filled_from_feed_timestamp():
    value = message("vehicle_positions")
    value.entity[0].vehicle.ClearField("timestamp")
    row, = decoded(value, feed="vehicle_positions").observations
    assert row.vehicle_observation_time_utc is None and row.feed_timestamp_utc is not None


def test_explicit_source_schedule_is_preserved_without_inference():
    value = message()
    update = value.entity[0].trip_update
    update.trip.schedule_relationship = gtfs.TripDescriptor.REPLACEMENT
    update.stop_time_update[0].departure.scheduled_time = int(REFERENCE_TIME.timestamp()) + 60
    row, = decoded(value).observations
    assert row.scheduled_time_utc == REFERENCE_TIME + timedelta(seconds=60)
    assert row.predicted_time_utc == REFERENCE_TIME + timedelta(seconds=120)
    assert row.reported_delay_seconds == 30  # Preserve independently, not recomputed.


@pytest.mark.parametrize("invalid", ["missing_stop", "invalid_date", "contradictory_no_data", "invalid_timestamp"])
def test_invalid_fields_preserve_full_coverage_counts_and_do_not_destroy_other_entities(tmp_path, invalid):
    value = message()
    other = value.entity.add()
    other.CopyFrom(value.entity[0])
    other.id = "invalid-entity"
    update = other.trip_update
    if invalid == "missing_stop":
        update.stop_time_update[0].ClearField("stop_id")
        update.stop_time_update[0].ClearField("stop_sequence")
    elif invalid == "invalid_date":
        update.trip.start_date = "not-a-service-date"
    elif invalid == "contradictory_no_data":
        update.stop_time_update[0].schedule_relationship = gtfs.TripUpdate.StopTimeUpdate.NO_DATA
    else:
        update.stop_time_update[0].departure.time = 2**62
    result, store, _, _ = capture(tmp_path, value)
    assert result.status == "partial" and result.validation_failures == 1
    assert result.records_seen == result.quality.trip_updates == result.quality.stop_time_observations == 2
    assert result.records_retained == 1 and len(database_rows(store)) == 1
    assert result.quality.with_reported_delay == 2


def test_slow_stream_hits_total_deadline_without_real_waits():
    times = iter([0, 0, 61])
    with pytest.raises(CollectionError) as error:
        fetch_feed(CONFIG, "trip_updates", monotonic=lambda: next(times),
                   transport=httpx.MockTransport(lambda request: httpx.Response(200, content=feed_bytes("trip_updates"))))
    assert error.value.category == "timeout" and error.value.attempts == 1


@pytest.mark.parametrize("changes", [{"max_retries": 3}, {"timeout_seconds": 0}, {"timeout_seconds": "10"},
    {"max_bytes": 0}, {"max_bytes": True}, {"stale_after_seconds": 0}, {"key": SecretStr("key\r\nInjected: bad")}])
def test_config_limits_fail_with_a_safe_category(changes):
    with pytest.raises(CollectionError, match="configuration"):
        replace(CONFIG, **changes)


def test_naive_collection_clock_fails_before_http(tmp_path):
    handler = Mock()
    with pytest.raises(CollectionError, match="configuration"):
        collect_once(CONFIG, SQLiteStore(tmp_path / "naive.sqlite3"), MAPPING,
                     clock=lambda: datetime(2026, 12, 1), transport=httpx.MockTransport(handler))
    handler.assert_not_called()


def test_future_database_schema_is_not_silently_rewritten(tmp_path):
    path = tmp_path / "future.sqlite3"
    store = SQLiteStore(path)
    with closing(store.connect()) as connection, connection:
        connection.execute("UPDATE schema_info SET version=99")
    with pytest.raises(sqlite3.DatabaseError):
        SQLiteStore(path)
    with closing(store.connect()) as connection:
        assert connection.execute("SELECT version FROM schema_info").fetchone()[0] == 99


def test_explicit_live_cli_uses_only_mocked_collection_and_never_echoes_the_key(tmp_path, monkeypatch, capsys):
    path = tmp_path / "pilot.json"
    path.write_text(MAPPING.model_dump_json(), encoding="utf-8")
    load, capture_mock = Mock(return_value=False), Mock(return_value=())
    monkeypatch.setattr(collect, "load_dotenv", load)
    monkeypatch.setattr(collect, "collect_once", capture_mock)
    monkeypatch.setenv("GTFS_RT_KEY", SECRET)
    for key in ("GTFS_RT_TRIP_UPDATES_URL", "GTFS_RT_VEHICLE_POSITIONS_URL"):
        monkeypatch.delenv(key, raising=False)
    assert collect.main(["--live-probe", "--mapping", str(path), "--db", str(tmp_path / "live.sqlite3"),
                         "--feed", "vehicle_positions"]) == 0
    load.assert_called_once_with(override=False)
    args, options = capture_mock.call_args
    assert args[0].key.get_secret_value() == SECRET and args[2] == MAPPING
    assert options["transport"] is None and options["feeds"] == ("vehicle_positions",)
    assert SECRET not in capsys.readouterr().out
