"""An explicit owner-reviewed GTFS route map; no legacy PTV IDs or name inference."""

import csv
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from data_collection.config import CollectionError


class CorridorMapping(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    schema_version: Literal["1.0"] = "1.0"
    static_feed_id: str = Field(min_length=1, max_length=256)
    gtfs_feed_version: str | None = Field(default=None, max_length=256)
    routes: dict[str, Literal["Belgrave", "Lilydale"]]
    trip_routes: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_routes(self):
        if (not self.routes or set(self.routes.values()) != {"Belgrave", "Lilydale"}
                or any(not key or len(key) > 512 for key in self.routes)
                or any(not key or len(key) > 512 or value not in self.routes for key, value in self.trip_routes.items())):
            raise ValueError("Supply reviewed GTFS IDs for both pilot lines")
        return self

    @classmethod
    def from_file(cls, path, *, trips_path=None):
        try:
            path = Path(path)
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError
            mapping = cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
            if trips_path is not None:
                # Stream a local trips.txt: retain only mappings for reviewed routes.
                trips = dict(mapping.trip_routes)
                with Path(trips_path).open(encoding="utf-8-sig", newline="") as stream:
                    for row in csv.DictReader(stream):
                        trip, route = row["trip_id"], row["route_id"]
                        if route in mapping.routes:
                            if trip in trips and trips[trip] != route:
                                raise ValueError
                            trips[trip] = route
                mapping = cls.model_validate({**mapping.model_dump(), "trip_routes": trips})
            return mapping
        except (OSError, ValueError, KeyError, csv.Error):
            raise CollectionError("configuration") from None

    @property
    def fingerprint(self):
        return hashlib.sha256(json.dumps(self.model_dump(), sort_keys=True).encode()).hexdigest()

    def route_for(self, trip_id, reported_route):
        mapped = self.trip_routes.get(trip_id)
        if mapped is not None and reported_route is not None and mapped != reported_route:
            raise ValueError("Conflicting GTFS identities")
        return reported_route or mapped
