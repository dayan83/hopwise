"""Release corrections and portable operator tools; no network or AWS execution."""
from datetime import datetime, timedelta, timezone
import json
import re
import socket

import pytest

from data_collection.deployment import benchmark, horizon, observer, operations, validate


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Release/operator checks must remain offline")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(operations.subprocess, "run", forbidden)


def test_reusable_template_preserves_validated_timeout_and_disabled_defaults():
    template = json.loads(validate.TEMPLATE.read_text())
    assert template["Parameters"]["DispatcherTimeout"] == {"Type": "Number", "Default": 30, "AllowedValues": [5, 10, 30]}
    assert template["Parameters"]["WorkerTimeout"]["Default"] == 20
    assert all(template["Parameters"][name]["Default"] == "false" for name in ["CollectionEnabled", "QueueEnabled", "ScheduleEnabled"])
    assert validate.check(template)["status"] == "passed"


def test_benchmark_millisecond_dates_match_template_and_identical_utc_instants():
    start = datetime(2030, 1, 1, 23, 50, tzinfo=timezone.utc)
    result = benchmark.plan(start, minutes=10)
    template = json.loads(validate.TEMPLATE.read_text())
    for name, value in result["parameters"].items():
        assert value.endswith(".000Z")
        assert re.fullmatch(template["Parameters"][name]["AllowedPattern"], value)
        assert datetime.fromisoformat(value.replace("Z", "+00:00")) == datetime.fromisoformat(value.replace(".000Z", "+00:00"))
    assert result["max_gtfs_requests_from_schedule"] == 40
    with pytest.raises(ValueError):
        benchmark.plan(start, minutes=31)


def test_24h_plan_is_separate_from_the_unchanged_benchmark_limit():
    start = datetime(2030, 1, 1, tzinfo=timezone.utc)
    result = horizon.plan(start, hours=24)
    assert result["mode"] == "plan-only" and not result["enabled"]
    assert result["max_unique_collection_slots"] == 2880 and result["max_gtfs_requests_from_schedule"] == 5760
    assert result["parameters"]["BenchmarkEndUtc"] == "2030-01-01T23:59:59.000Z"
    assert result["last_possible_fresh_delivery_utc"] == "2030-01-02T00:01:19.000Z"


@pytest.mark.parametrize("hours", [0, 25, True, 1.5])
def test_unbounded_or_invalid_horizon_rejected(hours):
    with pytest.raises(ValueError):
        horizon.plan(datetime(2030, 1, 1, tzinfo=timezone.utc), hours=hours)


def test_actual_retained_history_case_is_not_a_new_cycle():
    start = datetime(2026, 12, 3, 11, 26, tzinfo=timezone.utc)
    end = start + timedelta(minutes=10, seconds=-1)
    assert observer.current_slot(1796276850, start=start, end=end) is None
    assert observer.current_slot(None, start=start, end=end) is None
    assert observer.current_slot(int(start.timestamp()), start=start, end=end) == int(start.timestamp())


@pytest.mark.parametrize("offset", [1, 15, 600, 630])
def test_unexpected_new_activity_is_rejected(offset):
    start = datetime(2030, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        observer.current_slot(int(start.timestamp()) + offset, start=start, end=start + timedelta(seconds=599))


def config():
    return operations.Settings("123456789012", "synthetic-owner", "synthetic-bronze", "00000000-0000-0000-0000-000000000000",
                               "2030-01-01T00:00:00.000Z", "2030-01-01T23:59:59.000Z")


def test_health_checks_preserved_history_and_unknown_metrics_without_false_success():
    calls = []
    def read(service, operation, args):
        calls.append((service, operation, args))
        if service == "sts":
            return {"Account": "123456789012", "Arn": "arn:aws:iam::123456789012:user/synthetic-owner"}
        if service == "dynamodb":
            assert json.loads(args[args.index("--key") + 1]) == {"pk": {"S": "control"}}
            return {"Item": {"enabled": {"BOOL": True}, "last_slot": {"N": "1796276850"}}}
        if service == "scheduler":return {"State": "ENABLED"}
        if service == "lambda":return {"State": "Enabled"}
        if service == "s3api":return {"Contents": [{"Key": "unrelated-historical-manifest"}], "IsTruncated": False}
        return {}
    result = operations.health(config(), read, clock=lambda: datetime(2030, 1, 1, 0, 2, tzinfo=timezone.utc))
    assert result["current_window_slot"] is None and result["latest_feeds"] == {}
    assert result["recent_capture_manifests"]["count"] == 0
    assert result["lambda_metrics"]["dispatcher"]["Errors"] is None
    assert result["lambda_metrics"]["dispatcher"]["handler_headroom_seconds"] is None
    assert result["exact_total_feed_requests"] is None
    assert all((service, op) in operations.READS for service, op, _ in calls)


def test_default_operator_command_validates_locally_without_any_aws_call(tmp_path, capsys):
    metadata = tmp_path / "operator.json"
    metadata.write_text(json.dumps(config().__dict__))
    assert operations.main(["--config", str(metadata)]) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "configuration-only", "aws_calls": 0}


def test_placeholder_cannot_enable_aws_reads(tmp_path, capsys):
    metadata = tmp_path / "operator.json"
    metadata.write_text(json.dumps({**config().__dict__, "account_id": "000000000000"}))
    assert operations.main(["--config", str(metadata), "--read-aws"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "UNVERIFIED"
