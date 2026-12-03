"""One-shot CLI. Offline synthetic capture is default; live data requires opt-in."""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sqlite3

from dotenv import load_dotenv
import httpx
from pydantic import SecretStr

from data_collection.collector import collect_once
from data_collection.config import CollectionError, CollectorConfig
from data_collection.corridor import CorridorMapping
from data_collection.storage import SQLiteStore
from data_collection.raw_snapshots import RawSnapshotStore, RetentionPolicy


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Synthetic protobufs only; never load credentials or use network (default).")
    mode.add_argument("--live-probe", action="store_true", help="Explicitly enable one bounded real GTFS capture, never recurring polling.")
    parser.add_argument("--db", type=Path, help="SQLite destination; dry-run defaults to a separate synthetic database.")
    parser.add_argument("--mapping", type=Path, help="Owner-reviewed Belgrave/Lilydale GTFS route mapping; required for a live probe.")
    parser.add_argument("--trips", type=Path, help="Optional local trips.txt for missing route-ID joins.")
    parser.add_argument("--feed", choices=("trip_updates", "vehicle_positions", "both"), default="both")
    parser.add_argument("--archive", type=Path, help="Raw snapshots/manifests; default is <database stem>_snapshots beside SQLite.")
    parser.add_argument("--compression", choices=("gzip", "none"), default="gzip")
    parser.add_argument("--raw-max-bytes", type=int, default=1024 * 1024 * 1024)
    parser.add_argument("--raw-max-captures", type=int, default=10000)
    parser.add_argument("--raw-max-age-days", type=int, default=7)
    parser.add_argument("--feed-stale-after", type=int, default=300)
    parser.add_argument("--measurement-stale-after", type=int, default=90)
    args = parser.parse_args(argv)
    try:
        if args.live_probe:
            if args.mapping is None:
                raise CollectionError("configuration")
            mapping = CorridorMapping.from_file(args.mapping, trips_path=args.trips)
            load_dotenv(override=False)
            config = CollectorConfig.from_env()
            transport, clock = None, None
            database = args.db or Path("local_data/gtfs/observations.sqlite3")
            print("Live GTFS probe enabled: one bounded capture cycle. No OpenAI calls.")
        else:
            if args.mapping is not None or args.trips is not None:
                raise CollectionError("configuration")
            from data_collection.synthetic import MAPPING, REFERENCE_TIME, feed_bytes
            mapping, config = MAPPING, CollectorConfig(key=SecretStr("synthetic-not-a-credential"))
            transport = httpx.MockTransport(lambda request: httpx.Response(200,
                content=feed_bytes("trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"),
                headers={"Content-Type": "application/x-protobuf"}))
            clock = lambda: REFERENCE_TIME
            database = args.db or Path("local_data/gtfs/synthetic.sqlite3")
            print("Offline synthetic capture: no credentials loaded and no network requests.")
        feeds = ("trip_updates", "vehicle_positions") if args.feed == "both" else (args.feed,)
        config = replace(config, stale_after_seconds=args.feed_stale_after,
                         measurement_stale_after_seconds=args.measurement_stale_after)
        raw = RawSnapshotStore(args.archive or database.with_name(database.stem + "_snapshots"),
            RetentionPolicy(compression=args.compression, max_bytes=args.raw_max_bytes,
                max_captures=args.raw_max_captures, max_age_days=args.raw_max_age_days))
        options = {"clock": clock} if clock is not None else {}
        results = collect_once(config, SQLiteStore(database), mapping, feeds=feeds, transport=transport, raw_store=raw, **options)
        # Report only fixed labels, counts, timestamps and random run IDs. No
        # config, paths, trip IDs, response bodies or raw diagnostic exceptions.
        safe_fields = {"collection_id", "collection_started_utc", "collection_finished_utc", "feed_name", "feed_timestamp_utc",
                       "feed_age_seconds", "freshness", "status", "records_seen", "records_selected", "records_retained",
                       "duplicate_observations", "validation_failures", "error_category", "http_attempts", "quality"}
        print(json.dumps({"synthetic": not args.live_probe, "collections": [
            item.model_dump(mode="json", include=safe_fields) for item in results]}, indent=2))
        return 1 if any(item.status == "failed" for item in results) else 0
    except CollectionError as error:
        print(json.dumps({"status": "failed", "error_category": error.category}))
    except (OSError, sqlite3.Error):
        print(json.dumps({"status": "failed", "error_category": "storage"}))
    except Exception:
        print(json.dumps({"status": "failed", "error_category": "unexpected"}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
