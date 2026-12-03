"""Render proposed IAM JSON locally. Never creates roles or attaches policies.

The developer may prepare change sets, not execute them. A separate owner
operator approves execution. Runtime boundaries are owner-managed outside the
application stack; CloudFormation cannot remove or edit them.
"""

import argparse
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
LABELS = ("Dispatcher", "Worker", "Synthetic", "Scheduler")


@dataclass(frozen=True)
class Scope:
    account: str
    prefix: str = "hopwise"
    environment: str = "research"
    stack: str = "hopwise-bronze-research"

    def __post_init__(self):
        if self.account != "ACCOUNT_ID" and not re.fullmatch(r"[0-9]{12}", self.account):
            raise ValueError("Use a verified account ID")
        if not all(re.fullmatch(r"[a-z][a-z0-9-]{1,30}", v) for v in (self.prefix, self.environment, self.stack)):
            raise ValueError("Invalid resource scope")

    @property
    def name(self):
        return self.prefix + "-" + self.environment

    def arn(self, service, resource, region="ap-southeast-2"):
        return f"arn:aws:{service}:{region}:{self.account}:{resource}"

    @property
    def bucket(self):
        return f"{self.name}-{self.account}-ap-southeast-2-bronze"

    @property
    def artifact_bucket(self):
        return f"{self.name}-{self.account}-ap-southeast-2-artifacts"

    def role(self, label):
        return self.arn("iam", "role/" + self.name + "-" + label.lower() + "-runtime", "")

    def boundary(self, label):
        return self.arn("iam", "policy/" + self.name + "-" + label + "Boundary", "")

    @property
    def execution_role(self):
        return self.arn("iam", "role/" + self.name + "-cloudformation", "")

    def function(self, label):
        return self.arn("lambda", "function:" + self.name + "-" + label.lower())


def statement(sid, actions, resources, *, condition=None, effect="Allow"):
    value = {"Sid": sid, "Effect": effect, "Action": actions, "Resource": resources}
    if condition:
        value["Condition"] = condition
    return value


def policy(*statements):
    return {"Version": "2012-10-17", "Statement": list(statements)}


def existing_stack_arn(scope, stack_arn):
    """Require one concrete stack ID, never a name/wildcard or another scope."""
    prefix = scope.arn("cloudformation", "stack/" + scope.stack + "/")
    identifier = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    if not isinstance(stack_arn, str) or not re.fullmatch(re.escape(prefix) + identifier, stack_arn):
        raise ValueError("Use the verified exact existing stack ARN")
    return stack_arn


def recovery_policy(scope, stack_arn):
    """Separate temporary owner proposal; never added to planner/runtime grants.

    IAM scopes the stack, region and explicitly supplied service role. It cannot
    enforce UsePreviousTemplate or unchanged parameters; those need request review.
    Existing owner-deployment PassRole is reused, not duplicated here.
    """
    return policy(statement("RetryOnlyExistingReviewedStack", ["cloudformation:UpdateStack"],
        existing_stack_arn(scope, stack_arn), condition={
            "StringEquals": {"aws:RequestedRegion": "ap-southeast-2"},
            "ArnEquals": {"cloudformation:RoleArn": scope.execution_role}}))


def resolve_runtime(value, scope):
    names = {"ResourcePrefix": scope.prefix, "EnvironmentName": scope.environment,
        "AWS::Partition": "aws", "AWS::Region": "ap-southeast-2", "AWS::AccountId": scope.account,
        "BronzeBucket": scope.bucket, "CoordinationTable": scope.name + "-coordination",
        "KeyParameterName": f"/{scope.prefix}/{scope.environment}/gtfs-rt-key"}
    arns = {"BronzeBucket": "arn:aws:s3:::" + scope.bucket,
        "CoordinationTable": scope.arn("dynamodb", "table/" + scope.name + "-coordination"),
        "CollectionQueue": scope.arn("sqs", scope.name + "-slots"),
        "ScheduleGroup": scope.arn("scheduler", "schedule-group/" + scope.name + "-collection")}
    arns.update({label + "Function": scope.function(label) for label in LABELS})
    if isinstance(value, list):
        return [resolve_runtime(v, scope) for v in value]
    if isinstance(value, dict):
        if set(value) == {"Ref"}:
            return names[value["Ref"]]
        if set(value) == {"Fn::GetAtt"}:
            name, attribute = value["Fn::GetAtt"]
            if attribute != "Arn":
                raise ValueError("Unexpected runtime reference")
            return arns[name]
        if set(value) == {"Fn::Sub"}:
            def sub(match):
                token = match[1]
                return arns[token[:-4]] if token.endswith(".Arn") else names[token]
            return re.sub(r"\$\{([^}]+)\}", sub, value["Fn::Sub"])
        return {key: resolve_runtime(v, scope) for key, v in value.items()}
    return value


def documents(scope, template):
    result = {}
    bucket = "arn:aws:s3:::" + scope.bucket
    artifact = "arn:aws:s3:::" + scope.artifact_bucket
    table = scope.arn("dynamodb", "table/" + scope.name + "-coordination")
    queues = [scope.arn("sqs", scope.name + suffix) for suffix in ("-slots", "-dlq")]
    functions = [scope.function(label) for label in ("Dispatcher", "Worker", "Synthetic")]
    loggroups = [scope.arn("logs", "log-group:/aws/lambda/" + scope.name + "-" + label.lower()) for label in ("Dispatcher", "Worker", "Synthetic")]
    schedule = scope.arn("scheduler", "schedule/" + scope.name + "-collection/" + scope.name + "-minute")
    group = scope.arn("scheduler", "schedule-group/" + scope.name + "-collection")
    stack = scope.arn("cloudformation", "stack/" + scope.stack + "/*")
    parameter = scope.arn("ssm", f"parameter/{scope.prefix}/{scope.environment}/gtfs-rt-key")
    mapping = scope.arn("lambda", "event-source-mapping:*")
    mapping_condition = {"ArnEquals": {"lambda:FunctionArn": scope.function("Worker")}}
    region = {"StringEquals": {"aws:RequestedRegion": "ap-southeast-2"}}
    conditional_put = {"StringEquals": {"s3:x-amz-server-side-encryption": "AES256", "s3:if-none-match": "*"}}
    kms_condition = {"StringEquals": {"kms:ViaService": "ssm.ap-southeast-2.amazonaws.com",
        "kms:EncryptionContext:PARAMETER_ARN": parameter}, "ForAnyValue:StringEquals": {"kms:ResourceAliases": ["alias/aws/ssm"]}}
    for label in LABELS:
        statements = template["Resources"][label + "Role"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        result[label.lower() + "-boundary.json"] = policy(*resolve_runtime(statements, scope))
    reads = [
        statement("AccountConcurrency", ["lambda:GetAccountSettings"], "*", condition=region),
        statement("LambdaQuota", ["servicequotas:GetServiceQuota"], scope.arn("servicequotas", "lambda/L-B99A9384")),
        statement("StackRead", ["cloudformation:DescribeStacks", "cloudformation:DescribeStackEvents", "cloudformation:DescribeStackResources",
            "cloudformation:DescribeStackResource", "cloudformation:ListStackResources", "cloudformation:GetTemplate", "cloudformation:DescribeChangeSet", "cloudformation:ListChangeSets"], stack),
        statement("FunctionsRead", ["lambda:GetFunctionConfiguration", "lambda:GetFunctionConcurrency"], functions),
        statement("TableRead", ["dynamodb:DescribeTable"], table),
        statement("BucketsRead", ["s3:ListBucket", "s3:GetBucketLocation"], [bucket, artifact]),
        statement("QueueRead", ["sqs:GetQueueUrl", "sqs:GetQueueAttributes"], queues),
        statement("ScheduleRead", ["scheduler:GetSchedule"], schedule),
    ]
    result["preflight-reader.json"] = policy(*reads)
    plan = [*deepcopy(reads),
        statement("PrepareNamedStackChanges", ["cloudformation:CreateChangeSet"], stack,
            condition={"ArnEquals": {"cloudformation:RoleArn": scope.execution_role}}),
        statement("PassOnlyCloudFormationRole", ["iam:PassRole"], scope.execution_role,
            condition={"StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}}),
        statement("ReadImmutableArtifact", ["s3:GetObject", "s3:GetObjectVersion"], artifact + "/hopwise/bronze/sha256/*"),
        statement("CreateImmutableArtifact", ["s3:PutObject"], artifact + "/hopwise/bronze/sha256/*", condition=conditional_put),
        statement("NoDirectIAMChanges", ["iam:CreateUser", "iam:CreateRole", "iam:CreatePolicy", "iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion",
            "iam:DeletePolicy", "iam:DeletePolicyVersion", "iam:AttachUserPolicy", "iam:DetachUserPolicy", "iam:PutUserPolicy", "iam:DeleteUserPolicy",
            "iam:AddUserToGroup", "iam:PutUserPermissionsBoundary", "iam:DeleteUserPermissionsBoundary", "iam:AttachRolePolicy", "iam:PutRolePolicy",
            "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary", "iam:UpdateAssumeRolePolicy"], "*", effect="Deny"),
        statement("NoAssumingServiceOrRuntimeRoles", ["sts:AssumeRole"], [scope.execution_role] + [scope.role(label) for label in LABELS], effect="Deny"),
    ]
    execute_actions = ["cloudformation:ExecuteChangeSet", "cloudformation:CreateStack", "cloudformation:UpdateStack", "cloudformation:DeleteStack",
        "cloudformation:ContinueUpdateRollback", "cloudformation:RollbackStack", "cloudformation:CancelUpdateStack", "cloudformation:SetStackPolicy", "cloudformation:UpdateTerminationProtection"]
    result["developer-planner.json"] = policy(*deepcopy(plan), statement("OwnerExecutionRequired", execute_actions, stack, effect="Deny"))
    result["owner-deployment.json"] = policy(*deepcopy(plan), statement("ExecuteReviewedChangesAndRecoverStack", [a for a in execute_actions if a not in {"cloudformation:CreateStack", "cloudformation:UpdateStack", "cloudformation:SetStackPolicy"}], stack))
    result["owner-operations.json"] = policy(
        statement("SecretMetadataOnly", ["ssm:DescribeParameters"], "*", condition=region),
        statement("ConfigureOneSecret", ["ssm:PutParameter", "ssm:AddTagsToResource", "ssm:RemoveTagsFromResource"], parameter),
        statement("EncryptOneSSMParameter", ["kms:Encrypt"], scope.arn("kms", "key/*"), condition=kms_condition),
        statement("StaticAndRecoveryRead", ["s3:GetObject", "s3:GetObjectVersion"], bucket + "/bronze/*"),
        statement("CreateStaticOrRecoveredManifest", ["s3:PutObject"], [bucket + "/bronze/static/*", bucket + "/bronze/captures/*"], condition=conditional_put),
        statement("InspectSlotReceipts", ["dynamodb:GetItem"], table),
        statement("ControlOnly", ["dynamodb:PutItem", "dynamodb:UpdateItem"], table, condition={"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["control"]}}),
        statement("SyntheticInvokeOnly", ["lambda:InvokeFunction"], scope.function("Synthetic")),
        statement("StopNamedQueueMapping", ["lambda:GetEventSourceMapping", "lambda:UpdateEventSourceMapping"], mapping, condition=mapping_condition),
        statement("StopNamedSchedule", ["scheduler:GetSchedule", "scheduler:UpdateSchedule"], schedule),
        statement("PassOnlySchedulerRuntime", ["iam:PassRole"], scope.role("Scheduler"), condition={"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}}),
        statement("ReadNamedLogs", ["logs:DescribeLogStreams", "logs:FilterLogEvents", "logs:GetLogEvents"], [g + ":*" for g in loggroups]),
    )
    result["live-smoke-addon.json"] = policy(statement("SeparatelyApprovedWorkerInvoke", ["lambda:InvokeFunction"], scope.function("Worker")))
    cfn = [
        statement("BucketConfiguration", ["s3:CreateBucket", "s3:GetBucketLocation", "s3:GetBucketAcl", "s3:GetBucketPolicy", "s3:PutBucketPolicy",
            "s3:GetBucketPolicyStatus", "s3:GetBucketPublicAccessBlock", "s3:PutBucketPublicAccessBlock", "s3:GetBucketOwnershipControls", "s3:PutBucketOwnershipControls",
            "s3:GetEncryptionConfiguration", "s3:PutEncryptionConfiguration", "s3:GetBucketVersioning", "s3:PutBucketVersioning", "s3:GetBucketTagging", "s3:PutBucketTagging",
            "s3:ListBucket", "s3:GetAccelerateConfiguration", "s3:GetLifecycleConfiguration", "s3:GetAnalyticsConfiguration", "s3:GetBucketCORS", "s3:GetInventoryConfiguration",
            "s3:GetBucketLogging", "s3:GetMetricsConfiguration", "s3:GetBucketNotification", "s3:GetReplicationConfiguration", "s3:GetBucketWebsite", "s3:GetBucketObjectLockConfiguration",
            "s3:ListTagsForResource", "s3:GetBucketAbac", "s3:GetIntelligentTieringConfiguration", "s3:GetBucketMetadataTableConfiguration", "s3:GetBucketDefaultStorageClass", "s3:TagResource", "s3:UntagResource"], bucket),
        statement("ReadVersionedCode", ["s3:GetObject", "s3:GetObjectVersion"], artifact + "/hopwise/bronze/sha256/*"),
        statement("RetainedTable", ["dynamodb:CreateTable", "dynamodb:DescribeTable", "dynamodb:UpdateTable", "dynamodb:TagResource", "dynamodb:UntagResource",
            "dynamodb:ListTagsOfResource", "dynamodb:DescribeContinuousBackups", "dynamodb:DescribeTimeToLive", "dynamodb:DescribeContributorInsights",
            "dynamodb:DescribeKinesisStreamingDestination", "dynamodb:GetResourcePolicy"], table),
        statement("RetainedQueues", ["sqs:CreateQueue", "sqs:GetQueueUrl", "sqs:GetQueueAttributes", "sqs:SetQueueAttributes", "sqs:TagQueue", "sqs:UntagQueue", "sqs:ListQueueTags"], queues),
        statement("NamedFunctions", ["lambda:CreateFunction", "lambda:GetFunction", "lambda:GetFunctionConfiguration", "lambda:UpdateFunctionCode", "lambda:UpdateFunctionConfiguration",
            "lambda:DeleteFunction", "lambda:ListTags", "lambda:TagResource", "lambda:UntagResource", "lambda:GetFunctionConcurrency",
            "lambda:DeleteFunctionConcurrency", "lambda:PutFunctionEventInvokeConfig", "lambda:GetFunctionEventInvokeConfig", "lambda:DeleteFunctionEventInvokeConfig",
            "lambda:GetFunctionCodeSigningConfig", "lambda:GetFunctionRecursionConfig", "lambda:GetRuntimeManagementConfig", "lambda:GetFunctionScalingConfig"], functions),
        statement("CreateOnlyWorkerMapping", ["lambda:CreateEventSourceMapping"], "*", condition=mapping_condition),
        statement("ManageOnlyWorkerMapping", ["lambda:GetEventSourceMapping", "lambda:UpdateEventSourceMapping", "lambda:DeleteEventSourceMapping"], mapping, condition=mapping_condition),
        # Tag APIs do not support lambda:FunctionArn. The ARN's UUID is not known
        # pre-deployment; confine these metadata operations to this account/region.
        statement("MappingTags", ["lambda:ListTags", "lambda:TagResource", "lambda:UntagResource"], mapping),
        statement("NamedLogs", ["logs:CreateLogGroup", "logs:PutRetentionPolicy", "logs:DeleteRetentionPolicy", "logs:DescribeLogStreams", "logs:ListTagsForResource", "logs:TagResource", "logs:UntagResource"], [g + ":*" for g in loggroups] + loggroups),
        statement("LogGroupReadListing", ["logs:DescribeLogGroups"], "*", condition=region),
        statement("NamedSchedule", ["scheduler:CreateSchedule", "scheduler:GetSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule"], schedule),
        statement("NamedScheduleGroup", ["scheduler:CreateScheduleGroup", "scheduler:GetScheduleGroup", "scheduler:DeleteScheduleGroup", "scheduler:ListTagsForResource", "scheduler:TagResource", "scheduler:UntagResource"], group),
        statement("TwoNativeAlarms", ["cloudwatch:PutMetricAlarm", "cloudwatch:DescribeAlarms", "cloudwatch:DeleteAlarms", "cloudwatch:ListTagsForResource", "cloudwatch:TagResource", "cloudwatch:UntagResource"], [scope.arn("cloudwatch", "alarm:" + scope.name + suffix) for suffix in ("-worker-errors", "-worker-missing")]),
        # AWS-managed SAM transform uses the service's "aws" namespace, not the
        # customer's account. This permits expansion only, not stack execution.
        statement("AllowReviewedSydneySAMTransform", ["cloudformation:CreateChangeSet"],
            "arn:aws:cloudformation:ap-southeast-2:aws:transform/Serverless-2016-10-31"),
        # GetDataProtectionPolicy uses the suffixed log-group IAM ARN. The '*'
        # follows the complete group name, never a group-name prefix wildcard.
        statement("ReadNamedLogDataProtectionPolicy", ["logs:GetDataProtectionPolicy"], [g + ":*" for g in loggroups]),
        statement("ReadSydneyLogPolicyMetadata", ["logs:DescribeIndexPolicies", "logs:DescribeResourcePolicies"], "*", condition=region),
        # EventInvokeConfig's explicit Qualifier is a different IAM resource
        # from the three unqualified function ARNs in NamedFunctions above.
        statement("DispatcherLatestAsyncCreateReadDelete", ["lambda:PutFunctionEventInvokeConfig", "lambda:GetFunctionEventInvokeConfig", "lambda:DeleteFunctionEventInvokeConfig"],
            scope.function("Dispatcher") + ":$LATEST"),
    ]
    result["cloudformation-resources.json"] = policy(*cfn)
    roles = []
    for label in LABELS:
        roles.append(statement("Bounded" + label + "Role", ["iam:CreateRole", "iam:PutRolePermissionsBoundary", "iam:PutRolePolicy", "iam:DeleteRolePolicy"], scope.role(label),
            condition={"ArnEquals": {"iam:PermissionsBoundary": scope.boundary(label)}}))
    roles += [
        statement("ReadAndTagFourRoles", ["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:TagRole", "iam:UntagRole"], [scope.role(label) for label in LABELS]),
        statement("PassLambdaRolesOnly", ["iam:PassRole"], [scope.role(label) for label in ("Dispatcher", "Worker", "Synthetic")], condition={"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}}),
        statement("PassSchedulerRoleOnly", ["iam:PassRole"], scope.role("Scheduler"), condition={"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}}),
        statement("NeverRemoveBoundariesOrEditPolicies", ["iam:DeleteRolePermissionsBoundary", "iam:CreatePolicyVersion", "iam:SetDefaultPolicyVersion", "iam:DeletePolicy", "iam:DeletePolicyVersion"], "*", effect="Deny"),
    ]
    result["cloudformation-runtime-roles.json"] = policy(*roles)
    result["cloudformation-trust.json"] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "cloudformation.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    result["owner-role-cleanup.json"] = policy(statement("OwnerOnlyRetiredRoles", ["iam:GetRole", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:DeleteRolePolicy", "iam:DeleteRolePermissionsBoundary", "iam:DeleteRole"], [scope.role(label) for label in LABELS]))
    result["artifact-bucket-policy.json"] = {"Version": "2012-10-17", "Statement": [
        {"Sid": "TLSOnly", "Effect": "Deny", "Principal": "*", "Action": "s3:*", "Resource": [artifact, artifact + "/*"], "Condition": {"Bool": {"aws:SecureTransport": "false"}}},
        {"Sid": "ImmutableCodeObjects", "Effect": "Deny", "Principal": "*", "Action": "s3:PutObject", "Resource": artifact + "/hopwise/bronze/sha256/*", "Condition": {"Null": {"s3:if-none-match": "true"}, "Bool": {"s3:ObjectCreationOperation": "true"}}},
    ]}
    return result


def write_bundle(output, scope, template):
    output = Path(output)
    docs = documents(scope, template)
    inline = {"cloudformation-resources.json", "cloudformation-runtime-roles.json"}
    sizes = {name: len(json.dumps(doc, separators=(",", ":"))) for name, doc in docs.items()}
    # These two documents are inline policies on one role, not managed policies.
    if sum(sizes[name] for name in inline) > 10240:
        raise ValueError("Combined CloudFormation role inline policies exceed 10,240 characters")
    if any(size > 6144 for name, size in sizes.items() if name not in inline):
        raise ValueError("Split the proposed policy before exceeding the managed-policy size limit")
    output.mkdir(parents=True, exist_ok=False)
    for name, doc in docs.items():
        (output / name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    metadata = {"mode": "proposal-only", "attached": False, "account_masked": "********" + scope.account[-4:],
        "execution_role_arn": scope.execution_role, "stack": scope.stack,
        "artifact_bucket": scope.artifact_bucket, "bronze_bucket": scope.bucket,
        "boundaries": {label: {"policy_name": scope.name + "-" + label + "Boundary", "file": label.lower() + "-boundary.json", "arn": scope.boundary(label)} for label in LABELS}}
    (output / "setup.json").write_text(json.dumps(metadata, indent=2) + "\n")
    return metadata


def audit_references(docs, references):
    """Check action names, resource-scope support and condition-key applicability.

    References are supplied local snapshots of AWS's public service-authorization
    JSON. This is not IAM simulation or proof of effective account permissions.
    """
    from fnmatch import fnmatchcase
    issues, checked = [], 0
    for filename, document in docs.items():
        for item in document.get("Statement", []):
            actions = item.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            for action in actions:
                service, name = action.split(":", 1)
                reference = references.get(service)
                if reference is None:
                    # STS trust is a service principal grant, not a resource API.
                    if service != "sts":
                        issues.append({"file": filename, "action": action, "issue": "missing_service_reference"})
                    continue
                matches = [a for a in reference["Actions"] if fnmatchcase(a["Name"], name)]
                if not matches:
                    issues.append({"file": filename, "action": action, "issue": "unknown_action"})
                    continue
                checked += 1
                info = matches[0]
                if item.get("Effect") != "Allow":
                    continue
                if not info.get("Resources") and item.get("Resource") != "*":
                    issues.append({"file": filename, "action": action, "issue": "requires_global_resource"})
                supported = set(info.get("ActionConditionKeys", []))
                resource_names = {r["Name"] for r in info.get("Resources", [])}
                for resource in reference.get("Resources", []):
                    if resource["Name"] in resource_names:
                        supported.update(resource.get("ConditionKeys", []))
                for conditions in item.get("Condition", {}).values():
                    for key in conditions:
                        if key.startswith("aws:"):
                            continue
                        if not any(fnmatchcase(key, re.sub(r"\$\{[^}]+\}", "*", pattern)) for pattern in supported):
                            issues.append({"file": filename, "action": action, "issue": "unsupported_condition_key", "key": key})
    return {"checked_action_statements": checked, "issues": issues,
            "scope": "Public reference syntax/scope cross-check; not effective IAM evaluation."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity-file", type=Path, required=True, help="Local verified identity metadata, never credentials")
    parser.add_argument("--output", type=Path, required=True, help="New directory under ignored build/bronze")
    args = parser.parse_args(argv)
    if not args.output.resolve().is_relative_to((ROOT / "build/bronze").resolve()):
        parser.error("Keep account-specific policy proposals in ignored build/bronze")
    try:
        identity = json.loads(args.identity_file.read_text(encoding="utf-8-sig"))
        scope = Scope(identity["account_id"])
        if identity["principal_arn"] != scope.arn("iam", "user/hopwise-developer", "") or identity.get("region") != "ap-southeast-2":
            raise ValueError
        metadata = write_bundle(args.output, scope, json.loads((ROOT / "infra/bronze/template.json").read_text()))
    except (ValueError, OSError, KeyError):
        parser.exit(1, "Unable to prepare IAM proposal; verify identity metadata and a new output directory.\n")
    print(json.dumps({"mode": "proposal-only", "attached": False, "account_masked": metadata["account_masked"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
