"""Small explicitly synthetic protobuf feeds for the network-free default command."""

from datetime import datetime, timezone

from google.transit import gtfs_realtime_pb2 as gtfs

from data_collection.corridor import CorridorMapping


REFERENCE_TIME = datetime(2026, 12, 1, 0, tzinfo=timezone.utc)
MAPPING = CorridorMapping(static_feed_id="synthetic-pilot-v1", routes={
    "synthetic-belgrave": "Belgrave", "synthetic-lilydale": "Lilydale"})


def feed_bytes(feed_name):
    feed = gtfs.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.incrementality = gtfs.FeedHeader.FULL_DATASET
    feed.header.timestamp = int(REFERENCE_TIME.timestamp())
    entity = feed.entity.add(id="synthetic-entity-1")
    if feed_name == "trip_updates":
        update = entity.trip_update
        update.trip.trip_id = "synthetic-trip-1"
        update.trip.route_id = "synthetic-belgrave"
        update.trip.start_date = "20261130"
        update.trip.start_time = "25:00:00"
        update.trip.schedule_relationship = gtfs.TripDescriptor.SCHEDULED
        stop = update.stop_time_update.add(stop_id="synthetic-stop-1", stop_sequence=4)
        stop.departure.time = int(REFERENCE_TIME.timestamp()) + 120
        stop.departure.delay = 30
    else:
        entity.vehicle.trip.trip_id = "synthetic-trip-1"
        entity.vehicle.trip.route_id = "synthetic-belgrave"
        entity.vehicle.trip.start_date = "20261130"
        entity.vehicle.timestamp = int(REFERENCE_TIME.timestamp()) - 5
        # Deliberately absent occupancy: do not promise that Metro publishes it.
    return feed.SerializeToString()
