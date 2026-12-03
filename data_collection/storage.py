"""Transactional SQLite capture, with stable content keys and separate run history."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from data_collection.models import CollectionMetadata, TripObservation, VehicleObservation


TABLES = {TripObservation: "trip_observations", VehicleObservation: "vehicle_observations"}
INTEGER_FIELDS = {"stop_sequence", "reported_delay_seconds", "trip_reported_delay_seconds",
                  "prediction_uncertainty_seconds", "occupancy_percentage", "records_seen", "records_selected",
                  "records_retained", "duplicate_observations", "validation_failures", "http_attempts", "payload_bytes",
                  "direction_id", "static_trip_match", "feed_stale_after_seconds", "measurement_stale_after_seconds", "future_skew_seconds"}
REAL_FIELDS = {"feed_age_seconds", "latitude", "longitude", "bearing", "reported_bearing", "speed", "odometer"}
JSON_FIELDS = {"quality", "carriage_occupancy", "vehicle_field_issues"}


def column_definitions(model):
    return ", ".join(name + (" INTEGER" if name in INTEGER_FIELDS else
                            " REAL" if name in REAL_FIELDS else " TEXT") for name in model.model_fields)


def sql_values(model):
    values = model.model_dump(mode="json")
    for name in JSON_FIELDS & values.keys():
        if values[name] is not None:
            values[name] = json.dumps(values[name], sort_keys=True)
    return values


def measurement_key(observation):
    """Reported content, independent of feed recapture/entity ID; static version stays part of identity."""
    values = observation.model_dump(mode="json", exclude={
        "collected_at_utc", "feed_timestamp_utc", "entity_id", "record_schema_version",
        "static_trip_match", "matching_status", "associated_trip_schedule_relationship"})
    return sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def observation_key(observation, payload_sha256):
    values = observation.model_dump(mode="json", exclude={"collected_at_utc"})
    # When the source omits its timestamp, unchanged payloads still deduplicate.
    # Revisions with different reported facts remain distinct even at one timestamp.
    values["missing_feed_time_payload"] = payload_sha256 if observation.feed_timestamp_utc is None else None
    return sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class SQLiteStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migration_backup = None
        with closing(self.connect()) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("CREATE TABLE IF NOT EXISTS schema_info (version INTEGER PRIMARY KEY)")
            versions = [row[0] for row in connection.execute("SELECT version FROM schema_info")]
            if versions not in ([], [1], [2]):
                raise sqlite3.DatabaseError("Unsupported collector schema")
            if versions == [1]:
                # Reserved write lock excludes concurrent writers. A separate reader
                # makes a consistent backup before any v1 tables are altered.
                self.migration_backup = self.path.with_name(self.path.name + ".pre_v2_" + uuid4().hex + ".sqlite3")
                with closing(self.connect()) as reader, closing(sqlite3.connect(self.migration_backup)) as backup:
                    reader.backup(backup)
            connection.execute(f"CREATE TABLE IF NOT EXISTS collections ({column_definitions(CollectionMetadata)}, "
                               "PRIMARY KEY(collection_id, feed_name))")
            for model, table in TABLES.items():
                connection.execute(f"CREATE TABLE IF NOT EXISTS {table} (observation_key TEXT PRIMARY KEY, "
                                   f"measurement_key TEXT, {column_definitions(model)})")
            for model, table in [(CollectionMetadata, "collections"), *TABLES.items()]:
                existing = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                for definition in column_definitions(model).split(", "):
                    if definition.split()[0] not in existing:
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
                if table != "collections" and "measurement_key" not in existing:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN measurement_key TEXT")
            connection.execute("CREATE TABLE IF NOT EXISTS measurements (measurement_key TEXT PRIMARY KEY, first_available_utc TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS collection_observations (collection_id TEXT, feed_name TEXT, "
                "observation_index INTEGER, observation_table TEXT, observation_key TEXT, measurement_key TEXT, "
                "PRIMARY KEY(collection_id, feed_name, observation_index))")
            if versions == [1]:
                connection.row_factory = sqlite3.Row
                for model, table in TABLES.items():
                    for row in connection.execute(f"SELECT * FROM {table}").fetchall():
                        values = {key: row[key] for key in model.model_fields if row[key] is not None}
                        observation = model.model_validate(values)
                        key = measurement_key(observation)
                        connection.execute(f"UPDATE {table} SET measurement_key=? WHERE observation_key=?", (key, row["observation_key"]))
                        self._measurement(connection, key, row["collected_at_utc"])
                # No fabricated capture membership or coordinates for historical rows.
            connection.execute("DELETE FROM schema_info")
            connection.execute("INSERT INTO schema_info VALUES (2)")

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    @staticmethod
    def _metadata(connection, metadata):
        values = sql_values(metadata)
        updates = ",".join(f"{name}=excluded.{name}" for name in values if name not in {"collection_id", "feed_name"})
        placeholders = ",".join("?" for _ in values)
        connection.execute(f"INSERT INTO collections ({','.join(values)}) VALUES ({placeholders}) "
                           f"ON CONFLICT(collection_id, feed_name) DO UPDATE SET {updates}", list(values.values()))

    def started(self, metadata):
        with closing(self.connect()) as connection, connection:
            self._metadata(connection, metadata)

    def finish(self, metadata, observations=()):
        """Observations and final metadata commit together, or both roll back."""
        inserted, duplicates, repeated = 0, 0, 0
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = {measurement_key(row) for row in observations
                        if connection.execute("SELECT 1 FROM measurements WHERE measurement_key=?", (measurement_key(row),)).fetchone()}
            for index, observation in enumerate(observations):
                table = TABLES[type(observation)]
                values = sql_values(observation)
                key, measured = observation_key(observation, metadata.payload_sha256), measurement_key(observation)
                repeated += measured in previous
                columns = ["observation_key", "measurement_key", *values]
                placeholders = ",".join("?" for _ in columns)
                cursor = connection.execute(f"INSERT OR IGNORE INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                    [key, measured, *values.values()])
                inserted += cursor.rowcount
                duplicates += 1 - cursor.rowcount
                self._measurement(connection, measured, values["collected_at_utc"])
                connection.execute("INSERT INTO collection_observations VALUES (?,?,?,?,?,?)",
                    (metadata.collection_id, metadata.feed_name, index, table, key, measured))
            quality = metadata.quality.model_copy(update={"pilot_measurements_seen_before": repeated,
                                                         "pilot_measurements_checked": len(observations)})
            metadata = metadata.model_copy(update={"records_retained": inserted, "duplicate_observations": duplicates, "quality": quality})
            self._metadata(connection, metadata)
        return metadata

    @staticmethod
    def _measurement(connection, key, available):
        connection.execute("INSERT INTO measurements VALUES (?,?) ON CONFLICT(measurement_key) DO UPDATE SET "
                           "first_available_utc=MIN(first_available_utc,excluded.first_available_utc)", (key, available))

    def trip_relationships(self, collection_id):
        """Exact same-cycle trip-instance association only; never a remembered name/prefix guess."""
        with closing(self.connect()) as connection:
            rows = connection.execute("SELECT DISTINCT t.trip_id,t.route_id,t.service_date,t.trip_start_time,t.schedule_relationship "
                "FROM trip_observations t JOIN collection_observations c ON c.observation_key=t.observation_key "
                "WHERE c.collection_id=? AND c.feed_name='trip_updates' AND c.observation_table='trip_observations'", (collection_id,)).fetchall()
        from datetime import date
        groups = {}
        for trip, route, day, start, relationship in rows:
            if trip and route and day:
                groups.setdefault((trip, route, date.fromisoformat(day), start), set()).add(relationship)
        return {key: next(iter(values)) for key, values in groups.items() if len(values) == 1}

    def metadata(self):
        with closing(self.connect()) as connection:
            connection.row_factory = sqlite3.Row
            records = []
            for row in connection.execute("SELECT * FROM collections ORDER BY rowid"):
                record = dict(row)
                record = {key: value for key, value in record.items() if value is not None}
                record["quality"] = json.loads(record["quality"])
                records.append(CollectionMetadata.model_validate(record))
            return records
