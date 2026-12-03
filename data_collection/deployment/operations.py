"""Portable one-shot Bronze health reads. No deployment, secret retrieval or polling."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

from data_collection.deployment.observer import current_slot


@dataclass(frozen=True)
class Settings:
    account_id: str
    profile: str
    bucket: str
    mapping_id: str
    start_utc: str
    end_utc: str
    prefix: str = "hopwise"
    environment: str = "research"
    region: str = "ap-southeast-2"

    def __post_init__(self):
        if (not re.fullmatch(r"[0-9]{12}", self.account_id)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.profile)
                or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", self.bucket)
                or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", self.mapping_id)
                or any(not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", value) for value in [self.prefix, self.environment])
                or self.region != "ap-southeast-2"):
            raise ValueError("Invalid local operator metadata")
        start, end = self.window
        if (start.utcoffset() is None or end.utcoffset() is None or start.second or start.microsecond
                or not 0 < (end - start).total_seconds() <= 86399):
            raise ValueError("Require a timezone-aware finite horizon of at most 24 hours")

    @property
    def name(self):
        return self.prefix + "-" + self.environment

    @property
    def window(self):
        return tuple(datetime.fromisoformat(value.replace("Z", "+00:00")) for value in [self.start_utc, self.end_utc])


READS = {
    ("sts", "get-caller-identity"), ("dynamodb", "get-item"),
    ("scheduler", "get-schedule"), ("lambda", "get-event-source-mapping"),
    ("sqs", "get-queue-attributes"), ("cloudwatch", "get-metric-statistics"),
    ("s3api", "list-objects-v2"),
}


def cli_reader(settings):
    """Keep diagnostics in memory; never print raw AWS stderr or responses."""
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("GTFS_RT_", "PTV_", "OPENAI_"))}
    environment.update(AWS_MAX_ATTEMPTS="1", AWS_RETRY_MODE="standard", AWS_PAGER="",
                       AWS_CLI_AUTO_PROMPT="off", AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true")

    def read(service, operation, arguments):
        if (service, operation) not in READS:
            raise ValueError("Only explicit read-only operations are permitted")
        response = subprocess.run(
            ["aws", service, operation, *arguments, "--profile", settings.profile,
             "--region", settings.region, "--output", "json", "--no-cli-pager",
             "--cli-connect-timeout", "5", "--cli-read-timeout", "25"],
            capture_output=True, text=True, timeout=45, env=environment)
        if response.returncode:
            raise ValueError("AWS health read unavailable; verify the authorised profile and permissions")
        return json.loads(response.stdout)
    return read


def health(settings, read, *, clock=lambda: datetime.now(timezone.utc)):
    """Inspect only current state/latest receipts; never label it a full request audit."""
    now = clock()
    identity = read("sts", "get-caller-identity", [])
    if (identity.get("Account") != settings.account_id or not re.fullmatch(
            rf"arn:aws:(?:iam|sts)::{settings.account_id}:(?:user/|assumed-role/)[A-Za-z0-9_+=,.@/-]+", identity.get("Arn", ""))):
        raise ValueError("Use the reviewed non-root identity in the configured account")
    table = settings.name + "-coordination"
    def item(key):
        return read("dynamodb", "get-item", ["--table-name", table, "--key", json.dumps({"pk": {"S": key}}),
                    "--consistent-read"]).get("Item", {})
    control = item("control")
    start, end = settings.window
    slot = current_slot(int(control["last_slot"]["N"]) if "last_slot" in control else None, start=start, end=end)
    schedule = read("scheduler", "get-schedule", ["--name", settings.name + "-minute", "--group-name", settings.name + "-collection"])
    mapping = read("lambda", "get-event-source-mapping", ["--uuid", settings.mapping_id])
    report = {"checked_utc": now.isoformat(), "read_only": True,
              "native_schedule_state": schedule.get("State"), "native_start": schedule.get("StartDate"),
              "native_end": schedule.get("EndDate"), "horizon_expired": now > end,
              "control_enabled": control.get("enabled", {}).get("BOOL"),
              "failed_cycles": control.get("failed_cycles", {}).get("N"),
              "mapping_state": mapping.get("State"), "current_window_slot": slot,
              "queues": {}, "latest_feeds": {}, "lambda_metrics": {},
              "exact_total_feed_requests": None,
              "qualification": "Sequential state/latest-receipt reads, not an atomic snapshot or full receipt audit."}
    for suffix in ["slots", "dlq"]:
        url = f"https://sqs.{settings.region}.amazonaws.com/{settings.account_id}/{settings.name}-{suffix}"
        queue = read("sqs", "get-queue-attributes", ["--queue-url", url, "--attribute-names",
                     "ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible", "ApproximateNumberOfMessagesDelayed"])
        report["queues"][suffix] = queue.get("Attributes", {})
    hour = min(max(now, start), end).astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    prefix = "bronze/captures/" + hour.strftime("year=%Y/month=%m/day=%d/hour=%H/")
    listing = read("s3api", "list-objects-v2", ["--bucket", settings.bucket, "--prefix", prefix,
                   "--expected-bucket-owner", settings.account_id, "--max-keys", "1000", "--no-paginate"])
    expected = {prefix + sha256(f"{slot}:{feed}".encode()).hexdigest() + ".json"
                for slot in range(int(max(start, hour).timestamp()), int(min(end, hour + timedelta(hours=1) - timedelta(seconds=1)).timestamp()) + 1, 30)
                for feed in ["trip_updates", "vehicle_positions"]}
    report["recent_capture_manifests"] = {
        "utc_hour": hour.isoformat(), "listing_complete": not listing.get("IsTruncated", False),
        "count": sum(row["Key"] in expected for row in listing.get("Contents", [])) if not listing.get("IsTruncated") else None,
        "qualification": "Current-horizon manifests in this UTC hour only; not proof of successful feed requests."}
    if slot is not None:
        for feed in ["trip_updates", "vehicle_positions"]:
            receipt = item(f"slot#{slot}#{feed}")
            if "receipt" not in receipt:
                report["latest_feeds"][feed] = {"status": "NO_RECEIPT"}
                continue
            manifest = json.loads(receipt["receipt"]["S"])
            quality = manifest.get("quality", {})
            report["latest_feeds"][feed] = {
                key: manifest.get(key) for key in ["status", "http_status", "http_attempts", "decode_outcome",
                                                  "captured_at_utc", "feed_age_seconds", "quality_flags"]}
            report["latest_feeds"][feed].update(
                vehicle_measurement_age_max_at_capture=quality.get("vehicle_age_max_seconds"),
                stale_vehicle_measurements_at_capture=quality.get("vehicle_timestamps_stale"))
    if now >= start:
        until = min(now, end)
        for role in ["dispatcher", "worker"]:
            report["lambda_metrics"][role] = {}
            for metric in ["Invocations", "Errors", "Throttles", "Duration"]:
                statistic = "Maximum" if metric == "Duration" else "Sum"
                value = read("cloudwatch", "get-metric-statistics", ["--namespace", "AWS/Lambda", "--metric-name", metric,
                    "--dimensions", f"Name=FunctionName,Value={settings.name}-{role}", "--start-time", start.isoformat(),
                    "--end-time", until.isoformat(), "--period", "60", "--statistics", statistic])
                points = value.get("Datapoints", [])
                observed = (max(row[statistic] for row in points) if statistic == "Maximum"
                            else sum(row[statistic] for row in points)) if points else None
                report["lambda_metrics"][role][metric] = observed
            maximum = report["lambda_metrics"][role]["Duration"]
            report["lambda_metrics"][role]["handler_headroom_seconds"] = (
                (30 if role == "dispatcher" else 20) - maximum / 1000 if maximum is not None else None)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Owner metadata JSON stored outside tracked source")
    parser.add_argument("--read-aws", action="store_true", help="Explicitly enable the read-only AWS CLI calls")
    args = parser.parse_args(argv)
    try:
        settings = Settings(**json.loads(args.config.read_text(encoding="utf-8-sig")))
        if not args.read_aws:
            print(json.dumps({"mode": "configuration-only", "aws_calls": 0}))
            return 0
        if settings.account_id == "000000000000":
            raise ValueError("Replace synthetic owner metadata before authorised AWS reads")
        print(json.dumps(health(settings, cli_reader(settings)), indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print(json.dumps({"status": "UNVERIFIED", "detail": "Invalid configuration or unavailable authorised AWS read; raw diagnostics omitted."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
