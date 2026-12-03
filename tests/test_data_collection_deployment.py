"""Deployment preparation uses local JSON/files and synthetic payloads only."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import socket
import struct
import zipfile

import httpx
import pytest

from data_collection.deployment import benchmark, build, static, synthetic, validate
from data_collection.synthetic import MAPPING


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Deployment tests must remain offline")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


@pytest.fixture
def template():
    return json.loads(validate.TEMPLATE.read_text())


def test_template_passes_targeted_checks(template):
    result = validate.check(template)
    assert result["status"] == "passed" and result["checks_passed"] >= 60
    assert "not SAM schema validation" in result["scope"]


@pytest.mark.parametrize("resource", ["BronzeBucket", "CoordinationTable", "CollectionQueue", "DeadLetterQueue"])
def test_data_and_failure_evidence_retained_on_delete_and_replace(template, resource):
    assert template["Resources"][resource]["DeletionPolicy"] == "Retain"
    assert template["Resources"][resource]["UpdateReplacePolicy"] == "Retain"


@pytest.mark.parametrize("name", ["CollectionEnabled", "QueueEnabled", "ScheduleEnabled"])
def test_no_collection_gate_defaults_enabled(template, name):
    assert template["Parameters"][name]["Default"] == "false"


def test_missing_persistent_control_is_initial_stop_without_custom_resource(template):
    assert "enabled=false" in template["Outputs"]["EmergencyStopInitialState"]["Value"]
    assert not any(r["Type"].startswith("Custom::") for r in template["Resources"].values())
    # Existing real coordinator's absence rule; not a fabricated seed item.
    from data_collection.cloud.coordination import DynamoCoordinator
    class Empty:
        def get_item(self, **kwargs):
            return {}
    assert not DynamoCoordinator(Empty(), "synthetic").permitted("owner", 1)


@pytest.mark.parametrize("case", ["public_bucket", "delete_history", "wide_iam", "long_timeout", "unbounded_schedule",
    "unresolved_ref", "wrong_region", "batch_wait", "unsafe_concurrency", "wrong_timestamp", "queue_retry", "hidden_info_logs"])
def test_safety_checker_rejects_dangerous_template_changes(template, case):
    r, p = template["Resources"], template["Parameters"]
    if case == "public_bucket":
        r["BronzeBucket"]["Properties"]["PublicAccessBlockConfiguration"]["BlockPublicPolicy"] = False
    elif case == "delete_history":
        r["BronzeBucket"]["DeletionPolicy"] = "Delete"
    elif case == "wide_iam":
        r["WorkerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][0]["Action"] = ["*"]
    elif case == "long_timeout":
        p["WorkerTimeout"]["AllowedValues"].append(60)
    elif case == "unbounded_schedule":
        template["Rules"]["ScheduleRequiresOtherGates"]["Assertions"] = []
    elif case == "unresolved_ref":
        r["WorkerFunction"]["Properties"]["MemorySize"] = {"Ref": "MissingParameter"}
    elif case == "wrong_region":
        template["Conditions"]["Sydney"]["Fn::Equals"][1] = "us-east-1"
    elif case == "batch_wait":
        r["WorkerQueueMapping"]["Properties"]["MaximumBatchingWindowInSeconds"] = 30
    elif case == "unsafe_concurrency":
        r["WorkerQueueMapping"]["Properties"]["ScalingConfig"]["MaximumConcurrency"] = 1
    elif case == "wrong_timestamp":
        r["CollectionSchedule"]["Properties"]["Target"]["Input"] = "{}"
    elif case == "queue_retry":
        r["CollectionQueue"]["Properties"]["RedrivePolicy"]["maxReceiveCount"] = 100
    else:
        r["WorkerFunction"]["Properties"]["LoggingConfig"]["ApplicationLogLevel"] = "WARN"
    assert validate.check(template)["status"] == "failed"


def params():
    return {"StaticFeedId": "synthetic-v1", "MappingSha256": "a" * 64, "StaticManifestSha256": "b" * 64}


def test_disabled_parameters_validate_without_static_files_or_credentials(template):
    assert validate.check(template, params())["status"] == "passed"
    text = json.dumps(template)
    assert "AWS::SSM::Parameter" not in text
    assert "GTFS_RT_KEY" not in text and "OPENAI_API_KEY" not in text


def test_schedule_enablement_requires_other_gates_and_bounded_dates(template):
    values = {**params(), "ScheduleEnabled": "true"}
    result = validate.check(template, values)
    assert result["status"] == "failed"
    future = (datetime.now(timezone.utc) + timedelta(days=2)).replace(second=0, microsecond=0)
    window = benchmark.plan(future)
    values.update(CollectionEnabled="true", QueueEnabled="true", **window["parameters"])
    assert validate.check(template, values)["status"] == "passed"
    values["BenchmarkEndUtc"] = (future + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert validate.check(template, values)["status"] == "failed"


def test_runtime_iam_separates_dispatch_worker_and_synthetic(template):
    resources = template["Resources"]
    statements = lambda name: resources[name]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    actions = lambda name: {a for s in statements(name) for a in s["Action"]}
    assert actions("SyntheticRole") == {"logs:CreateLogStream", "logs:PutLogEvents"}
    assert "ssm:GetParameter" not in actions("DispatcherRole")
    assert not any(action.startswith("iam:") for action in actions("WorkerRole"))
    assert "dynamodb:TransactWriteItems" not in actions("WorkerRole")  # IAM checks individual transaction operations.
    kms, = [s for s in statements("WorkerRole") if "kms:Decrypt" in s["Action"]]
    assert kms["Condition"]["ForAnyValue:StringEquals"]["kms:ResourceAliases"] == ["alias/aws/ssm"]
    assert "PARAMETER_ARN" in json.dumps(kms["Condition"])


def fake_build_inputs(tmp_path):
    root, dependencies = tmp_path / "repo", tmp_path / "deps"
    for name in build.SOURCES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# synthetic allowed source\r\n")
    lock = root / "infra/bronze/requirements.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_bytes(build.LOCK.read_bytes())
    (lock.parent / "template.json").write_bytes(build.TEMPLATE.read_bytes())
    for name, version in build.locked_packages(lock.read_text()).items():
        metadata = dependencies / (name.replace("-", "_") + "-" + version + ".dist-info")
        metadata.mkdir(parents=True)
        (metadata / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n")
        (metadata / "WHEEL").write_text("Wheel-Version: 1.0\nTag: py3-none-any\n")
    (root / ".env").write_text("synthetic-secret-do-not-package")
    (root / "streamlit_app.py").write_text("excluded UI")
    (dependencies / "bin").mkdir()
    (dependencies / "bin/httpx.exe").write_bytes(b"host launcher")
    return root, dependencies


def elf(machine):
    body = bytearray(64)
    body[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", body, 18, machine)
    return bytes(body)


@pytest.mark.parametrize("architecture,machine", [("x86_64", 62), ("arm64", 183)])
def test_reproducible_package_checksum_source_allowlist_and_architecture(tmp_path, architecture, machine):
    root, deps = fake_build_inputs(tmp_path)
    (deps / "extension.so").write_bytes(elf(machine))
    first = build.create_package(deps, tmp_path / "out-a", architecture=architecture, root=root)
    second = build.create_package(deps, tmp_path / "out-b", architecture=architecture, root=root)
    assert first["artifact_sha256"] == second["artifact_sha256"]
    with zipfile.ZipFile(tmp_path / "out-a/collector.zip") as archive:
        assert not any(".env" in name or "streamlit" in name or "httpx.exe" in name for name in archive.namelist())
        assert archive.read("safe_logging.py").endswith(b"\n")
        assert b"\r\n" not in archive.read("safe_logging.py")
        assert "data_collection/cloud/runtime.py" in archive.namelist()
    rendered = json.loads((tmp_path / "out-a/template.json").read_text())
    for resource in rendered["Resources"].values():
        if resource["Type"] == "AWS::Serverless::Function":
            assert resource["Properties"]["Architectures"] == [architecture]
            assert resource["Properties"]["CodeUri"] == "collector.zip"
    assert first["linux_execution_verified"] is False


@pytest.mark.parametrize("name,body", [("bad.pyd", b"MZ"), ("bad.dll", b"MZ"), ("bad.so", elf(183))])
def test_windows_and_wrong_cpu_native_files_rejected(tmp_path, name, body):
    root, deps = fake_build_inputs(tmp_path)
    (deps / name).write_bytes(body)
    with pytest.raises(ValueError, match="native|architecture"):
        build.create_package(deps, tmp_path / "bad", root=root)


def test_botocore_models_trimmed_to_collector_services(tmp_path):
    root, deps = fake_build_inputs(tmp_path)
    for service in ("s3", "ssm", "dynamodb", "sqs", "ec2", "bedrock"):
        path = deps / "botocore/data" / service / "2020-01-01/service-2.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
    (deps / "botocore/data/endpoints.json").write_text("{}")
    build.create_package(deps, tmp_path / "out", root=root)
    with zipfile.ZipFile(tmp_path / "out/collector.zip") as archive:
        assert "botocore/data/endpoints.json" in archive.namelist()
        assert any("botocore/data/s3/" in n for n in archive.namelist())
        assert not any("/ec2/" in n or "/bedrock/" in n for n in archive.namelist())


@pytest.mark.parametrize("bad", ["boto3>=1.40", "-e .", "boto3 @ https://example.invalid", "boto3==1.0"])
def test_incomplete_or_unpinned_locks_fail(bad):
    with pytest.raises(ValueError):
        build.locked_packages(bad)


def test_existing_build_not_overwritten(tmp_path):
    root, deps = fake_build_inputs(tmp_path)
    output = tmp_path / "existing"
    output.mkdir()
    (output / "collector.zip").write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        build.create_package(deps, output, root=root)
    assert (output / "collector.zip").read_bytes() == b"preserve"


def static_inputs(tmp_path):
    mapping, provenance, archive, metro = [tmp_path / name for name in ("map.json", "provenance.json", "national.zip", "metro.zip")]
    archive.write_bytes(b"synthetic national schedule")
    metro.write_bytes(b"synthetic metro schedule")
    value = MAPPING.model_copy(update={"static_feed_id": "sha256:" + sha256(metro.read_bytes()).hexdigest()})
    mapping.write_text(value.model_dump_json())
    source = {"archive_sha256": static.file_hash(archive), "nested_sha256": static.file_hash(metro), "downloaded_at_utc": None}
    review = {"review_status": "reviewed", "approval_method": "explicit_owner_message", "approved_routes": value.routes,
        "mapping_fingerprint": value.fingerprint, "source": source,
        "per_line": {"Belgrave": {"calendar_envelope_start": "2026-11-25", "calendar_envelope_end": "2027-02-28"},
                     "Lilydale": {"calendar_envelope_start": "2026-11-25", "calendar_envelope_end": "2027-02-28"}}}
    provenance.write_text(json.dumps(review))
    return {"mapping": mapping, "provenance": provenance, "archive": archive, "metro": metro, "output": tmp_path / "prepared"}


def test_static_upload_plan_preserves_approval_hashes_calendar_and_unknown_dates(tmp_path):
    inputs = static_inputs(tmp_path)
    before = {name: path.read_bytes() for name, path in inputs.items() if name != "output"}
    result = static.prepare(**inputs)
    assert result["uploaded"] is False and len(result["objects"]) == 5
    registry = json.loads((inputs["output"] / "registry.json").read_text())
    assert registry["downloaded_at_utc"] is None and registry["feed_version"] is None
    assert registry["valid_from"] == "2026-11-25" and registry["valid_to"] == "2027-02-28"
    assert registry["review_status"] == "reviewed"
    for item in result["objects"]:
        assert item["sha256"] == static.file_hash(item["local_path"])
        assert item["sha256"] in item["key"]
    assert before == {name: path.read_bytes() for name, path in inputs.items() if name != "output"}


@pytest.mark.parametrize("problem", ["unreviewed", "wrong_mapping", "changed_archive", "changed_metro", "no_explicit_approval"])
def test_static_plan_fails_closed_without_matching_reviewed_provenance(tmp_path, problem):
    inputs = static_inputs(tmp_path)
    review = json.loads(inputs["provenance"].read_text())
    if problem == "unreviewed":
        review["review_status"] = "candidate"
    elif problem == "wrong_mapping":
        review["mapping_fingerprint"] = "f" * 64
    elif problem == "no_explicit_approval":
        review["approval_method"] = "inferred"
    else:
        inputs["archive" if problem == "changed_archive" else "metro"].write_bytes(b"changed")
    inputs["provenance"].write_text(json.dumps(review))
    with pytest.raises(ValueError):
        static.prepare(**inputs)
    assert not inputs["output"].exists()


@pytest.mark.parametrize("minutes,requests", [(1, 4), (30, 120)])
def test_benchmark_plan_finite_slots_request_caps_and_no_automatic_enablement(minutes, requests):
    at = datetime(2030, 1, 1, tzinfo=timezone.utc)
    result = benchmark.plan(at, minutes=minutes)
    assert result["enabled"] is False
    assert result["max_gtfs_requests_from_schedule"] == requests
    assert result["max_unique_collection_slots"] == minutes * 2
    assert result["parameters"]["BenchmarkEndUtc"] == (at + timedelta(minutes=minutes, seconds=-1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


@pytest.mark.parametrize("minutes", [0, 31, True, 1000])
def test_benchmark_rejects_unbounded_or_invalid_duration(minutes):
    with pytest.raises(ValueError):
        benchmark.plan(datetime(2030, 1, 1, tzinfo=timezone.utc), minutes=minutes)


def test_synthetic_smoke_works_without_sdk_or_provider_and_rejects_arbitrary_payloads():
    result = synthetic.handler({"operation": "synthetic-smoke"}, None)
    assert result["status"] == "success" and result["provider_requests"] == 0
    assert [f["entities"] for f in result["feeds"]] == [200, 200]
    assert synthetic.handler({"url": "https://example.invalid"}, None)["status"] == "invalid_event"
