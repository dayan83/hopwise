"""Offline IAM and preserved-stack recovery proposal regressions."""

from copy import deepcopy
from fnmatch import fnmatchcase
from hashlib import sha256
import json
import socket

import pytest

from data_collection.deployment import iam, recovery, validate


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Recovery preparation must never contact AWS or any network")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def scope():
    return iam.Scope("123456789012")


@pytest.fixture
def template():
    return json.loads(validate.TEMPLATE.read_text())


@pytest.fixture
def stack(scope):
    return {"StackId": scope.arn("cloudformation", "stack/hopwise-bronze-research/11111111-2222-3333-4444-555555555555"),
        "StackName": scope.stack, "RoleARN": scope.execution_role,
        "StackStatus": "CREATE_FAILED", "DisableRollback": True}


@pytest.fixture
def resources(template):
    return [{"LogicalResourceId": key, "ResourceType": value["Type"],
        "PhysicalResourceId": "synthetic-" + key,
        "ResourceStatus": "CREATE_FAILED" if key == "DispatcherAsyncConfig" else "CREATE_COMPLETE"}
        for key, value in template["Resources"].items()]


@pytest.fixture
def parameters():
    return {"CollectionEnabled": "false", "QueueEnabled": "false", "ScheduleEnabled": "false",
        "ResourcePrefix": "hopwise", "EnvironmentName": "research", "LogRetentionDays": "7",
        "StaticFeedId": "synthetic-v1", "MappingSha256": "a" * 64, "StaticManifestSha256": "b" * 64}


def fingerprint(doc):
    return sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.parametrize("account,prefix,environment", [
    ("ACCOUNT_ID", "hopwise", "research"), ("123456789012", "hopwise", "research"),
    ("210987654321", "pilot", "test"),
])
def test_async_correction_is_exactly_approved_three_actions_on_one_latest_dispatcher(template, account, prefix, environment):
    scoped = iam.Scope(account, prefix=prefix, environment=environment)
    statements = iam.documents(scoped, template)["cloudformation-resources.json"]["Statement"]
    assert len(statements) == 17
    assert statements[-1] == {"Sid": "DispatcherLatestAsyncCreateReadDelete", "Effect": "Allow",
        "Action": ["lambda:PutFunctionEventInvokeConfig", "lambda:GetFunctionEventInvokeConfig", "lambda:DeleteFunctionEventInvokeConfig"],
        "Resource": f"arn:aws:lambda:ap-southeast-2:{account}:function:{prefix}-{environment}-dispatcher:$LATEST"}
    # All prior C2C statements remain protected, not just the known action names.
    before = iam.documents(iam.Scope("ACCOUNT_ID"), template)["cloudformation-resources.json"]
    before["Statement"] = before["Statement"][:16]
    assert fingerprint(before) == "9cd3beb81c72f0bce85cb57c4a466d08c0640b76ce63e887d1b6f642b1473539"
    qualified = [(action, resource) for item in statements for action in item["Action"]
        for resource in ([item["Resource"]] if isinstance(item["Resource"], str) else item["Resource"])
        if ":function:" in resource and resource.count(":") > 6]
    assert qualified == [(a, scoped.function("Dispatcher") + ":$LATEST") for a in
        ("lambda:PutFunctionEventInvokeConfig", "lambda:GetFunctionEventInvokeConfig", "lambda:DeleteFunctionEventInvokeConfig")]


def test_c3c_changes_only_the_c3a_statement_sid_and_one_qualified_config_delete_action(template):
    doc = iam.documents(iam.Scope("ACCOUNT_ID"), template)["cloudformation-resources.json"]
    current = deepcopy(doc["Statement"][-1])
    assert current["Action"].pop() == "lambda:DeleteFunctionEventInvokeConfig"
    current["Sid"] = "DispatcherLatestAsyncCreateRead"
    doc["Statement"][-1] = current
    # Frozen independently from C3A before this increment, not from the new code.
    assert fingerprint(doc) == "6e326665cbab51aaa0746970d046587a0995fa660bc6530cec9137b95cbe31f6"
    assert "lambda:DeleteFunction" not in current["Action"]
    assert "lambda:DeleteFunction" not in iam.documents(iam.Scope("ACCOUNT_ID"), template)["cloudformation-resources.json"]["Statement"][-1]["Action"]


@pytest.mark.parametrize("suffix", ["", ":1", ":LIVE", ":$LATEST-extra", ":*", ":other"])
def test_qualified_correction_does_not_match_other_versions_or_unqualified_function(scope, template, suffix):
    resource = iam.documents(scope, template)["cloudformation-resources.json"]["Statement"][-1]["Resource"]
    assert not fnmatchcase(scope.function("Dispatcher") + suffix, resource)


@pytest.mark.parametrize("label", ["Worker", "Synthetic"])
def test_qualified_correction_does_not_match_other_functions(scope, template, label):
    resource = iam.documents(scope, template)["cloudformation-resources.json"]["Statement"][-1]["Resource"]
    assert not fnmatchcase(scope.function(label) + ":$LATEST", resource)


def test_temporary_recovery_grant_requires_exact_stack_region_and_explicit_role(scope, stack):
    assert iam.recovery_policy(scope, stack["StackId"]) == {
        "Version": "2012-10-17", "Statement": [{"Sid": "RetryOnlyExistingReviewedStack", "Effect": "Allow",
            "Action": ["cloudformation:UpdateStack"], "Resource": stack["StackId"],
            "Condition": {"StringEquals": {"aws:RequestedRegion": "ap-southeast-2"},
                "ArnEquals": {"cloudformation:RoleArn": scope.execution_role}}}]}
    doc = json.dumps(iam.recovery_policy(scope, stack["StackId"]))
    assert "IfExists" not in doc
    assert "UsePreviousTemplate" not in doc  # Not an IAM-enforceable condition key.
    assert "*" not in doc
    assert "iam:PassRole" not in doc  # Existing exact service-role PassRole is reused.


@pytest.mark.parametrize("replacement", ["*", "hopwise-bronze-research", None,
    "arn:aws:cloudformation:us-east-1:123456789012:stack/hopwise-bronze-research/11111111-2222-3333-4444-555555555555",
    "arn:aws:cloudformation:ap-southeast-2:210987654321:stack/hopwise-bronze-research/11111111-2222-3333-4444-555555555555",
    "arn:aws:cloudformation:ap-southeast-2:123456789012:stack/another-stack/11111111-2222-3333-4444-555555555555",
    "arn:aws:cloudformation:ap-southeast-2:123456789012:stack/hopwise-bronze-research/*"])
def test_recovery_policy_rejects_broader_or_mismatched_targets(scope, replacement):
    with pytest.raises(ValueError, match="exact existing stack ARN"):
        iam.recovery_policy(scope, replacement)


def test_recovery_addon_does_not_change_planner_execution_denies_or_passrole(scope, stack, template):
    docs = iam.documents(scope, template)
    denies = {a for s in docs["developer-planner.json"]["Statement"] if s["Effect"] == "Deny" for a in s["Action"]}
    assert {"cloudformation:ExecuteChangeSet", "cloudformation:CreateStack", "cloudformation:UpdateStack", "cloudformation:DeleteStack"} <= denies
    assert not any("cloudformation:UpdateStack" in s["Action"] for s in docs["owner-deployment.json"]["Statement"])
    grant, = [s for s in docs["owner-deployment.json"]["Statement"] if "iam:PassRole" in s["Action"]]
    assert grant["Resource"] == scope.execution_role
    assert grant["Condition"] == {"StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}}
    before = deepcopy(docs)
    iam.recovery_policy(scope, stack["StackId"])
    assert docs == before  # Temporary addon is never included in normal bundles.


def test_corrected_inline_role_still_fits_aggregate_and_managed_recovery_fits_own_limit(scope, template, stack):
    docs = iam.documents(scope, template)
    size = lambda doc: len(json.dumps(doc, separators=(",", ":")))
    assert size(docs["cloudformation-resources.json"]) + size(docs["cloudformation-runtime-roles.json"]) == 9577
    assert size(iam.recovery_policy(scope, stack["StackId"])) < 6144


def test_reviewed_partial_inventory_is_accepted_without_network(scope, stack, resources, template):
    recovery.require_partial_state(scope, stack, resources, template)


@pytest.mark.parametrize("change", ["extra", "missing", "duplicate", "type", "pending", "second_failure", "missing_physical_id"])
def test_partial_state_rejects_inventory_or_status_discrepancies(scope, stack, resources, template, change):
    if change == "extra":
        resources.append({"LogicalResourceId": "Unexpected", "ResourceType": "AWS::Lambda::Function"})
    elif change == "missing":
        resources.pop()
    elif change == "duplicate":
        resources[-1] = resources[0]
    elif change == "type":
        resources[0]["ResourceType"] = "AWS::IAM::User"
    elif change == "pending":
        resources[0]["ResourceStatus"] = "CREATE_IN_PROGRESS"
    elif change == "second_failure":
        resources[0]["ResourceStatus"] = "CREATE_FAILED"
    else:
        resources[0].pop("PhysicalResourceId")
    with pytest.raises(ValueError):
        recovery.require_partial_state(scope, stack, resources, template)


def test_request_uses_previous_template_and_all_previous_parameters(scope, stack, parameters):
    request = recovery.prepare_request(scope, stack, parameters,
        ["CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"], "reviewed-unique-recovery-token")
    assert request["StackName"] == stack["StackId"]
    assert request["RoleARN"] == scope.execution_role
    assert request["UsePreviousTemplate"] is True
    assert request["DisableRollback"] is True and request["RetainExceptOnCreate"] is False
    assert request["Parameters"] == [{"ParameterKey": k, "UsePreviousValue": True} for k in sorted(parameters)]
    assert not {"TemplateBody", "TemplateURL", "OnFailure", "OnStackFailure", "StackPolicyBody", "StackPolicyDuringUpdateBody",
        "ResourceTypes", "DisableValidation", "NotificationARNs", "Tags"} & request.keys()


@pytest.mark.parametrize("gate", recovery.GATES)
@pytest.mark.parametrize("value", ["true", "False", False, None])
def test_enabled_unknown_or_missing_collection_gate_rejected(scope, stack, parameters, gate, value):
    parameters[gate] = value
    with pytest.raises(ValueError, match="must remain false"):
        recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), "new-token")


@pytest.mark.parametrize("field,value", [("StackStatus", "UPDATE_COMPLETE"), ("StackStatus", "UPDATE_FAILED"),
    ("StackStatus", "CREATE_IN_PROGRESS"), ("RoleARN", "arn:aws:iam::123456789012:role/unreviewed"),
    ("DisableRollback", False), ("StackName", "other-stack")])
def test_recovery_request_rejects_changed_stack_or_failure_options(scope, stack, parameters, field, value):
    stack[field] = value
    with pytest.raises(ValueError):
        recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), "new-token")


@pytest.mark.parametrize("token", ["", "bad token", "a" * 129, "-invalid", "new\ntoken", None])
def test_invalid_token_rejected(scope, stack, parameters, token):
    with pytest.raises(ValueError, match="token"):
        recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), token)


@pytest.mark.parametrize("caps", [[], ["CAPABILITY_NAMED_IAM"], ["CAPABILITY_IAM", "CAPABILITY_AUTO_EXPAND"],
    ["CAPABILITY_AUTO_EXPAND", "CAPABILITY_AUTO_EXPAND"]])
def test_changed_capabilities_rejected(scope, stack, parameters, caps):
    with pytest.raises(ValueError, match="capabilities"):
        recovery.prepare_request(scope, stack, parameters, caps, "new-token")


@pytest.mark.parametrize("status,expected", [
    ("CREATE_COMPLETE", "VERIFY_RESOURCES"), ("UPDATE_COMPLETE", "VERIFY_RESOURCES"),
    ("CREATE_IN_PROGRESS", "MONITOR_BOUNDED"), ("UPDATE_IN_PROGRESS", "MONITOR_BOUNDED"),
    ("UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", "MONITOR_BOUNDED"),
    ("CREATE_FAILED", "STOP"), ("UPDATE_FAILED", "STOP"), ("UPDATE_ROLLBACK_IN_PROGRESS", "STOP"),
    ("UPDATE_ROLLBACK_COMPLETE", "STOP"), ("ROLLBACK_FAILED", "STOP"), ("DELETE_COMPLETE", "STOP"),
    (None, "STOP"), ("unrecognized", "STOP"),
])
def test_recovery_status_handling_accepts_real_update_completion_and_stops_safely(status, expected):
    assert recovery.status_action(status) == expected


@pytest.mark.parametrize("status", ["CREATE_COMPLETE", "UPDATE_COMPLETE"])
def test_completion_needs_all_resources_and_actual_async_config(scope, stack, resources, template, status):
    old = deepcopy(resources)
    stack["StackStatus"] = status
    for r in resources:
        r["ResourceStatus"] = "CREATE_COMPLETE"
    config = {"FunctionArn": scope.function("Dispatcher") + ":$LATEST",
        "MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": 60}
    recovery.require_completed_resources(scope, stack, resources, template, old, config)
    # Stack completion alone cannot establish disabled triggers or runtime safety.
    with pytest.raises(ValueError, match="async configuration"):
        recovery.require_completed_resources(scope, stack, resources, template, old, {})


@pytest.mark.parametrize("defect", ["replacement", "failed_resource", "wrong_qualifier", "retries", "age", "boolean_retries"])
def test_post_recovery_acceptance_rejects_replacement_or_unverified_configuration(scope, stack, resources, template, defect):
    old = deepcopy(resources)
    stack["StackStatus"] = "UPDATE_COMPLETE"
    for r in resources:
        r["ResourceStatus"] = "UPDATE_COMPLETE"
    config = {"FunctionArn": scope.function("Dispatcher") + ":$LATEST",
        "MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": 60}
    if defect == "replacement":
        resources[0]["PhysicalResourceId"] = "unexpected-replacement"
    elif defect == "failed_resource":
        resources[0]["ResourceStatus"] = "CREATE_FAILED"
    elif defect == "wrong_qualifier":
        config["FunctionArn"] = scope.function("Dispatcher") + ":1"
    elif defect == "retries":
        config["MaximumRetryAttempts"] = 2
    elif defect == "boolean_retries":
        config["MaximumRetryAttempts"] = False
    else:
        config["MaximumEventAgeInSeconds"] = 3600
    with pytest.raises(ValueError):
        recovery.require_completed_resources(scope, stack, resources, template, old, config)


def failed_delete_state(stack, resources):
    stack["StackStatus"] = "UPDATE_FAILED"
    for row in resources:
        if row["LogicalResourceId"] == "DispatcherAsyncConfig":
            row["ResourceStatus"] = "DELETE_FAILED"


def test_second_recovery_requires_explicit_state_baseline_and_preserves_old_default(scope, stack, resources, template):
    previous = deepcopy(resources)
    failed_delete_state(stack, resources)
    with pytest.raises(ValueError, match="CREATE_FAILED"):
        recovery.require_partial_state(scope, stack, resources, template)
    recovery.require_partial_state(scope, stack, resources, template,
        baseline="failed-async-delete", previous_resources=previous)
    with pytest.raises(ValueError, match="recorded original"):
        recovery.require_partial_state(scope, stack, resources, template, baseline="failed-async-delete")


@pytest.mark.parametrize("stack_status,async_status", [
    ("CREATE_FAILED", "DELETE_FAILED"), ("UPDATE_FAILED", "CREATE_FAILED"),
    ("UPDATE_IN_PROGRESS", "DELETE_FAILED"), ("UPDATE_FAILED", "DELETE_IN_PROGRESS"),
    ("UPDATE_ROLLBACK_FAILED", "DELETE_FAILED"), ("UPDATE_COMPLETE", "CREATE_COMPLETE"),
])
def test_second_recovery_rejects_other_failure_or_active_combinations(scope, stack, resources, template, stack_status, async_status):
    previous = deepcopy(resources)
    stack["StackStatus"] = stack_status
    for row in resources:
        if row["LogicalResourceId"] == "DispatcherAsyncConfig":
            row["ResourceStatus"] = async_status
    with pytest.raises(ValueError):
        recovery.require_partial_state(scope, stack, resources, template,
            baseline="failed-async-delete", previous_resources=previous)


@pytest.mark.parametrize("change", ["physical_id", "additional_failure", "pending", "previous_missing"])
def test_second_recovery_rejects_changes_to_original_successful_resources(scope, stack, resources, template, change):
    previous = deepcopy(resources)
    failed_delete_state(stack, resources)
    if change == "physical_id":
        resources[0]["PhysicalResourceId"] = "replacement"
    elif change == "additional_failure":
        resources[0]["ResourceStatus"] = "UPDATE_FAILED"
    elif change == "pending":
        resources[0]["ResourceStatus"] = "UPDATE_IN_PROGRESS"
    else:
        previous.pop()
    with pytest.raises(ValueError):
        recovery.require_partial_state(scope, stack, resources, template,
            baseline="failed-async-delete", previous_resources=previous)


def test_second_recovery_request_uses_new_token_without_loosening_original_state_gate(scope, stack, parameters):
    stack["StackStatus"] = "UPDATE_FAILED"
    consumed = ("old-create-token", "consumed-first-recovery-token")
    with pytest.raises(ValueError, match="CREATE_FAILED"):
        recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), "second-recovery")
    request = recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), "second-recovery",
        baseline="failed-async-delete", consumed_tokens=consumed)
    assert request["UsePreviousTemplate"] is True
    assert request["DisableRollback"] is True
    assert request["RetainExceptOnCreate"] is False
    assert request["ClientRequestToken"] not in consumed
    assert all(x["UsePreviousValue"] is True and "ParameterValue" not in x for x in request["Parameters"])
    assert not {"TemplateBody", "TemplateURL", "StackPolicyBody", "StackPolicyDuringUpdateBody"} & request.keys()
    for token in consumed:
        with pytest.raises(ValueError, match="consumed"):
            recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), token,
                baseline="failed-async-delete", consumed_tokens=consumed)


@pytest.mark.parametrize("baseline", ["", "any-failure", "UPDATE_FAILED", "failed-async-delete-guess"])
def test_unreviewed_failure_baseline_rejected(scope, stack, resources, template, parameters, baseline):
    with pytest.raises(ValueError, match="explicitly reviewed"):
        recovery.require_partial_state(scope, stack, resources, template, baseline=baseline)
    with pytest.raises(ValueError, match="explicitly reviewed"):
        recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), "new-token", baseline=baseline)


def test_native_original_baseline_is_explicit_and_does_not_accept_old_sam_original(template):
    historical_original = deepcopy(template)
    effective = deepcopy(template)
    effective.pop("Transform", None)
    assert historical_original != effective
    recovery.require_template_baseline(deepcopy(effective), deepcopy(effective), effective)
    with pytest.raises(ValueError, match="Both stages"):
        recovery.require_template_baseline(historical_original, effective, effective)


@pytest.mark.parametrize("value", [None, {}, [], {"Resources": {}}])
def test_missing_or_empty_baseline_never_passes_even_if_all_stages_equal(value):
    with pytest.raises(ValueError, match="complete reviewed"):
        recovery.require_template_baseline(value, value, value)


def test_second_recovery_requires_explicit_consumed_token_history(scope, stack, parameters):
    stack["StackStatus"] = "UPDATE_FAILED"
    with pytest.raises(ValueError, match="consumed request tokens"):
        recovery.prepare_request(scope, stack, parameters, list(recovery.CAPABILITIES), "new-token",
            baseline="failed-async-delete")


@pytest.mark.parametrize("change", ["condition", "role_policy", "retention", "artifact_version", "disabled_gate", "logical_id"])
@pytest.mark.parametrize("stage", ["Original", "Processed"])
def test_substantive_template_differences_are_not_hidden_by_native_baseline(template, change, stage):
    original, processed = deepcopy(template), deepcopy(template)
    changed = original if stage == "Original" else processed
    if change == "condition":
        changed["Conditions"]["NewUnreviewedCondition"] = True
    elif change == "role_policy":
        changed["Resources"]["WorkerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].append(
            {"Effect": "Allow", "Action": "iam:*", "Resource": "*"})
    elif change == "retention":
        changed["Resources"]["WorkerLogGroup"]["Properties"]["RetentionInDays"] = 1
    elif change == "artifact_version":
        changed["Resources"]["WorkerFunction"]["Properties"]["CodeUri"] = "different-code.zip"
    elif change == "disabled_gate":
        changed["Parameters"]["CollectionEnabled"]["Default"] = "true"
    else:
        changed["Resources"]["ExtraFunction"] = deepcopy(changed["Resources"]["WorkerFunction"])
    with pytest.raises(ValueError, match="reviewed effective"):
        recovery.require_template_baseline(original, processed, template)


def test_resource_not_found_failure_is_not_treated_as_success(scope, stack, resources, template):
    stack["StackStatus"] = "UPDATE_FAILED"
    stack["StackStatusReason"] = "Provider reported NotFound during failed-resource cleanup"
    assert recovery.status_action(stack["StackStatus"]) == "STOP"
    with pytest.raises(ValueError, match="not completed"):
        recovery.require_completed_resources(scope, stack, resources, template, resources, {})
