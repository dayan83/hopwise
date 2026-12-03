"""Targeted offline template/IAM safety checks, not AWS policy simulation.

No SDK, schema downloads, credentials or network access. Run SAM/cfn-lint and
authorized real-service permission checks separately before deploying.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "infra/bronze/template.json"


def walk(value):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def references(value):
    result = set()
    for node in walk(value):
        if isinstance(node, dict):
            if "Ref" in node:
                result.add(node["Ref"])
            if "Fn::GetAtt" in node:
                result.add(node["Fn::GetAtt"][0])
            if "Fn::Sub" in node:
                result.update(var.split(".")[0] for var in re.findall(r"\$\{([^!][^}]*)\}", node["Fn::Sub"]))
    return result


def shared_concurrency(template, account_settings):
    """Local snapshot check, not a capacity reservation or an AWS permission test.

    Plan for two mapping workers plus one dispatcher and one sequential smoke
    invocation. This is deployment headroom, not a per-function execution cap.
    """
    try:
        limits = account_settings["AccountLimit"]
        total, available = limits["ConcurrentExecutions"], limits["UnreservedConcurrentExecutions"]
        if type(total) is not int or type(available) is not int or not 0 <= available <= total:
            raise ValueError
        functions = [r["Properties"] for r in template["Resources"].values()
            if r["Type"] in {"AWS::Serverless::Function", "AWS::Lambda::Function"}]
        if ("ReservedConcurrentExecutions" in template.get("Globals", {}).get("Function", {})
                or any("ReservedConcurrentExecutions" in f for f in functions)):
            raise ValueError
        maximum = template["Resources"]["WorkerQueueMapping"]["Properties"]["ScalingConfig"]["MaximumConcurrency"]
        if type(maximum) is not int or maximum != 2:
            raise ValueError
        planned = maximum + 2
        return {"status": "passed" if available >= planned else "failed", "regional_quota": total,
            "unreserved_concurrency": available, "requested_reservations": 0,
            "mapping_maximum_concurrency": maximum, "planning_concurrency": planned,
            "planning_headroom": available - planned,
            "scope": "Shared execution planning only; no guaranteed capacity or global invocation/cost cap."}
    except (KeyError, TypeError, ValueError):
        return {"status": "failed", "reason": "invalid_account_settings"}


def check(template, parameters=None, account_settings=None):
    errors, passed = [], []
    def expect(condition, name):
        (passed if condition else errors).append(name)

    resources, params = template["Resources"], template["Parameters"]
    props = lambda name: resources[name]["Properties"]
    expect(template.get("Transform") == "AWS::Serverless-2016-10-31", "SAM transform")
    expect(template["Conditions"]["Sydney"] == {"Fn::Equals": [{"Ref": "AWS::Region"}, "ap-southeast-2"]}, "Sydney-only resources")
    expect(all(value.get("Condition") == "Sydney" for value in resources.values()), "all resources region gated")
    known = set(resources) | set(params) | {"AWS::Region", "AWS::AccountId", "AWS::Partition", "AWS::NoValue", "AWS::StackName"}
    expect(references(template) <= known, "all references resolve locally")
    graph = {name: references(value) & resources.keys() for name, value in resources.items()}
    def cycle(node, active):
        return node in active or any(cycle(child, active | {node}) for child in graph[node])
    expect(not any(cycle(node, set()) for node in graph), "no circular resource references")
    for name in ("CollectionEnabled", "QueueEnabled", "ScheduleEnabled"):
        expect(params[name].get("Default") == "false", name + " disabled default")
    expect(template["Rules"]["ScheduleRequiresOtherGates"]["RuleCondition"] == {"Fn::Equals": [{"Ref": "ScheduleEnabled"}, "true"]}, "schedule enablement rule")
    expect({"CollectionEnabled", "QueueEnabled", "BenchmarkStartUtc", "BenchmarkEndUtc"} <=
        references(template["Rules"]["ScheduleRequiresOtherGates"].get("Assertions", [])), "finite scheduled window required")
    expect(references(template["Conditions"]["HasWindow"]) == {"BenchmarkStartUtc", "BenchmarkEndUtc"}, "both dates gate optional scheduling properties")
    expect("BenchmarkDatesTogether" in template["Rules"], "partial date pairs rejected by CloudFormation")
    for name in ("BronzeBucket", "CoordinationTable"):
        expect(resources[name].get("DeletionPolicy") == resources[name].get("UpdateReplacePolicy") == "Retain", name + " retained on deletion/replacement")
    expect("LifecycleConfiguration" not in props("BronzeBucket"), "no automatic S3 research expiry")
    expect("TimeToLiveSpecification" not in props("CoordinationTable"), "no coordination receipt expiry")
    expect(props("CoordinationTable")["BillingMode"] == "PAY_PER_REQUEST", "on-demand coordination")
    expect(props("CoordinationTable")["DeletionProtectionEnabled"] is True, "table deletion protection")
    expect(props("CoordinationTable").get("SSESpecification") == {"SSEEnabled": False}, "always-on DynamoDB AWS-owned-key encryption no extra KMS cost")
    expect(all(props("BronzeBucket")["PublicAccessBlockConfiguration"].values()), "all S3 public access blocked")
    expect(props("BronzeBucket")["VersioningConfiguration"]["Status"] == "Enabled", "S3 versioning")
    expect(props("BronzeBucket")["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256", "SSE-S3 storage")
    bucket_statements = props("BronzeBucketPolicy")["PolicyDocument"]["Statement"]
    expect(any(s["Effect"] == "Deny" and s.get("Condition", {}).get("Bool", {}).get("aws:SecureTransport") == "false" for s in bucket_statements), "S3 TLS enforced")
    expect(any(s["Effect"] == "Deny" and s.get("Condition", {}).get("Null", {}).get("s3:if-none-match") == "true" for s in bucket_statements), "S3 conditional writes enforced")
    queue, mapping = props("CollectionQueue"), props("WorkerQueueMapping")
    expect(not queue.get("FifoQueue", False) and queue["DelaySeconds"] == 0, "Standard queue per-message timers")
    expect(queue["VisibilityTimeout"] >= 6 * max(params["WorkerTimeout"]["AllowedValues"]), "visibility >=6x all permitted timeouts")
    expect(params["WorkerTimeout"]["Default"] <= 20 and max(params["WorkerTimeout"]["AllowedValues"]) <= 20, "hard timeout fits lease safety")
    expect(queue["RedrivePolicy"]["maxReceiveCount"] == 2, "bounded SQS redelivery")
    expect(queue["SqsManagedSseEnabled"] is True and props("DeadLetterQueue")["SqsManagedSseEnabled"] is True, "managed queue encryption")
    expect(mapping["BatchSize"] == 1 and mapping["MaximumBatchingWindowInSeconds"] == 0, "one message no batch wait")
    expect(mapping["ScalingConfig"]["MaximumConcurrency"] == 2, "SQS mapping maximum two independent of function reservations")
    expect("ProvisionedPollerConfig" not in mapping, "no paid provisioned SQS polling")
    expect(mapping["Enabled"] == {"Fn::If": ["Consume", True, False]}, "queue gated")
    expect(mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"], "existing batch acknowledgement contract")
    schedule = props("CollectionSchedule")
    expect(schedule["State"] == {"Fn::If": ["Schedule", "ENABLED", "DISABLED"]}, "schedule gated")
    expect(schedule["ScheduleExpression"] == "cron(* * * * ? *)" and schedule["ScheduleExpressionTimezone"] == "UTC", "minute-aligned UTC slot identity")
    expect(schedule["FlexibleTimeWindow"]["Mode"] == "OFF", "no flexible schedule window")
    expect(schedule["Target"]["Input"] == '{"scheduled_time":"<aws.scheduler.scheduled-time>"}', "scheduled timestamp passed to dispatcher")
    expect(schedule["Target"]["RetryPolicy"] == {"MaximumEventAgeInSeconds": 60, "MaximumRetryAttempts": 0}, "scheduler no retries bounded age")
    expect(props("DispatcherAsyncConfig")["MaximumRetryAttempts"] == 0 and props("DispatcherAsyncConfig")["MaximumEventAgeInSeconds"] == 60, "async retries disabled")
    expect("ReservedConcurrentExecutions" not in template.get("Globals", {}).get("Function", {}), "no inherited function reservations")
    for label in ("Dispatcher", "Worker", "Synthetic"):
        function = props(label + "Function")
        expect("ReservedConcurrentExecutions" not in function, label + " shared concurrency reservation omitted not zero")
        expect(function["Runtime"] == "python3.11" and "VpcConfig" not in function and "FunctionUrlConfig" not in function, label + " private minimal runtime")
        expect("ProvisionedConcurrencyConfig" not in function, label + " no paid warm capacity")
        expect(function["Role"] == {"Fn::GetAtt": [label + "Role", "Arn"]}, label + " dedicated runtime role")
        expect(function["LoggingConfig"].get("ApplicationLogLevel") == "INFO"
            and function["LoggingConfig"]["LogFormat"] == "JSON", label + " collector INFO telemetry enabled")
    for label in ("Dispatcher", "Worker", "Synthetic", "Scheduler"):
        role = resources[label + "Role"]
        expect(role["Properties"].get("RoleName") == {"Fn::Sub": "${ResourcePrefix}-${EnvironmentName}-" + label.lower() + "-runtime"}, label + " exact runtime role name")
        expect(role["Properties"].get("PermissionsBoundary") == {"Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/${ResourcePrefix}-${EnvironmentName}-" + label + "Boundary"}, label + " owner-managed boundary")
        expect(role.get("DeletionPolicy") == role.get("UpdateReplacePolicy") == "Retain", label + " boundary-protected role retained for owner cleanup")
    allowed = {
        "DispatcherRole": {"logs:CreateLogStream", "logs:PutLogEvents", "sqs:SendMessage"},
        "WorkerRole": {"logs:CreateLogStream", "logs:PutLogEvents", "sqs:ReceiveMessage", "sqs:DeleteMessage",
            "sqs:GetQueueAttributes", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
            "ssm:GetParameter", "kms:Decrypt", "s3:GetObject", "s3:PutObject"},
        "SyntheticRole": {"logs:CreateLogStream", "logs:PutLogEvents"},
        "SchedulerRole": {"lambda:InvokeFunction"},
    }
    for role, expected in allowed.items():
        statements = [s for p in props(role)["Policies"] for s in p["PolicyDocument"]["Statement"]]
        actions = {action for statement in statements for action in statement["Action"]}
        expect(actions == expected, role + " exact minimal action set")
        expect(all(s.get("Effect") == "Allow" and s.get("Resource") not in (None, "*", ["*"]) for s in statements), role + " no global resource grants")
    trust = props("SchedulerRole")["AssumeRolePolicyDocument"]["Statement"][0]
    expect(trust["Condition"]["StringEquals"]["aws:SourceArn"] == {"Fn::GetAtt": ["ScheduleGroup", "Arn"]}, "scheduler trust scoped to group not schedule")
    expect(not any(value["Type"].startswith(("Custom::", "AWS::EC2::", "AWS::Organizations::")) for value in resources.values()), "no custom initializer NAT VPC or organization")
    expect(not any(value["Type"] == "AWS::SSM::Parameter" for value in resources.values()), "external SecureString reference only")
    expect(len([r for r in resources.values() if r["Type"] == "AWS::CloudWatch::Alarm"]) == 2, "two native alarms no added monitoring stack")
    if parameters is not None:
        values = {name: value["Default"] for name, value in params.items() if "Default" in value}
        values.update(parameters)
        for name, value in values.items():
            if name not in params:
                expect(False, "unknown deployment parameter " + name)
                continue
            definition = params[name]
            if "AllowedPattern" in definition:
                expect(isinstance(value, str) and re.fullmatch(definition["AllowedPattern"], value) is not None, name + " format")
            if "AllowedValues" in definition:
                expect(value in definition["AllowedValues"], name + " permitted value")
        expect(set(params) <= values.keys(), "all required parameters supplied")
        if values.get("ScheduleEnabled") == "true":
            expect(values.get("CollectionEnabled") == values.get("QueueEnabled") == "true", "all scheduling gates explicitly enabled")
        if values.get("BenchmarkStartUtc") or values.get("BenchmarkEndUtc") or values.get("ScheduleEnabled") == "true":
            try:
                start, end = [datetime.fromisoformat(values[k].replace("Z", "+00:00")) for k in ("BenchmarkStartUtc", "BenchmarkEndUtc")]
                expect(start.utcoffset() is not None and end.utcoffset() is not None and start.second == 0
                    and start.microsecond == 0 and 0 < (end - start).total_seconds() <= 1799,
                    "benchmark <=30 minute finite cron window")
                if values.get("ScheduleEnabled") == "true":
                    expect(start > datetime.now(timezone.utc), "enabled benchmark starts in future")
            except (KeyError, TypeError, ValueError):
                expect(False, "valid benchmark timestamps")
    account = shared_concurrency(template, account_settings) if account_settings is not None else None
    if account is not None:
        expect(account["status"] == "passed", "account shared-concurrency planning headroom")
    return {"status": "passed" if not errors else "failed", "checks_passed": len(passed), "failures": errors,
            **({"account_concurrency": account} if account is not None else {}),
            "scope": "Targeted local safety checks only; not SAM schema validation or AWS IAM simulation."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, default=TEMPLATE)
    parser.add_argument("--parameters", type=Path, help="Optional plain JSON parameter-name/value object")
    parser.add_argument("--account-settings", type=Path, help="Optional local Lambda GetAccountSettings JSON; never calls AWS")
    args = parser.parse_args(argv)
    try:
        report = check(json.loads(args.template.read_text()), json.loads(args.parameters.read_text()) if args.parameters else None,
            json.loads(args.account_settings.read_text()) if args.account_settings else None)
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(1, "Template structure or local parameter file could not be validated.\n")
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
