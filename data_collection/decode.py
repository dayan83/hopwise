"""Presence-aware protobuf decoding. This is capture, not outcome labelling."""

from dataclasses import dataclass
from datetime import datetime, timezone
import re
import math

from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2 as gtfs
from pydantic import ValidationError

from data_collection.config import CollectionError
from data_collection.models import Quality, TripObservation, VehicleObservation


def present(message, name):
    return getattr(message, name) if message.HasField(name) else None


def enum_name(message, name):
    value = present(message, name)
    return message.DESCRIPTOR.fields_by_name[name].enum_type.values_by_number[value].name if value is not None else None


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc) if value is not None else None


def usable_timestamp(value):
    try:
        return timestamp(value) is not None
    except (ValueError, OverflowError, OSError):
        return False


@dataclass(frozen=True)
class ParsedFeed:
    feed_timestamp_utc: datetime | None
    source_schema_version: str
    observations: tuple
    records_seen: int
    quality: Quality


def decode_message(payload):
    """Shared protobuf envelope validation, before any corridor filtering.

    Historical callers retain source fields; live normalization keeps its existing
    schema, incrementality and quality rules below.
    """
    message = gtfs.FeedMessage()
    try:
        message.ParseFromString(payload)
        if not message.IsInitialized() or len(message.entity) > 50000:
            raise ValueError
    except (DecodeError, ValueError):
        raise CollectionError("malformed_protobuf") from None
    return message


def parse_feed(payload, feed_name, *, collected_at, mapping,
               measurement_stale_after_seconds=90, future_skew_seconds=60, trip_relationships=None):
    if feed_name not in {"trip_updates", "vehicle_positions"} or collected_at.utcoffset() is None:
        raise CollectionError("configuration")
    message = decode_message(payload)
    version = message.header.gtfs_realtime_version
    if version not in {"1.0", "2.0"}:
        raise CollectionError("unsupported_schema")
    if message.header.incrementality != gtfs.FeedHeader.FULL_DATASET:
        raise CollectionError("unsupported_incrementality")
    if (mapping.gtfs_feed_version is not None and message.header.HasField("feed_version")
            and message.header.feed_version != mapping.gtfs_feed_version):
        raise CollectionError("static_version_mismatch")
    try:
        feed_time = timestamp(present(message.header, "timestamp"))
    except (ValueError, OverflowError, OSError):
        raise CollectionError("malformed_protobuf") from None
    counts = Quality().model_dump(exclude={"record_schema_version"})
    counts.update(skipped_stop_status_candidates=0, rejected_skipped_timing_messages=0)
    rows, seen = [], 0
    ages = []

    def emit(model, values):
        nonlocal seen
        seen += 1
        try:
            observation = model(**values)
        except (ValidationError, ValueError, OverflowError, OSError):
            counts["validation_failures"] += 1
            return
        if observation.route_id is None:
            counts["unmapped_route"] += 1
        elif observation.route_id not in mapping.routes:
            counts["outside_corridor"] += 1
        else:
            rows.append(observation)

    for entity in message.entity:
        counts["feed_entities"] += 1
        if entity.is_deleted:
            counts["deleted_entities"] += 1
            continue  # Entity deletion is not a cancellation report.
        expected = "trip_update" if feed_name == "trip_updates" else "vehicle"
        if not entity.HasField(expected):
            counts["unrelated_entities"] += 1
            continue
        update = getattr(entity, expected)
        is_trip = feed_name == "trip_updates"
        counts["trip_updates" if is_trip else "vehicle_observations"] += 1
        trip = update.trip
        trip_id, reported_route = present(trip, "trip_id") or None, present(trip, "route_id") or None
        counts["missing_trip_identifiers"] += trip_id is None
        counts["missing_route_identifiers"] += reported_route is None
        measured = present(update, "timestamp")
        prefix = "trip" if is_trip else "vehicle"
        if measured is None:
            counts["missing_" + prefix + "_measurement_timestamps"] += 1
        elif not usable_timestamp(measured):
            counts["invalid_" + prefix + "_measurement_timestamps"] += 1
        else:
            age = (collected_at - timestamp(measured)).total_seconds()
            ages.append(age)
            counts[prefix + "_measurement_timestamps"] += 1
            counts["stale_" + prefix + "_measurements"] += age > measurement_stale_after_seconds
            counts["future_" + prefix + "_measurements"] += age < -future_skew_seconds
        if is_trip:
            relationship = enum_name(trip, "schedule_relationship")
            trip_delay = present(update, "delay")
            counts["with_trip_reported_delay"] += trip_delay is not None
            counts["stop_time_updates"] += len(update.stop_time_update)
            counts["explicit_cancellations"] += relationship == "CANCELED"
            events_in_feed = [getattr(stop, name) for stop in update.stop_time_update
                              for name in ("arrival", "departure") if stop.HasField(name)]
            counts["stop_time_observations"] += len(events_in_feed)
            counts["with_reported_delay"] += sum(event.HasField("delay") for event in events_in_feed)
            counts["missing_reported_delays"] += sum(not event.HasField("delay") for event in events_in_feed)
            counts["with_usable_timestamps"] += sum(usable_timestamp(present(event, "time")) for event in events_in_feed)
            raw_rows = (1 if relationship in {"CANCELED", "DELETED"} or not update.stop_time_update else
                        sum(max(1, sum(stop.HasField(name) for name in ("arrival", "departure"))) for stop in update.stop_time_update))
        else:
            counts["with_occupancy_status"] += update.HasField("occupancy_status")
            counts["with_occupancy_percentage"] += update.HasField("occupancy_percentage")
            counts["with_usable_timestamps"] += usable_timestamp(present(update, "timestamp"))
            raw_rows = 1
        try:
            date_text = present(trip, "start_date")
            if date_text and not re.fullmatch(r"[0-9]{8}", date_text):
                raise ValueError("Invalid service date")
            service_date = datetime.strptime(date_text, "%Y%m%d").date() if date_text else None
            route = mapping.route_for(trip_id, reported_route)
            relationship = enum_name(trip, "schedule_relationship")
            association = (trip_relationships or {}).get((trip_id, route, service_date, present(trip, "start_time"))) if not is_trip else None
            exact = trip_id in mapping.trip_routes if trip_id else False
            added = relationship == "ADDED" or association == "ADDED"
            match = "explicit_added" if added else "exact_static_trip_id" if exact else "unmatched"
            if route in mapping.routes:
                counts["pilot_entities"] += 1
                counts["pilot_static_matches"] += exact
                counts["pilot_added_services"] += added
                counts["pilot_other_unmatched"] += not exact and not added
                counts["pilot_missing_trip_ids"] += trip_id is None
            base = dict(collected_at_utc=collected_at, feed_timestamp_utc=feed_time,
                        source_name=feed_name, source_schema_version=version, entity_id=entity.id,
                        trip_id=trip_id, service_date=service_date, trip_start_time=present(trip, "start_time"),
                        route_id=route, static_feed_id=mapping.static_feed_id,
                        direction_id=present(trip, "direction_id"), static_trip_match=exact, matching_status=match)
            if not is_trip:
                occupancy = enum_name(update, "occupancy_status")
                percentage = present(update, "occupancy_percentage")
                vehicle_time = timestamp(present(update, "timestamp"))
                bearing = present(update.position, "bearing")
                bearing_valid = bearing is None or math.isfinite(bearing) and 0 <= bearing < 360
                counts["invalid_optional_vehicle_fields"] += not bearing_valid
                emit(VehicleObservation, {**base, "vehicle_id": present(update.vehicle, "id"),
                    "vehicle_observation_time_utc": vehicle_time, "occupancy_status": occupancy,
                    "occupancy_percentage": percentage,
                    "latitude": present(update.position, "latitude"), "longitude": present(update.position, "longitude"),
                    "bearing": bearing if bearing_valid else None,
                    "reported_bearing": bearing if bearing is not None and math.isfinite(bearing) else None,
                    "vehicle_field_issues": None if bearing_valid else ("bearing_out_of_range",),
                    "speed": present(update.position, "speed"),
                    "odometer": present(update.position, "odometer"),
                    "stop_id": present(update, "stop_id") or None,
                    "stop_sequence": present(update, "current_stop_sequence"),
                    "current_status": enum_name(update, "current_status"),
                    "schedule_relationship": relationship, "associated_trip_schedule_relationship": association,
                    "congestion_level": enum_name(update, "congestion_level"),
                    "carriage_occupancy": tuple(dict(carriage_id=present(carriage, "id"),
                        carriage_sequence=present(carriage, "carriage_sequence"),
                        occupancy_status=enum_name(carriage, "occupancy_status"),
                        occupancy_percentage=present(carriage, "occupancy_percentage"))
                        for carriage in update.multi_carriage_details) or None})
                continue
            base.update(schedule_relationship=relationship, trip_reported_delay_seconds=trip_delay,
                        trip_observation_time_utc=timestamp(present(update, "timestamp")))
            if relationship in {"CANCELED", "DELETED"} or not update.stop_time_update:
                emit(TripObservation, {**base, "observation_type": "trip_status"})
                continue
            for stop in update.stop_time_update:
                stop_base = {**base, "stop_id": present(stop, "stop_id") or None,
                             "stop_sequence": present(stop, "stop_sequence"),
                             "stop_schedule_relationship": enum_name(stop, "schedule_relationship")}
                events = [name for name in ("arrival", "departure") if stop.HasField(name)]
                if stop_base["stop_id"] is None and stop_base["stop_sequence"] is None:
                    seen += max(1, len(events))
                    counts["validation_failures"] += max(1, len(events))
                    continue
                if stop_base["stop_schedule_relationship"] == "SKIPPED":
                    # The explicit stop status is independent of any contradictory
                    # timing submessages. Keep it once, without invented events.
                    counts["skipped_stop_status_candidates"] += 1
                    emit(TripObservation, {**stop_base, "observation_type": "stop_status"})
                    seen += len(events)
                    counts["validation_failures"] += len(events)
                    counts["rejected_skipped_timing_messages"] += len(events)
                    continue
                if not events:
                    emit(TripObservation, {**stop_base, "observation_type": "stop_status"})
                for name in events:
                    event = getattr(stop, name)
                    delay, predicted = present(event, "delay"), present(event, "time")
                    if stop_base["stop_schedule_relationship"] == "NO_DATA" and (delay is not None or predicted is not None):
                        seen += 1
                        counts["validation_failures"] += 1
                        continue
                    try:
                        predicted_time = timestamp(predicted)
                        emit(TripObservation, {**stop_base, "observation_type": name,
                            "predicted_time_utc": predicted_time,
                            "scheduled_time_utc": timestamp(present(event, "scheduled_time")),
                            "reported_delay_seconds": delay,
                            "prediction_uncertainty_seconds": present(event, "uncertainty")})
                    except (ValueError, OverflowError, OSError):
                        seen += 1
                        counts["validation_failures"] += 1
        except (ValueError, OverflowError, OSError):
            seen += raw_rows
            counts["validation_failures"] += 1
    counts["measurement_age_min_seconds"] = min(ages) if ages else None
    counts["measurement_age_max_seconds"] = max(ages) if ages else None
    return ParsedFeed(feed_time, version, tuple(rows), seen, Quality(**counts))
