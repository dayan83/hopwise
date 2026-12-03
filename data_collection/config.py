"""Collector-only configuration; never reuse legacy PTV credentials."""

from dataclasses import dataclass, field
import os

import httpx
from pydantic import SecretStr


BASE = "https://api.opendata.transport.vic.gov.au/opendata/public-transport/gtfs/realtime/v1/metro"
DEFAULT_URLS = {"trip_updates": BASE + "/trip-updates", "vehicle_positions": BASE + "/vehicle-positions"}


class CollectionError(Exception):
    """Fixed categories only; no URLs, payloads, credentials or raw exceptions."""

    def __init__(self, category):
        allowed = {"configuration", "authentication", "rate_limited", "provider_error", "http_error",
                   "timeout", "connection", "content_type", "payload_too_large", "malformed_protobuf",
                   "unsupported_schema", "unsupported_incrementality", "static_version_mismatch", "storage", "unexpected",
                   "retention_limit", "unsafe_payload"}
        self.category = category if category in allowed else "unexpected"
        super().__init__("GTFS collection failed: " + self.category)
        self.attempts = 0


def feed_url(value):
    try:
        url = httpx.URL(value)
        if (url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment
                or not url.path or any(ord(char) < 32 for char in value)):
            raise ValueError
        return str(url)
    except (ValueError, TypeError, httpx.InvalidURL):
        raise CollectionError("configuration") from None


@dataclass(frozen=True)
class CollectorConfig:
    key: SecretStr = field(repr=False)
    trip_updates_url: str = DEFAULT_URLS["trip_updates"]
    vehicle_positions_url: str = DEFAULT_URLS["vehicle_positions"]
    timeout_seconds: float = 10.0
    max_retries: int = 2
    max_bytes: int = 8 * 1024 * 1024
    stale_after_seconds: int = 300
    measurement_stale_after_seconds: int = 90
    future_skew_seconds: int = 60

    def __post_init__(self):
        key = self.key.get_secret_value() if isinstance(self.key, SecretStr) else ""
        if (not key or len(key) > 512 or any(ord(char) < 33 or ord(char) > 126 for char in key)
                or type(self.timeout_seconds) not in {float, int} or not 0 < self.timeout_seconds <= 30
                or type(self.max_retries) is not int or not 0 <= self.max_retries <= 2
                or type(self.max_bytes) is not int or not 1 <= self.max_bytes <= 32 * 1024 * 1024
                or type(self.stale_after_seconds) is not int or not 1 <= self.stale_after_seconds <= 3600
                or type(self.measurement_stale_after_seconds) is not int or not 1 <= self.measurement_stale_after_seconds <= 86400
                or type(self.future_skew_seconds) is not int or not 0 <= self.future_skew_seconds <= 3600):
            raise CollectionError("configuration")
        object.__setattr__(self, "trip_updates_url", feed_url(self.trip_updates_url))
        object.__setattr__(self, "vehicle_positions_url", feed_url(self.vehicle_positions_url))

    @classmethod
    def from_env(cls):
        # Environment wins. The CLI alone optionally loads .env without override.
        return cls(key=SecretStr(os.environ.get("GTFS_RT_KEY", "").strip()),
                   trip_updates_url=os.environ.get("GTFS_RT_TRIP_UPDATES_URL", DEFAULT_URLS["trip_updates"]),
                   vehicle_positions_url=os.environ.get("GTFS_RT_VEHICLE_POSITIONS_URL", DEFAULT_URLS["vehicle_positions"]))

    def url(self, feed):
        if feed not in DEFAULT_URLS:
            raise CollectionError("configuration")
        return getattr(self, feed + "_url")
