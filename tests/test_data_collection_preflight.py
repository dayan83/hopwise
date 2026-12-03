"""Local deployment proposals; no AWS calls or credential access."""

from copy import deepcopy
from fnmatch import fnmatchcase
from hashlib import sha256
import json
from pathlib import Path
import socket

import pytest

from data_collection.deployment import iam, publish_plan, validate


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Preflight proposal tests must remain offline")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def template():
    return json.loads(validate.TEMPLATE.read_text())


@pytest.fixture
def proposals(template):
    return iam.documents(iam.Scope("123456789012"), template)


def statements(document, effect="Allow"):
    return [s for s in document["Statement"] if s["Effect"] == effect]


def actions(document, effect="Allow"):
    return {a for s in statements(document, effect) for a in s["Action"]}


@pytest.mark.parametrize("label", iam.LABELS)
def test_runtime_boundary_matches_actual_inline_grants_and_exact_named_role(template, proposals, label):
    scope = iam.Scope("123456789012")
    role = template["Resources"][label + "Role"]
    props = role["Properties"]
    assert iam.resolve_runtime(props["PermissionsBoundary"], scope) == scope.boundary(label)
    assert iam.resolve_runtime(props["RoleName"], scope) == scope.role(label).split("role/")[1]
    assert proposals[label.lower() + "-boundary.json"]["Statement"] == iam.resolve_runtime(
        props["Policies"][0]["PolicyDocument"]["Statement"], scope)
    assert role["DeletionPolicy"] == role["UpdateReplacePolicy"] == "Retain"
    assert not any(a.startswith(("iam:", "cloudformation:")) for a in actions(proposals[label.lower() + "-boundary.json"]))


def test_planner_cannot_execute_its_own_change_set_or_mutate_iam(proposals):
    planner = proposals["developer-planner.json"]
    assert "cloudformation:CreateChangeSet" in actions(planner)
    assert "cloudformation:ExecuteChangeSet" not in actions(planner)
    assert {"cloudformation:ExecuteChangeSet", "cloudformation:CreateStack", "cloudformation:UpdateStack",
            "cloudformation:DeleteStack", "iam:PutUserPolicy", "iam:CreateRole", "iam:CreatePolicyVersion",
            "iam:DeleteRolePermissionsBoundary", "sts:AssumeRole"} <= actions(planner, "Deny")
    prepare, = [s for s in statements(planner) if "cloudformation:CreateChangeSet" in s["Action"]]
    assert prepare["Resource"].endswith("stack/hopwise-bronze-research/*")
    assert prepare["Condition"]["ArnEquals"]["cloudformation:RoleArn"].endswith("role/hopwise-research-cloudformation")
    assert "cloudformation:ExecuteChangeSet" in actions(proposals["owner-deployment.json"])
    assert "cloudformation:ExecuteChangeSet" not in actions(proposals["owner-deployment.json"], "Deny")


@pytest.mark.parametrize("account,prefix,environment", [
    ("ACCOUNT_ID", "hopwise", "research"),
    ("123456789012", "hopwise", "research"),
    ("210987654321", "pilot", "test"),
])
def test_sam_expansion_permission_is_only_the_approved_aws_owned_sydney_transform(template, account, prefix, environment):
    docs = iam.documents(iam.Scope(account, prefix=prefix, environment=environment), template)
    resource_policy = docs["cloudformation-resources.json"]
    sam, = [s for s in statements(resource_policy) if s["Sid"] == "AllowReviewedSydneySAMTransform"]
    assert sam == {
        "Sid": "AllowReviewedSydneySAMTransform", "Effect": "Allow",
        "Action": ["cloudformation:CreateChangeSet"],
        "Resource": "arn:aws:cloudformation:ap-southeast-2:aws:transform/Serverless-2016-10-31",
    }
    # No customer-account substitution, other regions/transforms, wildcard or
    # stack execution is permitted by this new execution-role statement.
    assert {a for a in actions(resource_policy) if a.startswith("cloudformation:")} == {
        "cloudformation:CreateChangeSet"}
    assert all("AllowReviewedSydneySAMTransform" not in json.dumps(doc)
        for name, doc in docs.items() if name != "cloudformation-resources.json")


def test_sam_correction_preserves_every_previously_reviewed_resource_policy_statement(template):
    doc = iam.documents(iam.Scope("ACCOUNT_ID"), template)["cloudformation-resources.json"]
    # C2C appends separate metadata-read statements after the complete C2A policy.
    before = {"Version": doc["Version"], "Statement": deepcopy(doc["Statement"][:14])}
    added = before["Statement"].pop()
    assert added["Sid"] == "AllowReviewedSydneySAMTransform"
    # Independent fingerprint of the complete thirteen-statement policy reviewed
    # before 21B.3C.2A; do not recompute this expectation from the new generator.
    digest = sha256(json.dumps(before, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert digest == "ba3aeb0c2025bbd9891d4aab77062e53d6b761468ebbf25922bf706f18753c29"


@pytest.mark.parametrize("account,prefix,environment", [
    ("ACCOUNT_ID", "hopwise", "research"),
    ("123456789012", "hopwise", "research"),
    ("210987654321", "pilot", "test"),
])
def test_loggroup_metadata_additions_have_exact_named_arns_and_sydney_listing_scope(template, account, prefix, environment):
    docs = iam.documents(iam.Scope(account, prefix=prefix, environment=environment), template)
    added = docs["cloudformation-resources.json"]["Statement"][14:16]
    assert added == [
        {"Sid": "ReadNamedLogDataProtectionPolicy", "Effect": "Allow",
         "Action": ["logs:GetDataProtectionPolicy"],
         "Resource": [f"arn:aws:logs:ap-southeast-2:{account}:log-group:/aws/lambda/{prefix}-{environment}-{label}:*"
                      for label in ("dispatcher", "worker", "synthetic")]},
        {"Sid": "ReadSydneyLogPolicyMetadata", "Effect": "Allow",
         "Action": ["logs:DescribeIndexPolicies", "logs:DescribeResourcePolicies"], "Resource": "*",
         "Condition": {"StringEquals": {"aws:RequestedRegion": "ap-southeast-2"}}},
    ]
    for name, doc in docs.items():
        if name != "cloudformation-resources.json":
            assert not {"logs:GetDataProtectionPolicy", "logs:DescribeIndexPolicies", "logs:DescribeResourcePolicies"} & actions(doc)


def test_c2c_adds_only_three_reads_after_the_complete_unchanged_c2a_policy(template):
    doc = iam.documents(iam.Scope("ACCOUNT_ID"), template)["cloudformation-resources.json"]
    # The later C3A correction is guarded independently; preserve C2C's delta.
    assert len(doc["Statement"][:16]) == 16
    before = {"Version": doc["Version"], "Statement": doc["Statement"][:14]}
    # Independently recorded fingerprint of the fourteen-statement C2A policy.
    assert sha256(json.dumps(before, sort_keys=True, separators=(",", ":")).encode()).hexdigest() == (
        "322a181547e27610ea01e90795fcdfefb8d7dd7204d895aae465f23f88980d35")
    added = {a for s in doc["Statement"][14:16] for a in s["Action"]}
    assert added == {"logs:GetDataProtectionPolicy", "logs:DescribeIndexPolicies", "logs:DescribeResourcePolicies"}
    assert not added & {"logs:GetLogEvents", "logs:FilterLogEvents", "logs:Unmask", "logs:TagLogGroup",
        "logs:ListTagsLogGroup", "logs:PutDataProtectionPolicy", "logs:DeleteDataProtectionPolicy",
        "logs:CreateLogDelivery", "logs:DeleteLogGroup"}


@pytest.mark.parametrize("suffix", ["dispatcher-extra", "worker-other", "synthetic2", "unrelated"])
def test_data_protection_resource_patterns_do_not_match_other_log_groups(proposals, suffix):
    statement, = [s for s in proposals["cloudformation-resources.json"]["Statement"]
                  if s["Sid"] == "ReadNamedLogDataProtectionPolicy"]
    wrong = f"arn:aws:logs:ap-southeast-2:123456789012:log-group:/aws/lambda/hopwise-research-{suffix}:*"
    assert not any(fnmatchcase(wrong, pattern) for pattern in statement["Resource"])
    assert all(not fnmatchcase(pattern.replace("ap-southeast-2", "us-east-1"), allowed)
        for pattern in statement["Resource"] for allowed in statement["Resource"])


def test_every_pass_role_is_exact_and_restricted_to_the_intended_service(proposals):
    expected = {iam.Scope("123456789012").execution_role: "cloudformation.amazonaws.com"}
    expected.update({iam.Scope("123456789012").role(label): "lambda.amazonaws.com" for label in ("Dispatcher", "Worker", "Synthetic")})
    expected[iam.Scope("123456789012").role("Scheduler")] = "scheduler.amazonaws.com"
    for doc in proposals.values():
        for item in statements(doc):
            if "iam:PassRole" not in item["Action"]:
                continue
            resources = item["Resource"] if isinstance(item["Resource"], list) else [item["Resource"]]
            for resource in resources:
                assert "*" not in resource
                assert item["Condition"]["StringEquals"]["iam:PassedToService"] == expected[resource]


def test_cfn_cannot_edit_itself_boundaries_or_other_roles(proposals):
    role_policy = proposals["cloudformation-runtime-roles.json"]
    for label in iam.LABELS:
        item, = [s for s in statements(role_policy) if s["Sid"] == "Bounded" + label + "Role"]
        assert item["Resource"] == iam.Scope("123456789012").role(label)
        assert item["Condition"]["ArnEquals"]["iam:PermissionsBoundary"] == iam.Scope("123456789012").boundary(label)
    assert {"iam:DeleteRolePermissionsBoundary", "iam:CreatePolicyVersion"} <= actions(role_policy, "Deny")
    assert not {"iam:UpdateAssumeRolePolicy", "iam:AttachRolePolicy", "iam:DeleteRole", "iam:CreatePolicy"} & actions(role_policy)
    assert iam.Scope("123456789012").execution_role not in json.dumps(statements(role_policy))
    assert proposals["cloudformation-trust.json"]["Statement"] == [{
        "Effect": "Allow", "Principal": {"Service": "cloudformation.amazonaws.com"}, "Action": "sts:AssumeRole"}]


def test_no_historical_deletes_and_live_worker_invoke_not_granted_initially(proposals):
    for name, doc in proposals.items():
        if name.endswith("-boundary.json") or name in {"cloudformation-trust.json", "artifact-bucket-policy.json"}:
            continue
        assert not {"s3:DeleteObject", "s3:DeleteObjectVersion", "s3:DeleteBucket", "dynamodb:DeleteTable", "dynamodb:DeleteItem"} & actions(doc)
    ops = proposals["owner-operations.json"]
    invoke, = [s for s in statements(ops) if "lambda:InvokeFunction" in s["Action"]]
    assert invoke["Resource"].endswith("-synthetic")
    assert proposals["live-smoke-addon.json"]["Statement"][0]["Resource"].endswith("-worker")
    control, = [s for s in statements(ops) if s["Sid"] == "ControlOnly"]
    assert control["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"] == ["control"]
    assert "ssm:GetParameter" not in actions(ops)


def test_mapping_create_requires_wildcard_but_function_condition_limits_it(proposals):
    document = proposals["cloudformation-resources.json"]
    create, = [s for s in statements(document) if "lambda:CreateEventSourceMapping" in s["Action"]]
    assert create["Resource"] == "*"
    assert create["Condition"]["ArnEquals"]["lambda:FunctionArn"].endswith("-worker")
    tags, = [s for s in statements(document) if s["Sid"] == "MappingTags"]
    assert set(tags["Action"]) == {"lambda:ListTags", "lambda:TagResource", "lambda:UntagResource"}
    assert tags["Resource"].endswith(":event-source-mapping:*")
    assert "Condition" not in tags  # These APIs do not support lambda:FunctionArn.


def test_shutdown_permissions_do_not_require_function_concurrency_changes(proposals):
    ops = proposals["owner-operations.json"]
    assert {"dynamodb:UpdateItem", "scheduler:UpdateSchedule", "lambda:UpdateEventSourceMapping"} <= actions(ops)
    assert "lambda:PutFunctionConcurrency" not in actions(ops)
    assert "lambda:PutFunctionConcurrency" not in actions(proposals["cloudformation-resources.json"])
    # Read/removal can still support CFN observation and cleanup of old settings.
    assert {"lambda:GetFunctionConcurrency", "lambda:DeleteFunctionConcurrency"} <= actions(proposals["cloudformation-resources.json"])


@pytest.mark.parametrize("label", ["Dispatcher", "Worker", "Synthetic"])
@pytest.mark.parametrize("value", [0, 1, 2, {"Ref": "SomeReservation"}])
def test_safety_checker_rejects_explicit_reservations_including_zero(template, label, value):
    template["Resources"][label + "Function"]["Properties"]["ReservedConcurrentExecutions"] = value
    assert validate.check(template)["status"] == "failed"


def test_inherited_sam_reservation_is_rejected(template):
    template["Globals"] = {"Function": {"ReservedConcurrentExecutions": 1}}
    assert validate.check(template)["status"] == "failed"


def test_no_paid_provisioned_polling(template):
    template["Resources"]["WorkerQueueMapping"]["Properties"]["ProvisionedPollerConfig"] = {"MinimumPollers": 2, "MaximumPollers": 2}
    assert validate.check(template)["status"] == "failed"


def test_quota_ten_works_without_allocating_any_reserved_concurrency(template):
    settings = {"AccountLimit": {"ConcurrentExecutions": 10, "UnreservedConcurrentExecutions": 10}}
    report = validate.check(template, account_settings=settings)
    assert report["status"] == "passed"
    details = report["account_concurrency"]
    assert details["requested_reservations"] == 0
    assert details["mapping_maximum_concurrency"] == 2
    assert details["planning_concurrency"] == 4 and details["planning_headroom"] == 6
    assert details["regional_quota"] == 10
    for label in ("Dispatcher", "Worker", "Synthetic"):
        assert "ReservedConcurrentExecutions" not in template["Resources"][label + "Function"]["Properties"]


@pytest.mark.parametrize("total,available", [(10, 3), (10, 0), (10, 11), (True, 10), (10, True), (10, "10")])
def test_account_check_fails_closed_on_invalid_or_insufficient_shared_headroom(template, total, available):
    settings = {"AccountLimit": {"ConcurrentExecutions": total, "UnreservedConcurrentExecutions": available}}
    assert validate.check(template, account_settings=settings)["status"] == "failed"


def test_missing_account_settings_fail_closed_and_cli_does_not_call_aws(template, tmp_path, capsys):
    settings = tmp_path / "settings.json"
    settings.write_text("{}")
    assert validate.main(["--account-settings", str(settings)]) == 1
    assert json.loads(capsys.readouterr().out)["account_concurrency"]["reason"] == "invalid_account_settings"
    settings.write_text(json.dumps({"AccountLimit": {"ConcurrentExecutions": 10, "UnreservedConcurrentExecutions": 10}}))
    assert validate.main(["--account-settings", str(settings)]) == 0


def test_artifact_creation_requires_conditional_sse_put_and_bucket_policy(proposals):
    put, = [s for s in statements(proposals["developer-planner.json"]) if "s3:PutObject" in s["Action"]]
    assert put["Condition"]["StringEquals"] == {"s3:x-amz-server-side-encryption": "AES256", "s3:if-none-match": "*"}
    deny = proposals["artifact-bucket-policy.json"]["Statement"]
    assert all(s["Effect"] == "Deny" for s in deny)
    assert deny[1]["Condition"]["Null"]["s3:if-none-match"] == "true"


def test_policy_sizes_fit_managed_and_combined_cfn_inline_limits(proposals):
    sizes = {name: len(json.dumps(doc, separators=(",", ":"))) for name, doc in proposals.items()}
    inline = {"cloudformation-resources.json", "cloudformation-runtime-roles.json"}
    assert max(size for name, size in sizes.items() if name not in inline) < 6144
    assert sizes["cloudformation-resources.json"] > 6144  # Valid inline; not a managed policy.
    assert sizes["cloudformation-resources.json"] + sizes["cloudformation-runtime-roles.json"] < 10240


@pytest.mark.parametrize("target", ["cloudformation-resources.json", "developer-planner.json"])
def test_bundle_rejects_oversized_role_inline_aggregate_or_managed_policy(template, tmp_path, monkeypatch, proposals, target):
    docs = deepcopy(proposals)
    docs[target]["Statement"].append(iam.statement("SizeTest", ["s3:ListBucket"],
        [f"arn:aws:s3:::synthetic-size-test-{i}" for i in range(400)]))
    monkeypatch.setattr(iam, "documents", lambda scope, template: docs)
    output = tmp_path / "oversized"
    expected = "inline policies" if target == "cloudformation-resources.json" else "managed-policy"
    with pytest.raises(ValueError, match=expected):
        iam.write_bundle(output, iam.Scope("123456789012"), template)
    assert not output.exists()  # No partially written owner-review bundle.


def test_tracked_json_proposals_are_current_account_independent_templates(template):
    expected = iam.documents(iam.Scope("ACCOUNT_ID"), template)
    for name, doc in expected.items():
        assert json.loads((iam.ROOT / "infra/bronze/iam" / name).read_text()) == doc
        assert "123456789012" not in json.dumps(doc)


def test_bundle_does_not_overwrite_and_metadata_is_proposal_only(template, tmp_path):
    output = tmp_path / "proposal"
    meta = iam.write_bundle(output, iam.Scope("123456789012"), template)
    assert meta["attached"] is False and meta["mode"] == "proposal-only"
    assert meta["account_masked"] == "********9012"
    before = {p.name: p.read_bytes() for p in output.iterdir()}
    with pytest.raises(FileExistsError):
        iam.write_bundle(output, iam.Scope("123456789012"), template)
    assert before == {p.name: p.read_bytes() for p in output.iterdir()}


@pytest.mark.parametrize("value", ["root", "123", "1234567890123", "${Account}", "12345678901\n"])
def test_invalid_identity_scope_rejected(value):
    with pytest.raises(ValueError):
        iam.Scope(value)


def test_reference_checker_distinguishes_unknown_action_scope_and_unsupported_conditions():
    reference = {"demo": {"Actions": [
        {"Name": "Read", "Resources": [], "ActionConditionKeys": []},
        {"Name": "Write", "Resources": [{"Name": "thing"}], "ActionConditionKeys": []}],
        "Resources": [{"Name": "thing", "ConditionKeys": ["demo:Scope"]}]}}
    docs = {"bad": iam.policy(iam.statement("Bad", ["demo:Read"], "arn:thing"),
        iam.statement("Unknown", ["demo:MadeUp"], "*"),
        iam.statement("Unsupported", ["demo:Write"], "arn:thing", condition={"StringEquals": {"demo:NoSuchKey": "x"}}))}
    assert {v["issue"] for v in iam.audit_references(docs, reference)["issues"]} == {
        "requires_global_resource", "unknown_action", "unsupported_condition_key"}
    good = {"good": iam.policy(iam.statement("Global", ["demo:Read"], "*", condition={"StringEquals": {"aws:RequestedRegion": "ap-southeast-2"}}),
        iam.statement("Scoped", ["demo:Write"], "arn:thing", condition={"StringEquals": {"demo:Scope": "x"}}))}
    assert iam.audit_references(good, reference)["issues"] == []


@pytest.mark.parametrize("field", ["BenchmarkStartUtc", "BenchmarkEndUtc"])
def test_partial_benchmark_dates_rejected_even_when_all_gates_off(template, field):
    values = {"StaticFeedId": "synthetic-v1", "MappingSha256": "a" * 64, "StaticManifestSha256": "b" * 64,
              field: "2030-01-01T00:00:00.000Z"}
    assert validate.check(template, values)["status"] == "failed"
    assert "BenchmarkDatesTogether" in template["Rules"]
    assert len(template["Conditions"]["HasWindow"]["Fn::And"]) == 2


@pytest.fixture
def local_build(tmp_path, template):
    (tmp_path / "collector.zip").write_bytes(b"synthetic-zip-for-checksum-only")
    for r in template["Resources"].values():
        if r["Type"] == "AWS::Serverless::Function":
            r["Properties"]["CodeUri"] = "collector.zip"
    (tmp_path / "template.json").write_text(json.dumps(template))
    manifest = {"architecture": "x86_64", "artifact_sha256": sha256((tmp_path / "collector.zip").read_bytes()).hexdigest(),
                "template_sha256": sha256((tmp_path / "template.json").read_bytes()).hexdigest()}
    (tmp_path / "build.json").write_text(json.dumps(manifest))
    return tmp_path


def test_publish_plan_pins_verified_code_to_explicit_s3_object_version(local_build):
    original = (local_build / "template.json").read_bytes()
    out = publish_plan.prepare(local_build, bucket="synthetic-artifacts", version="version-one")
    for r in out["Resources"].values():
        if r["Type"] == "AWS::Serverless::Function":
            assert r["Properties"]["CodeUri"] == {"Bucket": "synthetic-artifacts", "Key":
                "hopwise/bronze/sha256/" + out["Metadata"]["ArtifactSHA256"] + ".zip", "Version": "version-one"}
            assert r["Properties"]["Architectures"] == ["x86_64"]
    assert (local_build / "template.json").read_bytes() == original


@pytest.mark.parametrize("version", [None, "", "null", "bad\nvalue", "bad value"])
def test_unversioned_or_malformed_artifact_reference_rejected(local_build, version):
    with pytest.raises(ValueError):
        publish_plan.prepare(local_build, bucket="synthetic-artifacts", version=version)


@pytest.mark.parametrize("file", ["collector.zip", "template.json"])
def test_changed_build_rejected_before_proposing_upload_template(local_build, file):
    (local_build / file).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="checksum"):
        publish_plan.prepare(local_build, bucket="synthetic-artifacts", version="one")


def test_architecture_mismatch_rejected_even_when_local_hash_matches(local_build):
    manifest = json.loads((local_build / "build.json").read_text())
    manifest["architecture"] = "arm64"
    (local_build / "build.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="architecture"):
        publish_plan.prepare(local_build, bucket="synthetic-artifacts", version="one")


def test_pin_cli_rejects_overwriting_previous_proposal(local_build, monkeypatch):
    monkeypatch.setattr(publish_plan, "ROOT", local_build)
    output = local_build / "build/bronze/pinned.json"
    output.parent.mkdir(parents=True)
    output.write_text("owner review already saved")
    with pytest.raises(SystemExit) as result:
        publish_plan.main(["--build-dir", str(local_build), "--artifact-bucket", "synthetic-artifacts", "--artifact-version", "one", "--output", str(output)])
    assert result.value.code == 1
    assert output.read_text() == "owner review already saved"
