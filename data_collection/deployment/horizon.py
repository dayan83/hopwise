"""Plan a finite unattended horizon locally; does not enable or contact AWS."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path


def plan(start, *, hours):
    if (not isinstance(start, datetime) or start.utcoffset() is None or start.second
            or start.microsecond or type(hours) is not int or not 1 <= hours <= 24):
        raise ValueError("Use a timezone-aware whole minute and an explicit 1-24 hour horizon")
    start = start.astimezone(timezone.utc)
    end = start + timedelta(hours=hours, seconds=-1)
    fmt = lambda value: value.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {
        "mode": "plan-only", "enabled": False, "hours": hours,
        "parameters": {"BenchmarkStartUtc": fmt(start), "BenchmarkEndUtc": fmt(end)},
        "scheduled_minutes": hours * 60, "max_unique_collection_slots": hours * 120,
        "max_gtfs_requests_from_schedule": hours * 240,
        "last_possible_fresh_delivery_utc": fmt(end + timedelta(seconds=80)),
        "limit_basis": "Finite sole-producer schedule, stable IDs, permanent claims, one attempt per feed; not an aggregate billing counter.",
        "warning": "Separate owner approval and reviewed activation are required. No automatic extension or local monitoring dependency.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-utc", required=True)
    parser.add_argument("--hours", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        start = datetime.fromisoformat(args.start_utc.replace("Z", "+00:00"))
        result = plan(start, hours=args.hours)
        if start <= datetime.now(timezone.utc):
            raise ValueError
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2)
            stream.write("\n")
    except (ValueError, OSError):
        parser.exit(1, "Use a future UTC minute, an explicit 1-24 hour horizon and a new output file.\n")
    print("Local plan only; no AWS calls or collection enabled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
