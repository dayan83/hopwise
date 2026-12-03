"""Offline checks for the one-resource normal UPDATE proposal. No AWS client.

Saved evidence validates a local proposal only. A future creation needs fresh
reads and owner approval; execution needs separate approval of the actual diff.
"""

from copy import deepcopy
from hashlib import sha256
import json
import re

from data_collection.deployment.iam import existing_stack_arn
from data_collection.deployment.recovery import CAPABILITIES, GATES


ASYNC_ID = "DispatcherAsyncConfig"
ASYNC_RESOURCE = {
    "Type": "AWS::Lambda::EventInvokeConfig",
    "Condition": "Sydney",
    "Properties": {
        "FunctionName": {"Ref": "DispatcherFunction"},
        "Qualifier": "$LATEST",
        "MaximumRetryAttempts": 0,
        "MaximumEventAgeInSeconds": 60,
    },
}


def canonical_sha256(template):
    return sha256(json.dumps(template, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require_template_difference(current, desired, approved_sha256):
    """The reviewed full-body hash pins every definition and attribute."""
    if (canonical_sha256(desired) != approved_sha256
            or len(desired.get("Resources", {})) != 23
            or "Transform" in desired or "Globals" in desired
            or desired["Resources"].get(ASYNC_ID) != ASYNC_RESOURCE):
        raise ValueError("Require the complete approved native 23-resource template")
    reduced = deepcopy(desired)
    del reduced["Resources"][ASYNC_ID]
    if current != reduced:
        raise ValueError("Current template must omit only DispatcherAsyncConfig")


def require_stable_state(scope, stack, resources, current, previous_resources, expected_parameters):
    existing_stack_arn(scope, stack.get("StackId"))
    if (stack.get("StackName") != scope.stack or stack.get("RoleARN") != scope.execution_role
            or stack.get("StackStatus") != "UPDATE_COMPLETE"):
        raise ValueError("Require the existing stable UPDATE_COMPLETE stack and service role")
    rows = {r["LogicalResourceId"]: r for r in resources}
    previous = {r["LogicalResourceId"]: r for r in previous_resources}
    if (len(resources) != 22 or len(rows) != 22 or set(rows) != set(current["Resources"])
            or not set(rows) <= set(previous)):
        raise ValueError("Require all original 22 resource identities, with none added or missing")
    for key, row in rows.items():
        if (row.get("ResourceType") != current["Resources"][key]["Type"]
                or row.get("ResourceStatus") != "CREATE_COMPLETE"
                or previous[key].get("ResourceStatus") != "CREATE_COMPLETE"
                or not row.get("PhysicalResourceId")
                or row["PhysicalResourceId"] != previous[key].get("PhysicalResourceId")):
            raise ValueError("Original resource type, physical ID or stable status changed")
    parameters = stack.get("Parameters", [])
    actual = {p["ParameterKey"]: p.get("ParameterValue") for p in parameters}
    if (len(parameters) != 17 or len(actual) != 17 or actual != expected_parameters
            or set(actual) != set(current["Parameters"])
            or not all(actual.get(gate) == "false" for gate in GATES)):
        raise ValueError("Preserve all 17 reviewed parameter values and disabled gates")
    if len(stack.get("Capabilities", [])) != 2 or set(stack["Capabilities"]) != CAPABILITIES:
        raise ValueError("Preserve both reviewed capabilities")


def prepare_request(scope, stack, current, desired_body, resources, previous_resources,
                    expected_parameters, *, approved_sha256, change_set_name, client_token,
                    consumed_tokens, used_names):
    """CreateChangeSet input only: explicit native body, UPDATE, previous values."""
    if not isinstance(desired_body, str) or not 1 <= len(desired_body.encode("utf-8")) <= 51200:
        raise ValueError("TemplateBody must fit the 51,200-byte API limit")
    desired = json.loads(desired_body)
    require_template_difference(current, desired, approved_sha256)
    require_stable_state(scope, stack, resources, current, previous_resources, expected_parameters)
    if (not isinstance(change_set_name, str)
            or not re.fullmatch(r"[A-Za-z][-A-Za-z0-9]{0,127}", change_set_name)
            or change_set_name in used_names):
        raise ValueError("Use a new valid change-set name")
    if (not isinstance(client_token, str)
            or not re.fullmatch(r"[A-Za-z0-9][-A-Za-z0-9]{0,127}", client_token)
            or client_token in consumed_tokens):
        raise ValueError("Use a new valid client token; never reuse a consumed token")
    return {
        "StackName": stack["StackId"], "ChangeSetName": change_set_name,
        "ChangeSetType": "UPDATE", "TemplateBody": desired_body,
        "Parameters": [{"ParameterKey": key, "UsePreviousValue": True}
                       for key in sorted(expected_parameters)],
        "Capabilities": sorted(stack["Capabilities"]), "RoleARN": scope.execution_role,
        "ClientToken": client_token, "DisableValidation": False,
        "IncludeNestedStacks": False, "ImportExistingResources": False,
        "Description": "Restore only the reviewed dispatcher async retry safeguard; all collection gates remain false.",
    }


def require_one_addition(change_set, *, stack_arn, change_set_name):
    """Check the complete future DescribeChangeSet response, never execute it.

    This diff check does not replace the separate parameter, role, template,
    validation-event and physical-configuration acceptance checks.
    """
    if (change_set.get("StackId") != stack_arn
            or change_set.get("ChangeSetName") != change_set_name
            or change_set.get("Status") != "CREATE_COMPLETE"
            or change_set.get("ExecutionStatus") != "AVAILABLE"
            or change_set.get("NextToken")):
        raise ValueError("Require the exact available change set and a complete unpaginated diff")
    changes = change_set.get("Changes", [])
    if len(changes) != 1 or changes[0].get("Type") != "Resource":
        raise ValueError("Expected exactly one resource addition")
    resource = changes[0].get("ResourceChange", {})
    if (resource.get("Action") != "Add" or resource.get("LogicalResourceId") != ASYNC_ID
            or resource.get("ResourceType") != ASYNC_RESOURCE["Type"]
            or resource.get("Replacement") not in (None, "False")):
        raise ValueError("Only Add DispatcherAsyncConfig is acceptable; no modifications or replacements")
