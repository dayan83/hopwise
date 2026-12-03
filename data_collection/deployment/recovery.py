"""Pure local checks for a reviewed preserved-stack Retry. No AWS execution.

Inputs must come from fresh, separately authorized reads before a future write.
Checking saved snapshots here establishes a proposal, not current cloud readiness.
"""

import re

from data_collection.deployment.iam import existing_stack_arn


CAPABILITIES = {"CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"}
GATES = ("CollectionEnabled", "QueueEnabled", "ScheduleEnabled")
RECOVERY_STATES = {
    "initial-create": ("CREATE_FAILED", "CREATE_FAILED"),
    "failed-async-delete": ("UPDATE_FAILED", "DELETE_FAILED"),
}


def _failure_states(baseline):
    if baseline not in RECOVERY_STATES:
        raise ValueError("Use an explicitly reviewed recovery-state baseline")
    return RECOVERY_STATES[baseline]


def _stack(scope, stack):
    existing_stack_arn(scope, stack.get("StackId"))
    if (stack.get("StackName") != scope.stack or stack.get("RoleARN") != scope.execution_role
            or stack.get("DisableRollback") is not True):
        raise ValueError("Unexpected stack name, service role or failure behaviour")


def _inventory(resources, reviewed_template):
    rows = {r["LogicalResourceId"]: r for r in resources}
    expected = reviewed_template["Resources"]
    if (len(resources) != 23 or len(rows) != 23 or set(rows) != set(expected)
            or any(r.get("ResourceType") != expected[k]["Type"] or not r.get("PhysicalResourceId")
                   for k, r in rows.items())):
        raise ValueError("Expected the exact 23-resource inventory with physical IDs")
    return rows


def require_partial_state(scope, stack, resources, reviewed_template, *, baseline="initial-create", previous_resources=None):
    _stack(scope, stack)
    stack_status, async_status = _failure_states(baseline)
    if stack.get("StackStatus") != stack_status:
        raise ValueError("Recovery preflight requires the expected " + stack_status + " state")
    rows = _inventory(resources, reviewed_template)
    if any(row.get("ResourceStatus") != (async_status if key == "DispatcherAsyncConfig" else "CREATE_COMPLETE")
           for key, row in rows.items()):
        raise ValueError("Expected 22 completed resources, only DispatcherAsyncConfig failed, none pending")
    if baseline == "failed-async-delete":
        if previous_resources is None:
            raise ValueError("Require the recorded original resources before a second recovery")
        previous = _inventory(previous_resources, reviewed_template)
        if any(previous[key].get("ResourceStatus") != "CREATE_COMPLETE"
               or row["PhysicalResourceId"] != previous[key]["PhysicalResourceId"]
               for key, row in rows.items() if key != "DispatcherAsyncConfig"):
            raise ValueError("Original 22 successful resources must retain their physical IDs")


def require_template_baseline(original, processed, reviewed_effective):
    """Explicit native Original baseline; never accept arbitrary stage drift.

    Does not approve the baseline or change earlier comparison results. Owner
    review is a separate mandatory gate for adopting it in a future operation.
    """
    if (not all(isinstance(value, dict) for value in (original, processed, reviewed_effective))
            or not isinstance(reviewed_effective.get("Resources"), dict)
            or len(reviewed_effective["Resources"]) != 23):
        raise ValueError("Require a complete reviewed 23-resource template baseline")
    if original != reviewed_effective or processed != reviewed_effective:
        raise ValueError("Both stages must exactly equal the explicitly reviewed effective template")


def prepare_request(scope, stack, parameters, capabilities, client_request_token, *, baseline="initial-create", consumed_tokens=()):
    """Build UpdateStack input, deliberately excluding templates and new values."""
    _stack(scope, stack)
    stack_status, _ = _failure_states(baseline)
    if stack.get("StackStatus") != stack_status:
        raise ValueError("Recovery request requires the expected " + stack_status + " state")
    if baseline == "failed-async-delete" and not consumed_tokens:
        raise ValueError("Require the consumed request tokens before a second recovery")
    if not parameters or not all(parameters.get(gate) == "false" for gate in GATES):
        raise ValueError("All three collection parameters must remain false")
    if len(capabilities) != 2 or set(capabilities) != CAPABILITIES:
        raise ValueError("Preserve the two reviewed capabilities")
    if not isinstance(client_request_token, str) or not re.fullmatch(r"[A-Za-z0-9][-A-Za-z0-9]{0,127}", client_request_token):
        raise ValueError("Use a new recorded valid client request token")
    if client_request_token in consumed_tokens:
        raise ValueError("A consumed client request token must not be reused")
    return {
        "StackName": stack["StackId"], "UsePreviousTemplate": True,
        "Parameters": [{"ParameterKey": key, "UsePreviousValue": True} for key in sorted(parameters)],
        "Capabilities": sorted(capabilities), "RoleARN": scope.execution_role,
        "DisableRollback": True, "RetainExceptOnCreate": False,
        "ClientRequestToken": client_request_token,
    }


def status_action(status):
    """Completion is only a candidate for full acceptance, never proof of safety."""
    if status in {"CREATE_COMPLETE", "UPDATE_COMPLETE"}:
        return "VERIFY_RESOURCES"
    if status in {"CREATE_IN_PROGRESS", "UPDATE_IN_PROGRESS", "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"}:
        return "MONITOR_BOUNDED"
    # Includes rollback/deletion states: no automatic recovery or cleanup.
    return "STOP"


def require_completed_resources(scope, stack, resources, reviewed_template, previous_resources, async_config):
    _stack(scope, stack)
    if status_action(stack.get("StackStatus")) != "VERIFY_RESOURCES":
        raise ValueError("Stack has not completed recovery")
    rows = _inventory(resources, reviewed_template)
    if any(r.get("ResourceStatus") not in {"CREATE_COMPLETE", "UPDATE_COMPLETE"} for r in rows.values()):
        raise ValueError("All 23 resources must be successfully provisioned")
    for old in previous_resources:
        if old.get("ResourceStatus") == "CREATE_COMPLETE":
            if rows[old["LogicalResourceId"]]["PhysicalResourceId"] != old["PhysicalResourceId"]:
                raise ValueError("Previously completed resource replaced; stop for review")
    if (async_config.get("FunctionArn") != scope.function("Dispatcher") + ":$LATEST"
            or type(async_config.get("MaximumRetryAttempts")) is not int
            or async_config["MaximumRetryAttempts"] != 0
            or type(async_config.get("MaximumEventAgeInSeconds")) is not int
            or async_config["MaximumEventAgeInSeconds"] != 60):
        raise ValueError("Actual dispatcher $LATEST async configuration must be verified")
    # Separate IAM/storage/trigger/credential/runtime acceptance is still mandatory.
