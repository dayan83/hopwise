"""Synthetic, network-blocked checks for local normal change-set preparation."""

from copy import deepcopy
import json
import socket

import pytest

from data_collection.deployment import iam, reconciliation as checks, validate


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Local reconciliation must not contact AWS or another network")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def evidence():
    # Native synthetic template, not dependent on ignored owner evidence files.
    desired = json.loads(validate.TEMPLATE.read_text())
    desired.pop("Transform")
    desired.pop("Globals", None)
    for resource in desired["Resources"].values():
        if resource["Type"] == "AWS::Serverless::Function":
            resource["Type"] = "AWS::Lambda::Function"
    scope = iam.Scope("123456789012")
    current = deepcopy(desired)
    del current["Resources"][checks.ASYNC_ID]
    parameters = {k: str(v.get("Default", "synthetic")) for k, v in desired["Parameters"].items()}
    parameters.update({gate: "false" for gate in checks.GATES})
    resources = [{"LogicalResourceId": k, "ResourceType": v["Type"],
        "PhysicalResourceId": "synthetic-" + k, "ResourceStatus": "CREATE_COMPLETE"}
        for k, v in current["Resources"].items()]
    stack = {"StackId": scope.arn("cloudformation", "stack/hopwise-bronze-research/11111111-2222-3333-4444-555555555555"),
        "StackName": scope.stack, "RoleARN": scope.execution_role, "StackStatus": "UPDATE_COMPLETE",
        "Parameters": [{"ParameterKey": k, "ParameterValue": v} for k, v in parameters.items()],
        "Capabilities": sorted(checks.CAPABILITIES), "DisableRollback": True}
    return dict(scope=scope, stack=stack, current=current, desired_body=json.dumps(desired),
        resources=resources, previous_resources=deepcopy(resources), expected_parameters=parameters,
        approved_sha256=checks.canonical_sha256(desired), change_set_name="bronze-normal-update-new",
        client_token="new-create-token", consumed_tokens=["old-consumed-token"], used_names=["old-change-set"])


def test_normal_update_request_preserves_parameters_and_does_not_execute(evidence):
    request = checks.prepare_request(**evidence)
    assert request["ChangeSetType"] == "UPDATE"
    assert request["StackName"] == evidence["stack"]["StackId"]
    assert request["TemplateBody"] == evidence["desired_body"]
    assert len(request["Parameters"]) == 17
    assert all(p == {"ParameterKey": p["ParameterKey"], "UsePreviousValue": True} for p in request["Parameters"])
    assert request["DisableValidation"] is False
    assert request["IncludeNestedStacks"] is request["ImportExistingResources"] is False
    assert not {"UsePreviousTemplate", "TemplateURL", "OnStackFailure", "DisableRollback",
                "ClientRequestToken", "DeploymentMode", "DeploymentConfig", "ResourcesToImport"} & request.keys()


@pytest.mark.parametrize("field,value", [
    ("client_token", "old-consumed-token"), ("client_token", ""), ("client_token", "bad/token"),
    ("client_token", "a" * 129), ("change_set_name", "old-change-set"),
    ("change_set_name", "bad_name"), ("change_set_name", "1bad"),
    ("desired_body", " " * 51201), ("approved_sha256", "0" * 64),
])
def test_rejects_invalid_or_consumed_proposals(evidence, field, value):
    evidence[field] = value
    with pytest.raises(ValueError):
        checks.prepare_request(**evidence)


@pytest.mark.parametrize("status", ["UPDATE_FAILED", "CREATE_FAILED", "UPDATE_IN_PROGRESS", "UPDATE_ROLLBACK_COMPLETE"])
def test_requires_stable_saved_update_complete_state(evidence, status):
    evidence["stack"]["StackStatus"] = status
    with pytest.raises(ValueError):
        checks.prepare_request(**evidence)


@pytest.mark.parametrize("mutation", ["existing_definition", "missing_other", "extra_top_level", "async_present"])
def test_rejects_any_other_current_template_difference(evidence, mutation):
    current = evidence["current"]
    if mutation == "existing_definition":
        current["Resources"]["DispatcherFunction"]["Properties"]["Description"] = "changed"
    elif mutation == "missing_other":
        del current["Resources"]["DispatcherFunction"]
    elif mutation == "extra_top_level":
        current["Metadata"]["Unexpected"] = True
    else:
        current["Resources"][checks.ASYNC_ID] = deepcopy(checks.ASYNC_RESOURCE)
    with pytest.raises(ValueError):
        checks.prepare_request(**evidence)


@pytest.mark.parametrize("property,value", [
    ("Qualifier", "LIVE"), ("MaximumRetryAttempts", 1), ("MaximumEventAgeInSeconds", 120),
    ("FunctionName", {"Ref": "WorkerFunction"}),
])
def test_rejects_changed_async_properties_even_with_recomputed_hash(evidence, property, value):
    desired = json.loads(evidence["desired_body"])
    desired["Resources"][checks.ASYNC_ID]["Properties"][property] = value
    evidence.update(desired_body=json.dumps(desired), approved_sha256=checks.canonical_sha256(desired))
    with pytest.raises(ValueError):
        checks.prepare_request(**evidence)


@pytest.mark.parametrize("mutation", ["gate", "other_parameter", "missing_parameter", "duplicate_parameter", "role", "capability", "physical_id", "resource_status", "missing_resource", "wrong_stack"])
def test_rejects_saved_state_drift(evidence, mutation):
    stack = evidence["stack"]
    if mutation in {"gate", "other_parameter"}:
        key = "CollectionEnabled" if mutation == "gate" else "WorkerTimeout"
        next(p for p in stack["Parameters"] if p["ParameterKey"] == key)["ParameterValue"] = "changed"
    elif mutation == "missing_parameter":
        stack["Parameters"].pop()
    elif mutation == "duplicate_parameter":
        stack["Parameters"][-1] = stack["Parameters"][0]
    elif mutation == "role":
        stack["RoleARN"] += "-other"
    elif mutation == "capability":
        stack["Capabilities"].pop()
    elif mutation == "physical_id":
        evidence["resources"][0]["PhysicalResourceId"] += "-replacement"
    elif mutation == "resource_status":
        evidence["resources"][0]["ResourceStatus"] = "DELETE_SKIPPED"
    elif mutation == "missing_resource":
        evidence["resources"].pop()
    else:
        stack["StackId"] = stack["StackId"].replace("research/", "other/")
    with pytest.raises(ValueError):
        checks.prepare_request(**evidence)


@pytest.fixture
def future_change_set(evidence):
    return {"StackId": evidence["stack"]["StackId"], "ChangeSetName": evidence["change_set_name"],
        "Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE", "Changes": [{"Type": "Resource",
        "ResourceChange": {"Action": "Add", "LogicalResourceId": checks.ASYNC_ID,
            "ResourceType": "AWS::Lambda::EventInvokeConfig"}}]}


def accept(evidence, future_change_set):
    checks.require_one_addition(future_change_set, stack_arn=evidence["stack"]["StackId"],
        change_set_name=evidence["change_set_name"])


def test_one_add_only_acceptance(evidence, future_change_set):
    accept(evidence, future_change_set)


@pytest.mark.parametrize("field,value", [("Action", "Modify"), ("Action", "Remove"),
    ("LogicalResourceId", "DispatcherFunction"), ("ResourceType", "AWS::Lambda::Function"),
    ("Replacement", "True"), ("Replacement", "Conditional")])
def test_rejects_unexpected_aws_resource_diff(evidence, future_change_set, field, value):
    future_change_set["Changes"][0]["ResourceChange"][field] = value
    with pytest.raises(ValueError):
        accept(evidence, future_change_set)


@pytest.mark.parametrize("mutation", ["extra_function_change", "empty", "pagination", "unavailable", "wrong_stack", "wrong_name", "failed_validation"])
def test_rejects_incomplete_or_unavailable_future_change_set(evidence, future_change_set, mutation):
    if mutation == "extra_function_change":
        future_change_set["Changes"].append({"Type": "Resource", "ResourceChange": {
            "Action": "Modify", "LogicalResourceId": "DispatcherFunction", "ResourceType": "AWS::Lambda::Function"}})
    elif mutation == "empty":
        future_change_set["Changes"] = []
    else:
        field, value = {"pagination": ("NextToken", "more"), "unavailable": ("ExecutionStatus", "EXECUTE_IN_PROGRESS"),
            "wrong_stack": ("StackId", "other"), "wrong_name": ("ChangeSetName", "other"),
            "failed_validation": ("Status", "FAILED")}[mutation]
        future_change_set[field] = value
    with pytest.raises(ValueError):
        accept(evidence, future_change_set)
