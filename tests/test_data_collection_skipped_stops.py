"""Skipped status survives rejected timing. Synthetic/offline HTTP and SQLite only."""

from contextlib import closing
from datetime import timedelta
import json
import socket

from google.transit import gtfs_realtime_pb2 as gtfs
import httpx
from pydantic import SecretStr
import pytest

from data_collection.collector import collect_once
from data_collection.config import CollectorConfig
from data_collection.decode import parse_feed
from data_collection.raw_snapshots import RawSnapshotStore
from data_collection.models import Quality
from data_collection.storage import SQLiteStore, observation_key, measurement_key
from data_collection.synthetic import MAPPING, REFERENCE_TIME, feed_bytes


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Skipped-stop tests cannot use a live API")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def message():
    value = gtfs.FeedMessage.FromString(feed_bytes("trip_updates"))
    stop = value.entity[0].trip_update.stop_time_update[0]
    stop.ClearField("arrival")
    stop.ClearField("departure")
    stop.schedule_relationship = gtfs.TripUpdate.StopTimeUpdate.SKIPPED
    return value


def decode(value):
    return parse_feed(value.SerializeToString(), "trip_updates", collected_at=REFERENCE_TIME, mapping=MAPPING)


@pytest.mark.parametrize("kind", ["arrival", "departure", "both"])
@pytest.mark.parametrize("field,number", [("time", 2**62), ("time", int(REFERENCE_TIME.timestamp())+60),
    ("delay", 0), ("delay", -30), ("scheduled_time", 1), ("uncertainty", -1), ("empty", None)])
def test_skipped_status_preserved_when_timing_is_supplied(kind, field, number):
    value = message()
    stop = value.entity[0].trip_update.stop_time_update[0]
    names = ("arrival", "departure") if kind == "both" else (kind,)
    for name in names:
        event = getattr(stop, name)
        event.SetInParent()
        if field != "empty":
            setattr(event, field, number)
    result = decode(value)
    row, = result.observations
    assert row.observation_type == "stop_status" and row.stop_schedule_relationship == "SKIPPED"
    assert row.schedule_relationship == "SCHEDULED" and row.stop_id == "synthetic-stop-1" and row.stop_sequence == 4
    assert row.predicted_time_utc is row.scheduled_time_utc is row.reported_delay_seconds is row.prediction_uncertainty_seconds is None
    assert result.quality.skipped_stop_status_candidates == 1
    assert result.quality.rejected_skipped_timing_messages == result.quality.validation_failures == len(names)
    assert result.quality.explicit_cancellations == 0
    assert result.records_seen == 1+len(names)


def test_valid_skipped_stop_without_times_stays_a_valid_status():
    result = decode(message())
    assert len(result.observations) == result.records_seen == 1
    assert result.observations[0].stop_schedule_relationship == "SKIPPED"
    assert result.quality.validation_failures == result.quality.rejected_skipped_timing_messages == 0


@pytest.mark.parametrize("identity", ["id", "sequence", "neither"])
def test_skipped_status_requires_an_identifiable_stop(identity):
    value = message()
    stop = value.entity[0].trip_update.stop_time_update[0]
    if identity != "id":
        stop.ClearField("stop_id")
    if identity != "sequence":
        stop.ClearField("stop_sequence")
    else:
        stop.stop_sequence = 0
    result = decode(value)
    if identity == "neither":
        assert result.observations == () and result.quality.validation_failures == 1
    else:
        assert len(result.observations) == 1
        assert result.observations[0].stop_sequence == (0 if identity == "sequence" else None)


@pytest.mark.parametrize("trip_relationship", [None, gtfs.TripDescriptor.SCHEDULED, gtfs.TripDescriptor.ADDED])
def test_original_trip_relationship_is_distinct_from_skipped_stop(trip_relationship):
    value = message()
    trip = value.entity[0].trip_update.trip
    trip.ClearField("schedule_relationship")
    if trip_relationship is not None:
        trip.schedule_relationship = trip_relationship
    row, = decode(value).observations
    expected = gtfs.TripDescriptor.ScheduleRelationship.Name(trip_relationship) if trip_relationship is not None else None
    assert row.schedule_relationship == expected and row.stop_schedule_relationship == "SKIPPED"


def test_trip_cancellation_remains_a_trip_status():
    value = message()
    value.entity[0].trip_update.trip.schedule_relationship = gtfs.TripDescriptor.CANCELED
    result = decode(value)
    row, = result.observations
    assert row.observation_type == "trip_status" and row.schedule_relationship == "CANCELED"
    assert row.stop_schedule_relationship is None
    assert result.quality.explicit_cancellations == 1 and result.quality.skipped_stop_status_candidates == 0


def test_mixed_valid_and_skipped_stops_preserve_original_prediction_keys():
    value = gtfs.FeedMessage.FromString(feed_bytes("trip_updates"))
    original, = decode(value).observations
    original_key = observation_key(original, "unused-with-present-header")
    skip = value.entity[0].trip_update.stop_time_update.add(stop_id="skipped-stop", stop_sequence=8)
    skip.schedule_relationship = gtfs.TripUpdate.StopTimeUpdate.SKIPPED
    skip.arrival.time = 2**62
    skip.departure.delay = 0
    result = decode(value)
    assert result.observations[0] == original
    assert observation_key(result.observations[0], "a-different-body") == original_key
    assert [row.observation_type for row in result.observations] == ["departure", "stop_status"]
    assert result.quality.validation_failures == 2


def test_raw_evidence_sqlite_membership_and_deduplication(tmp_path):
    value = message()
    value.entity[0].trip_update.stop_time_update[0].arrival.time = 2**62
    value.entity[0].trip_update.stop_time_update[0].departure.delay = 0
    body = value.SerializeToString()
    store = SQLiteStore(tmp_path/"observations.sqlite3")
    raw = RawSnapshotStore(tmp_path/"raw")
    config = CollectorConfig(key=SecretStr("synthetic-key-not-a-credential"), max_retries=0)
    def collect(payload, at=REFERENCE_TIME):
        result, = collect_once(config, store, MAPPING, feeds=("trip_updates",), raw_store=raw,
            clock=lambda: at, transport=httpx.MockTransport(lambda request:httpx.Response(200,content=payload)))
        return result
    first, second = collect(body), collect(body, REFERENCE_TIME+timedelta(seconds=30))
    assert first.status == second.status == "partial"
    assert first.records_retained == 1 and second.records_retained == 0 and second.duplicate_observations == 1
    assert raw.read(first.raw_snapshot_path) == body
    manifest = json.loads((raw.root/first.capture_manifest_path).read_text())
    assert manifest["quality"]["rejected_skipped_timing_messages"] == 2
    with closing(store.connect()) as db:
        assert db.execute("SELECT observation_type,stop_schedule_relationship,predicted_time_utc,reported_delay_seconds FROM trip_observations").fetchall() == [("stop_status","SKIPPED",None,None)]
        assert db.execute("SELECT COUNT(*) FROM collection_observations").fetchone()[0] == 2
    # New feed header: new source observation; same underlying reported status.
    value.header.timestamp += 60
    third = collect(value.SerializeToString(), REFERENCE_TIME+timedelta(seconds=60))
    assert third.records_retained == 1 and third.quality.pilot_measurements_seen_before == 1


def test_no_data_timing_validation_is_unchanged():
    value = message()
    stop = value.entity[0].trip_update.stop_time_update[0]
    stop.schedule_relationship = gtfs.TripUpdate.StopTimeUpdate.NO_DATA
    stop.departure.time = int(REFERENCE_TIME.timestamp())
    result = decode(value)
    assert result.observations == () and result.quality.validation_failures == 1
    assert result.quality.skipped_stop_status_candidates == result.quality.rejected_skipped_timing_messages == 0


def test_new_status_evidence_can_enrich_vehicle_association_without_changing_measurement(tmp_path):
    trip=message()
    trip.entity[0].trip_update.stop_time_update[0].departure.delay=0
    vehicle=gtfs.FeedMessage.FromString(feed_bytes('vehicle_positions'))
    vehicle.entity[0].vehicle.trip.start_time='25:00:00'
    prior,=parse_feed(vehicle.SerializeToString(),'vehicle_positions',collected_at=REFERENCE_TIME,mapping=MAPPING).observations
    store=SQLiteStore(tmp_path/'both.sqlite3')
    collect_once(CollectorConfig(key=SecretStr('synthetic-key')),store,MAPPING,clock=lambda:REFERENCE_TIME,
        transport=httpx.MockTransport(lambda request:httpx.Response(200,content=(trip if request.url.path.endswith('trip-updates') else vehicle).SerializeToString())))
    associations=store.trip_relationships(store.metadata()[0].collection_id)
    current,=parse_feed(vehicle.SerializeToString(),'vehicle_positions',collected_at=REFERENCE_TIME,
        mapping=MAPPING,trip_relationships=associations).observations
    assert prior.associated_trip_schedule_relationship is None and current.associated_trip_schedule_relationship=='SCHEDULED'
    assert prior.model_dump(exclude={'associated_trip_schedule_relationship'})==current.model_dump(exclude={'associated_trip_schedule_relationship'})
    assert measurement_key(prior)==measurement_key(current)


def test_older_quality_records_leave_new_counters_unmeasured():
    prior=Quality.model_validate({'record_schema_version':'2.0','validation_failures':17})
    assert prior.skipped_stop_status_candidates is prior.rejected_skipped_timing_messages is None


def test_current_capture_measures_explicit_zero_skipped_counters():
    current=decode(gtfs.FeedMessage.FromString(feed_bytes('trip_updates'))).quality
    assert current.skipped_stop_status_candidates == current.rejected_skipped_timing_messages == 0
