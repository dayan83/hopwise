"""Bounded foreground experiment. Default is a virtual-clock synthetic run, not live polling."""

import argparse
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import ssl
import time
from uuid import uuid4

from dotenv import load_dotenv
import httpx
from pydantic import SecretStr

from data_collection.collector import collect_once
from data_collection.config import CollectionError, CollectorConfig, DEFAULT_URLS
from data_collection.corridor import CorridorMapping
from data_collection.raw_snapshots import RawSnapshotStore, RetentionPolicy
from data_collection.sampling import compare_sampling
from data_collection.storage import SQLiteStore


class RequestBudget(httpx.BaseTransport):
    def __init__(self, inner, *, monotonic=time.monotonic, deadline=float("inf")):
        self.inner, self.requests = inner, 0
        self.monotonic, self.deadline = monotonic, deadline

    def handle_request(self, request):
        if self.requests >= 120:
            raise CollectionError("configuration")
        if self.monotonic() >= self.deadline:
            raise CollectionError("timeout")
        self.requests += 1
        return self.inner.handle_request(request)


class VirtualClock:
    def __init__(self, start):
        self.start, self.elapsed = start, 0.0

    def now(self):
        return self.start + timedelta(seconds=self.elapsed)

    def monotonic(self):
        return self.elapsed

    def sleep(self, duration):
        self.elapsed += duration


def synthetic_transport(clock):
    from google.transit import gtfs_realtime_pb2 as gtfs
    from data_collection.synthetic import REFERENCE_TIME, feed_bytes
    def respond(request):
        feed = "trip_updates" if request.url.path.endswith("trip-updates") else "vehicle_positions"
        message = gtfs.FeedMessage.FromString(feed_bytes(feed))
        elapsed = int((clock() - REFERENCE_TIME).total_seconds())
        message.header.timestamp += elapsed
        if feed == "vehicle_positions":
            vehicle = message.entity[0].vehicle
            vehicle.timestamp += (elapsed // 60) * 60
            vehicle.position.latitude = -37.8
            vehicle.position.longitude = 145.0 + (elapsed // 60) * .001
        else:
            event = message.entity[0].trip_update.stop_time_update[0].departure
            event.time += (elapsed // 60) * 30
            event.delay += (elapsed // 60) * 30
        return httpx.Response(200, content=message.SerializeToString())
    return httpx.MockTransport(respond)


def run_experiment(config, mapping, output, *, live=False, transport=None, max_cycles=60,
                   clock=lambda: datetime.now(timezone.utc), monotonic=time.monotonic,
                   sleep=time.sleep, policy=None, failure_limit=3):
    if (type(max_cycles) is not int or not 1 <= max_cycles <= 60
            or type(failure_limit) is not int or not 1 <= failure_limit <= 3
            or (not live and not isinstance(transport, httpx.MockTransport))):
        raise CollectionError("configuration")
    if live and transport is None and any(config.url(feed) != url for feed, url in DEFAULT_URLS.items()):
        raise CollectionError("configuration")
    started = clock()
    if not isinstance(started, datetime) or started.utcoffset() is None:
        raise CollectionError("configuration")
    started = started.astimezone(timezone.utc)
    output = Path(output)
    # A new directory per experiment; never overwrite a historical run.
    output.mkdir(parents=True, exist_ok=False)
    config = replace(config, max_retries=0)
    store = SQLiteStore(output / "observations.sqlite3")
    raw = RawSnapshotStore(output / "snapshots", policy)
    inner = transport if transport is not None else httpx.HTTPTransport(retries=0, verify=ssl.create_default_context())
    began, cycles, failures, reason = monotonic(), [], 0, "cycle_limit"
    budget = RequestBudget(inner, monotonic=monotonic, deadline=began + 1800)
    print(json.dumps({"event": "experiment_started", "live": live, "max_cycles": max_cycles,
        "max_http_requests": 120, "interval_seconds": 30, "max_duration_seconds": 1800}))
    try:
        slot = 0
        while len(cycles) < max_cycles:
            if slot >= 1800 or monotonic() - began >= 1800:
                reason = "duration_limit"
                break
            wait = began + slot - monotonic()
            if wait > 0:
                sleep(wait)
            if monotonic() - began >= 1800:
                reason = "duration_limit"
                break
            captures = collect_once(config, store, mapping, transport=budget, clock=clock,
                sleep=sleep, raw_store=raw, stop_on_critical=True)
            cycles.append({"scheduled_offset_seconds": slot,
                           "collections": [item.model_dump(mode="json") for item in captures]})
            failed = any(item.status == "failed" for item in captures)
            failures = failures + 1 if failed else 0
            categories = {item.error_category for item in captures}
            if categories & {"authentication", "rate_limited", "retention_limit", "storage", "unsafe_payload"}:
                reason = next(item for item in ("authentication", "rate_limited", "retention_limit", "storage", "unsafe_payload") if item in categories)
                break
            if failures >= failure_limit:
                reason = "repeated_failures"
                break
            # Skip missed slots rather than overlap or catch up with a burst.
            slot = max(slot + 30, math.ceil((monotonic() - began) / 30) * 30)
    except KeyboardInterrupt:
        reason = "interrupted"
    except CollectionError as error:
        reason = error.category
    except Exception:
        reason = "experiment_error"
    finally:
        inner.close()
        report = {"experiment_schema_version": "1.0", "live": live, "started_at_utc": started.isoformat(),
            "completed_at_utc": clock().astimezone(timezone.utc).isoformat(),
            "elapsed_seconds": monotonic() - began, "termination_reason": reason,
            "http_requests": budget.requests, "cycles_completed": len(cycles), "cycles": cycles,
            "comparison": compare_sampling(store, cycles)}
        files = [path for path in output.rglob("*") if path.is_file()]
        report["storage_bytes_before_report"] = {"total": sum(path.stat().st_size for path in files),
            "raw_objects": sum(path.stat().st_size for path in files if "raw" in path.relative_to(output).parts),
            "manifests": sum(path.stat().st_size for path in files if "captures" in path.relative_to(output).parts)}
        (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({"event": "experiment_completed", "reason": reason,
                          "cycles": len(cycles), "http_requests": budget.requests}))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-experiment", action="store_true", help="Explicitly opt in to up to 120 real GTFS requests over 30 minutes. Requires separate owner approval.")
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cycles", type=int, default=60, help="1-60 cycles; default 60.")
    parser.add_argument("--compression", choices=("gzip", "none"), default="gzip")
    parser.add_argument("--raw-max-bytes", type=int, default=1024 * 1024 * 1024)
    parser.add_argument("--raw-max-captures", type=int, default=10000)
    parser.add_argument("--raw-max-age-days", type=int, default=7)
    args = parser.parse_args(argv)
    try:
        policy = RetentionPolicy(compression=args.compression, max_bytes=args.raw_max_bytes,
            max_captures=args.raw_max_captures, max_age_days=args.raw_max_age_days)
        if not 1 <= args.cycles <= 60:
            raise CollectionError("configuration")
        options = {}
        if args.live_experiment:
            if args.mapping is None:
                raise CollectionError("configuration")
            mapping = CorridorMapping.from_file(args.mapping)
            load_dotenv(override=False)
            config = CollectorConfig.from_env()
        else:
            if args.mapping is not None:
                raise CollectionError("configuration")
            from data_collection.synthetic import MAPPING, REFERENCE_TIME
            mapping, config = MAPPING, CollectorConfig(key=SecretStr("synthetic-not-a-credential"))
            virtual = VirtualClock(REFERENCE_TIME)
            options = {"clock": virtual.now, "monotonic": virtual.monotonic, "sleep": virtual.sleep,
                       "transport": synthetic_transport(virtual.now)}
        output = args.output or Path("local_data/gtfs/experiments") / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ_") + uuid4().hex[:12])
        report = run_experiment(config, mapping, output, live=args.live_experiment, max_cycles=args.cycles, policy=policy, **options)
        return 0 if report["termination_reason"] == "cycle_limit" else 1
    except CollectionError as error:
        print(json.dumps({"status": "failed", "error_category": error.category}))
    except FileExistsError:
        print(json.dumps({"status": "failed", "error_category": "output_exists"}))
    except Exception:
        print(json.dumps({"status": "failed", "error_category": "storage_or_configuration"}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
