"""Versioned, exportable capture records; absence is never an observed zero."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


FeedName = Literal["trip_updates", "vehicle_positions"]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    record_schema_version: Literal["1.0", "2.0"] = "2.0"


class Observation(Record):
    collected_at_utc: AwareDatetime
    feed_timestamp_utc: AwareDatetime | None = None
    source_name: FeedName
    source_schema_version: Literal["1.0", "2.0"]
    entity_id: str = Field(min_length=1, max_length=512)
    trip_id: str | None = Field(default=None, max_length=512)
    service_date: date | None = None
    trip_start_time: str | None = Field(default=None, max_length=16, pattern=r"^[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]$")
    route_id: str | None = Field(default=None, max_length=512)
    static_feed_id: str | None = None
    direction_id: int | None = Field(default=None, ge=0, le=1)
    static_trip_match: bool | None = None
    matching_status: Literal["exact_static_trip_id", "explicit_added", "unmatched"] | None = None


class TripObservation(Observation):
    observation_type: Literal["arrival", "departure", "stop_status", "trip_status"]
    stop_id: str | None = Field(default=None, max_length=512)
    stop_sequence: int | None = Field(default=None, ge=0)
    scheduled_time_utc: AwareDatetime | None = None
    predicted_time_utc: AwareDatetime | None = None
    reported_delay_seconds: int | None = None
    trip_reported_delay_seconds: int | None = None
    prediction_uncertainty_seconds: int | None = Field(default=None, ge=0)
    trip_observation_time_utc: AwareDatetime | None = None
    schedule_relationship: str | None = None
    stop_schedule_relationship: str | None = None
    # No event in this initial capture proves an actual arrival/departure.
    event_evidence: Literal["prediction_or_status_only"] = "prediction_or_status_only"


class CarriageOccupancy(Record):
    carriage_id: str | None = Field(default=None, max_length=512)
    carriage_sequence: int | None = Field(default=None, ge=0)
    occupancy_status: str | None = None
    # -1 is the specification's explicit unavailable carriage percentage.
    occupancy_percentage: int | None = Field(default=None, ge=-1)


class VehicleObservation(Observation):
    observation_type: Literal["vehicle_occupancy"] = "vehicle_occupancy"
    vehicle_id: str | None = Field(default=None, max_length=512)
    vehicle_observation_time_utc: AwareDatetime | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    bearing: float | None = Field(default=None, ge=0, lt=360, allow_inf_nan=False)
    reported_bearing: float | None = Field(default=None, allow_inf_nan=False)
    vehicle_field_issues: tuple[str, ...] | None = None
    speed: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    odometer: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    stop_id: str | None = Field(default=None, max_length=512)
    stop_sequence: int | None = Field(default=None, ge=0)
    current_status: str | None = None
    schedule_relationship: str | None = None
    associated_trip_schedule_relationship: str | None = None
    congestion_level: str | None = None
    occupancy_status: str | None = None
    # The standard allows percentages above 100; do not clamp them.
    occupancy_percentage: int | None = Field(default=None, ge=0)
    carriage_occupancy: tuple[CarriageOccupancy, ...] | None = None


class Quality(Record):
    feed_entities: int = 0
    trip_updates: int = 0
    stop_time_updates: int = 0
    stop_time_observations: int = 0
    with_reported_delay: int = 0
    with_trip_reported_delay: int = 0
    with_usable_timestamps: int = 0
    explicit_cancellations: int = 0
    vehicle_observations: int = 0
    with_occupancy_status: int = 0
    with_occupancy_percentage: int = 0
    missing_trip_identifiers: int = 0
    missing_route_identifiers: int = 0
    deleted_entities: int = 0
    unrelated_entities: int = 0
    outside_corridor: int = 0
    unmapped_route: int = 0
    validation_failures: int = 0
    # Older v2 captures did not measure these; absence must not imply zero.
    skipped_stop_status_candidates: int | None = Field(default=None, ge=0)
    rejected_skipped_timing_messages: int | None = Field(default=None, ge=0)
    invalid_optional_vehicle_fields: int = 0
    trip_measurement_timestamps: int = 0
    missing_trip_measurement_timestamps: int = 0
    invalid_trip_measurement_timestamps: int = 0
    stale_trip_measurements: int = 0
    future_trip_measurements: int = 0
    vehicle_measurement_timestamps: int = 0
    missing_vehicle_measurement_timestamps: int = 0
    invalid_vehicle_measurement_timestamps: int = 0
    stale_vehicle_measurements: int = 0
    future_vehicle_measurements: int = 0
    pilot_entities: int = 0
    pilot_static_matches: int = 0
    pilot_added_services: int = 0
    pilot_other_unmatched: int = 0
    pilot_missing_trip_ids: int = 0
    missing_reported_delays: int = 0
    pilot_measurements_seen_before: int = 0
    pilot_measurements_checked: int = 0
    measurement_age_min_seconds: float | None = None
    measurement_age_max_seconds: float | None = None


class CollectionMetadata(Record):
    collection_id: str
    capture_id: str | None = None
    collection_started_utc: AwareDatetime
    collection_finished_utc: AwareDatetime | None = None
    feed_name: FeedName
    feed_timestamp_utc: AwareDatetime | None = None
    feed_age_seconds: float | None = None
    freshness: Literal["fresh", "stale", "unknown", "future"] = "unknown"
    status: Literal["started", "success", "partial", "failed"] = "started"
    records_seen: int = 0
    records_selected: int = 0
    records_retained: int = 0
    duplicate_observations: int = 0
    validation_failures: int = 0
    error_category: str | None = None
    http_attempts: int = 0
    payload_sha256: str | None = None
    payload_bytes: int = 0
    source_schema_version: str | None = None
    static_feed_id: str | None = None
    mapping_sha256: str | None = None
    captured_at_utc: AwareDatetime | None = None
    fetch_outcome: Literal["not_attempted", "success", "failed"] = "not_attempted"
    decode_outcome: Literal["not_attempted", "success", "failed"] = "not_attempted"
    raw_snapshot_path: str | None = None
    capture_manifest_path: str | None = None
    collector_version: str | None = None
    feed_stale_after_seconds: int | None = None
    measurement_stale_after_seconds: int | None = None
    future_skew_seconds: int | None = None
    quality: Quality = Field(default_factory=Quality)
