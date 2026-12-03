"""Plan a finite cloud benchmark; no SDK, subprocess or network access."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path


def plan(start, *, minutes=30):
    if (not isinstance(start, datetime) or start.utcoffset() is None
            or start.second or start.microsecond or type(minutes) is not int or not 1 <= minutes <= 30):
        raise ValueError("Use an aware minute-aligned start and 1–30 minutes")
    start = start.astimezone(timezone.utc)
    # Cron fires at whole minutes; exclude the next minute at the upper boundary.
    end = start + timedelta(minutes=minutes, seconds=-1)
    fmt = lambda value: value.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"schema_version": "1.0", "mode": "plan-only", "enabled": False,
        "parameters": {"BenchmarkStartUtc": fmt(start), "BenchmarkEndUtc": fmt(end)},
        "max_dispatch_slots": minutes, "max_unique_collection_slots": minutes * 2,
        "max_gtfs_requests_from_schedule": minutes * 4,
        "last_possible_fresh_delivery_utc": fmt(end + timedelta(seconds=80)),
        "limits": "Logical-slot deduplication, no retries/catch-up, 2 feeds/slot. EndDate stops scheduling, not in-flight work. Queue/async delay may create gaps.",
        "warning": "Requires separate live approval. Budget assumes this is the only producer/invoker. Do not add manual sends, change the window or redrive jobs during the experiment."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-utc", required=True)
    parser.add_argument("--minutes", type=int, default=30)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        start = datetime.fromisoformat(args.start_utc.replace("Z", "+00:00"))
        if start <= datetime.now(timezone.utc):
            raise ValueError
        result = plan(start, minutes=args.minutes)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2)
    except (ValueError, OSError):
        parser.exit(1, "Use a future UTC minute, a 1–30 minute window and a new output file.\n")
    print("Plan only; no AWS calls or collection enabled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
