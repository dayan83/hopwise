# Owner setup for the disabled Bronze deployment â€” 21B.3C.1

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


This is a **review and manual setup guide**, not deployment approval. No AWS
action in this guide was executed by Codex. Use the existing shared-quota design:
no reservations, SQS maximum 2, all collection gates false. No quota increase or
account upgrade is needed for the recorded quota10/unreserved10 account.

## 1. Open the review bundle in VS Code â€” local only

Render an account-specific bundle into a new ignored directory such as
`build/bronze/owner-review/`. Its `setup.json` records the derived bucket,
execution role and boundary names; review every generated JSON before
manual attachment. The repository publishes complete placeholder policy
templates, not the original owner's account-specific review appendix,
approval transcript, execution tokens or checksums.

Reusable source JSON remains in [infra/bronze/iam](../infra/bronze/iam/README.md)
with `ACCOUNT_ID` placeholders. Do not paste those placeholders into AWS. To
render a new copy, use a new ignored output directory:

```powershell
uv run --offline --frozen python -m data_collection.deployment.iam --identity-file build/bronze/preflight21b3b/identity.private.json --output build/bronze/my-owner-review
```

The renderer reads public identity metadata, not credentials, and makes no AWS
call. Confirm its account against your console; this increment did not refresh
the prior authenticated identity. Keep account-specific review files local.

## 2. Finish the owner checks â€” mandatory, read only

Use your existing authorised MFA-protected **owner administration console
session**. Do not change the `hopwise` CLI identity to perform these checks.
Select Sydney (`ap-southeast-2`) for regional services; IAM is global.

| Console location | Exact names / check | Previous evidence |
| --- | --- | --- |
| IAM â†’ Roles | `hopwise-research-cloudformation`; `hopwise-research-dispatcher-runtime`, `-worker-runtime`, `-synthetic-runtime`, `-scheduler-runtime` | GetRole denied; absence not established |
| IAM â†’ Policies â†’ Customer managed | Four boundary names in step 3; proposed human policy names below | Not queried; check for collisions before creating |
| EventBridge â†’ Scheduler â†’ Schedule groups | `hopwise-research-collection`; inside it `hopwise-research-minute` | Group read denied; named schedule returned not found |
| CloudWatch â†’ Logs â†’ Log groups | `/aws/lambda/hopwise-research-dispatcher`, `-worker`, `-synthetic` | Listing denied |
| CloudWatch â†’ Alarms â†’ All alarms | `hopwise-research-worker-errors`, `hopwise-research-worker-missing` | Describe denied |
| SQS â†’ Queues | `hopwise-research-slots`, `hopwise-research-dlq` | NonExistentQueue is ambiguous about access |
| CloudFormation â†’ Stacks | `hopwise-bronze-research`, including non-active/deleted-state filters | Named stack explicitly did not exist at preflight |
| S3 â†’ Buckets | Both exact bucket names from `setup.json` | GetBucketLocation returned NoSuchBucket; names are not reserved |
| Lambda â†’ Functions / Service Quotas â†’ AWS Lambda | No named functions; shared headroom, 256 MiB/Python3.11/x86 support | Function count0, shared10, ZIP limits sufficient |
| Billing â†’ account plan / credits; relevant service consoles | Required S3, DDB on-demand, SQS, Scheduler, Lambda, CloudWatch and later SSM Standard/SecureString features | Free-plan feature access and other quotas not fully established |

If an object already exists, inspect its owner/configuration/policy and stop for
explicit reuse/import approval. Do not overwrite policies, delete resources or
precreate the four runtime roles to resolve a conflict. CloudFormation creates
those roles. A denied list/read is not proof of absence or a disabled service.
Console visibility is not proof that a later Create API is authorised.

**Optional alternative:** with an already-authorised owner inspection CLI profile,
use these read-only commands. Do not attach broad account-wide read permissions
merely to make the console convenient. `hopwise`'s reader is intentionally narrower.

```powershell
$InspectProfile = '<existing-authorised-owner-inspection-profile>'
$Region = 'ap-southeast-2'
$Review = 'build/bronze/owner-review/iam'
$Setup = Get-Content -Raw "$Review/setup.json" | ConvertFrom-Json
foreach ($Role in @('cloudformation','dispatcher-runtime','worker-runtime','synthetic-runtime','scheduler-runtime')) {
    aws iam get-role --role-name "hopwise-research-$Role" --query 'Role.{Name:RoleName,Boundary:PermissionsBoundary}' --profile $InspectProfile --region $Region
}
foreach ($Boundary in $Setup.boundaries.PSObject.Properties.Value) {
    aws iam get-policy --policy-arn $Boundary.arn --profile $InspectProfile --region $Region
}
aws scheduler get-schedule-group --name hopwise-research-collection --profile $InspectProfile --region $Region
aws logs describe-log-groups --log-group-name-prefix /aws/lambda/hopwise-research- --query 'logGroups[].logGroupName' --profile $InspectProfile --region $Region
aws cloudwatch describe-alarms --alarm-names hopwise-research-worker-errors hopwise-research-worker-missing --profile $InspectProfile --region $Region
foreach ($Queue in @('hopwise-research-slots','hopwise-research-dlq')) {
    aws sqs get-queue-url --queue-name $Queue --profile $InspectProfile --region $Region
}
```

NoSuchEntity/ResourceNotFound on an authorised exact-name read establishes
point-in-time absence; AccessDenied does not. SQS NonExistentQueue remains
ambiguous. Other quota listing is optional if the owner verifies needed limits
in the console; a quota increase is not a prerequisite here.

## 3. Create the four boundary policies â€” mandatory bootstrap WRITE, owner only

After approving the JSON: IAM â†’ Policies â†’ Create policy â†’ JSON. Paste the
matching **account-specific** file, review validation findings, create using the
exact name below and default path `/`. Do not attach them to a human as ordinary
permission policies. They cap the four runtime roles; they grant nothing alone.

| Policy name | File | Maximum runtime access | Lifetime |
| --- | --- | --- | --- |
| `hopwise-research-DispatcherBoundary` | `dispatcher-boundary.json` | Own log streams; send to named slots queue | While dispatcher role exists |
| `hopwise-research-WorkerBoundary` | `worker-boundary.json` | Own logs; consume slots queue; named coordination table; one SSM parameter/KMS context; Bronze read and conditional raw/capture writes | While worker role exists |
| `hopwise-research-SyntheticBoundary` | `synthetic-boundary.json` | Own log streams only | While synthetic role exists |
| `hopwise-research-SchedulerBoundary` | `scheduler-boundary.json` | Invoke named dispatcher only | While scheduler role exists |

None grants IAM mutation or PassRole. SAM supplies matching inline grants and
sets each matching boundary when it creates the runtime role. Do not manually
create those roles or substitute a different boundary name/path.

## 4. Create the CFN service role â€” mandatory bootstrap WRITE, owner only

IAM â†’ Roles â†’ Create role â†’ **Custom trust policy**. Paste
`cloudformation-trust.json`; trusted principal is only `cloudformation.amazonaws.com`.
Create **`hopwise-research-cloudformation`**, path `/`. Do not select a broad managed
policy as a shortcut. Do not set one of the four runtime boundaries on this role.

On that role: Permissions â†’ Add permissions â†’ Create inline policy â†’ JSON, twice:

| Inline policy name | File | Purpose and scope |
| --- | --- | --- |
| `bronze-resources` | `cloudformation-resources.json` | Create/configure the exact Bronze bucket, table, queues, functions, logs, schedule/group and two alarms; read the immutable artifact prefix. No IAM grants or feed-key read; no historical object/table deletion |
| `bronze-runtime-roles` | `cloudformation-runtime-roles.json` | Create/configure only four exact runtime roles with their matching boundaries; pass Lambda roles only to Lambda and scheduler role only to Scheduler. Explicitly denies boundary removal/managed-policy editing; cannot edit itself or human permissions |

These remain necessary for later reviewed stack updates/rollback/cleanup, not
passenger/collector execution. Combined inline size is below IAM's role limit;
exact sizes/hashes are in the local review. Trust is not a permissions grant.

## 5. Grant the planner â€” mandatory before upload/change-set preparation

IAM â†’ Policies â†’ Create policy â†’ JSON `developer-planner.json`; name
**`HopwiseBronzePlanner`**. IAM â†’ Users â†’ `hopwise-developer` â†’ Permissions â†’ Add
permissions â†’ Attach policies directly â†’ select this policy. Retain the existing
`HopwisePreflightReader` and existing temporary-sign-in access; do not recreate them.

The planner can conditionally upload/read only this artifact prefix, prepare the
named stack's change set with the exact CFN role, and read named resources. It
passes **only that CFN role** to CloudFormation. It cannot execute the change set,
mutate the stack directly, assume service/runtime roles or administer IAM. Review
group/inherited grants too; do not add broader deployment policies. This policy
can be detached by the owner after the preparation/update window.

**Keep the bootstrap administration identity separate.** Both planner and owner-
deployment JSON contain explicit IAM denies. Attaching them to your administration
identity can prevent that identity managing its own attachments. Do not attach
`owner-deployment.json` to `hopwise-developer`: its execute deny still wins.

## 6. Bootstrap the artifact bucket â€” mandatory owner WRITE, no upload yet

Use the exact `artifact_bucket` value in local `setup.json`:
`hopwise-research-ACCOUNT_ID-ap-southeast-2-artifacts` in the reusable naming scheme.
The account-specific review displays the complete name. This is separate from
the stack-created **Bronze** research bucket; do not create the Bronze bucket now.

S3 â†’ Create bucket:

| Setting | Required choice |
| --- | --- |
| Type / region | General purpose / Asia Pacific (Sydney), `ap-southeast-2` |
| Object Ownership | Bucket owner enforced; ACLs disabled |
| Public access | Block all public access; all four controls true |
| Default encryption | SSE-S3, AES256; do not select a customer KMS key |
| Versioning | Enabled (verify in Properties after creation) |
| Object Lock / replication / lifecycle | No new Object Lock or replication; no automatic expiration/deletion rules |

After approved creation: bucket â†’ Permissions â†’ Bucket policy â†’ paste the complete
`artifact-bucket-policy.json` from the local bundle. It has only Deny statements:
TLS required, conditional creation required on `hopwise/bronze/sha256/*`. No public
Allow, ACL or extra principal grant is needed. Identity policies give the planner
conditional AES256 Put/Get and CFN versioned Get on that prefix only.

**Do not use the S3 console Upload button for code:** this workflow requires the
CLI's If-None-Match header and SHA256 checksum. Use section 8 after approval.
Content-addressed keys, conditional creation, checksum checking and pinned version
IDs protect the reviewed artifact. They are not Object Lock/WORM protection against
a privileged owner deleting versions/changing policy. No delete grant or automatic
cleanup is proposed. Retain versions and recheck before executing the change set.

Costs: S3 Standard charges for stored bytes/versions and requests (PUT, HEAD/GET,
LIST); console browsing also creates requests. The existing Sydney model dated
1 December 2026 uses USD0.025/GB-month, USD0.0055/1,000 PUT and USD0.00044/1,000
GET-class requests, before tax/allowances. One 5,255,766-byte version is roughly
USD0.0001/month storage on that assumption. Each retained version adds storage.
These are planning rates, not a new price quote; check Sydney pricing before
approval. SSE-S3 avoids a separate KMS key/decrypt bill for this bucket. Overall
USD5 preferred/USD10 planning ceiling remains; neither is an enforced spend cap.

## 7. Later grants â€” review now; not required to prepare the change set

| Stage | Recipient / console action | File / grant | Lifetime |
| --- | --- | --- | --- |
| Before execution | Separate approved non-root release identity (suggested user `hopwise-release-owner` if none exists). Create customer policy `HopwiseBronzeDeploymentOwner` and attach there only | `owner-deployment.json`: named-stack execute/recover/delete; scoped artifact/plan reads/writes; PassRole only CFN; IAM mutation denied | Around approved deployment/update/rollback windows |
| After disabled deployment, before synthetic smoke | Same release operator if appropriate; customer policy `HopwiseBronzeOperations` | `owner-operations.json`: synthetic invoke, scoped logs/static/recovery, control-item updates, mapping/schedule controls, PassRole scheduler only. Also permits one SSM parameter write/KMS encrypt **for a later approved stage**, not GetParameter/decrypted read | Ongoing trusted operations while resources exist; stage when needed |
| Existing | `hopwise-developer` | `preflight-reader.json` is reference for already attached HopwisePreflightReader | Read-only work |
| Separately approved live cycle only | Approved operator | `live-smoke-addon.json`: worker invoke | Temporary; do not attach now |
| Retired-role cleanup only | Separate maintenance identity without the deployment deny policy | `owner-role-cleanup.json`: remove boundary/inline policies/delete four retired roles | Temporary; do not attach now |

If creating a release IAM user, use the owner administration console, console
access and MFA; never attach the planner policy to it or create long-term access
keys for this guide. Existing federation/temporary credentials are preferable.
For the later `hopwise-owner` CLI profile, browser login needs the AWS-managed
SignInLocalDevelopmentAccess policy; this enables temporary sign-in, not resource
administration. It is optional for console-only execution and is not newly granted
here. See the official CLI login guide below. The CFN service role is **not** a
human login/assumable operator role.

Owner operations can enable as well as stop collection and configure a secret;
it is not a stop-only security boundary. **Do not enter/create a live GTFS key
until isolated synthetic runtime validation passes.** No live-worker addon now.

## 8. Approval checkpoint and next commands

Before any code upload/change set, the owner checks:

- [ ] Account and Sydney identity verified; separate bootstrap/planner/release roles understood.
- [ ] Remaining name/feature checks complete; collisions resolved explicitly.
- [ ] Four exact boundary policies, CFN custom trust/two inline policies and planner attachment reviewed/created by the owner.
- [ ] Artifact bucket is private, ACL-disabled, AES256, versioned, with the exact Deny-only policy and no expiry.
- [ ] New x86 build/template hashes and reviewed static upload plan verified; no old reserved template or placeholder/dummy provenance.
- [ ] Scheduler=false, queue=false, collection=false; no reservations; missing control remains stopped; no GTFS key configured.
- [ ] No historical object/table deletion or TTL/lifecycle added; cost/retention implications accepted.
- [ ] Owner approves **one immutable ZIP upload and CREATE change-set preparation only**. Execution remains a separate review.

The complete subsequent PowerShell commands are in
`build/bronze/owner-review/NEXT_STEPS.ps1.txt`. It is a **text file**, not an
auto-running script: READ/local guards â†’ one approved WRITE upload â†’ local version
pinning â†’ approved WRITE CreateChangeSet â†’ READ-only inspection. It deliberately
contains no ExecuteChangeSet, Lambda invocation, secret setup or live collection.
Do not run it during this preparation increment. The expanded command sequence
and later shutdown/recovery procedure remain in the
[deployment runbook](data_collection_deployment.md#4-immutable-upload-change-set-disabled-stack---write-new-approval-required).

## Security review and optional checks

For the proposed template, all four boundaries equal the corresponding runtime
inline grants; function/role pairings match; bucket/queue resource policies are
Deny-only; the CFN role cannot modify boundary versions, remove boundaries, edit
its own privileges or pass arbitrary roles. The planner cannot execute its own
changes. No AdministratorAccess or broad IAM write grant is proposed.

This is not a blanket guarantee for arbitrary owner-approved templates/code.
Resource-based grants to sessions can bypass implicit boundary denies, and the
execution role controls code and named resource policies. Owner review must keep
those policies Deny-only, preserve role pairings/boundaries and inspect the code
digest, not just trust a stack name. The owner/admin can deliberately change these
protections; do not claim an IAM sandbox against that authority. Exact current
JSON/invariants were checked locally; effective AWS permissions remain untested.

Unavoidable wildcards: region-limited metadata listing; mapping creation with an
exact worker FunctionArn condition; generated mapping UUID tagging within this
account/region (tag APIs do not support that function condition); named log-stream,
stack-ID and content-addressed key suffixes; KMS alias/ViaService/exact-context
restrictions for the one later parameter. Explicit-deny `Resource:*` grants nothing.

Optional: owner-side IAM Access Analyzer policy validation before attachment;
repeat formal lint only if template/build changes; review notification recipients.
Do not add broad read grants, new monitoring resources or run a full unrelated
test suite for this documentation task. No new architecture is required.

References:
[IAM boundaries](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html),
[CFN service role](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html),
[S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html),
[temporary CLI login](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html),
[S3 pricing](https://aws.amazon.com/s3/pricing/).
