# Disabled Bronze deployment readiness — 21B.3C.2C

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


**Current C3C local preparation:** see [second recovery](data_collection_second_recovery.md).
C3B ended UPDATE_FAILED on qualified Delete; do not repeat any historical write
below. Native Original-stage baseline and new request/token require owner review.

**Local preparation only. No AWS account calls, IAM application, deployment or
collection is authorised by this document.** Owner review and explicit approval
of the exact execution remain mandatory.

**Historical execution plan:** C3 consumed the one approved ExecuteChangeSet and
finished CREATE_FAILED with 22 resources created. The dispatcher's qualified-ARN
correction and proposed previous-template Retry are described in the
[C3A recovery guide](data_collection_preserved_recovery.md). Do not repeat the
execution procedure below. C3A permits local preparation only, not AWS calls.

## Historical evidence and the three-read correction

The owner inspected the Sydney `AWS::Logs::LogGroup` schema and confirmed the
create/read declarations reported in C2B. Its exact provider version was not
recorded. These are **owner-confirmed declarations**, not observed deployment
failures. The original public Sydney schema and C2B reports remain historical
evidence, not a fresh account inspection in C2C.

The only new execution-role permissions are:

| Action | Scope |
| --- | --- |
| `logs:GetDataProtectionPolicy` | Three exact Hopwise log-group IAM ARNs, each with the documented `:*` suffix |
| `logs:DescribeIndexPolicies` | `Resource: "*"`, `StringEquals aws:RequestedRegion = ap-southeast-2` |
| `logs:DescribeResourcePolicies` | Same Sydney-only wildcard-resource restriction |

The three groups are `/aws/lambda/hopwise-research-dispatcher`,
`/aws/lambda/hopwise-research-worker`, `/aws/lambda/hopwise-research-synthetic`.
The account/prefix/environment use the existing renderer; no account ID is added
to reusable source. No group-name prefix wildcard is used. AWS's
[data-protection permission table](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/data-protection-policy-permissions.html)
specifically shows `log-group:<exact-name>:*` for GetDataProtectionPolicy.
The [LogGroup ARN documentation](https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_LogGroup.html)
distinguishes that IAM ARN from the unsuffixed ARN required for modern tagging.
This suffix does not add log-event actions or access to other named groups.
The [service authorization table](https://docs.aws.amazon.com/service-authorization/latest/reference/list_logs.html)
does not support per-resource scoping for the two Describe actions: named ARNs
would be ineffective, so the wildcard is limited to those two reads and Sydney.

All fourteen C2A statements, including the SAM transform grant, remain unchanged.
The two new statements do not grant legacy tagging, event reading/unmasking,
optional-feature configuration, deletion, IAM administration or execution.
Planner, runtime grants, boundaries and trust are unchanged.

The separately timestamped C2C bundle is identified by
`build/bronze/correction21b3c2c-current.txt`. It includes the complete account-specific
replacement `iam/cloudformation-resources.json`, before/after diff, checksums,
owner evidence, tests and a concrete readiness plan. Preserve all earlier bundles.

## Owner application — manual AWS write, not performed here

1. Review the new bundle's complete policy and semantic/textual diff against C2A.
   Do not use the original C1 or C2A JSON as the new replacement.
2. In the approved account, open **IAM → Roles → hopwise-research-cloudformation
   → Permissions → bronze-resources → Edit → JSON**. Verify the exact role ARN
   against the bundle's setup metadata. If current content differs from the
   preserved fourteen-statement C2A policy, stop and reconcile first.
3. Replace the full existing inline policy with the complete C2C JSON. Review
   that only the three approved reads are added, then save under the same name.
   This remains an **inline role policy**, not a customer-managed policy.
4. Reopen it and compare all sixteen statements/checksum-equivalent JSON. Confirm
   the second inline `bronze-runtime-roles` policy, role trust and all four runtime
   boundaries are unchanged. Record dated owner confirmation; no secrets.
5. The larger resources policy exceeds the 6,144-character managed-policy limit.
   AWS permits up to **10,240 aggregate inline-policy characters per role**;
   the bundle verifies both inline policies together. Owner must also confirm
   no unexpected additional inline policies consume that limit. The renderer now
   enforces the correct aggregate for these two known inline documents while
   retaining the managed-policy limit for other proposals.
   [AWS IAM size limits](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html).

## Separate execution identity — mandatory before execution

Use an owner-approved **non-root identity separate from hopwise-developer**.
The owner chooses/records its exact user or role ARN and temporary authentication
method; this task creates no identity, trust, credential or attachment.

Review the unchanged, previously proposed `owner-deployment.json` in the bundle.
For an existing/dedicated release principal, the authorised owner can create or
verify the customer-managed `HopwiseBronzeDeploymentOwner` policy from that full
document and attach it to the approved release principal only. This is a manual
owner action requiring review. Do not add it to the bootstrap administrator or
the planner, and do not recommend AdministratorAccess. The planner's explicit
execution deny would still apply even with an additional Allow.

The deployment policy permits named-stack execution/read/recovery and exact
service-role passing, not direct IAM administration or runtime-role assumption.
Some recovery/delete actions exist in the reviewed policy, but are **not task
authorisation** to use them. Keep deployment access temporary and separate from
later operational/credential/collection permissions; do not attach operations or
live-smoke add-ons merely to make preflight pass.

Configure a clearly named owner-approved CLI profile, for example `hopwise-owner`,
using the existing approved temporary sign-in flow. Do not silently substitute
this profile for `hopwise`, export keys or create long-lived keys for the plan.
Verify STS account, region, exact approved caller ARN/session-role identity and
non-root status. `hopwise-developer` must retain its existing explicit deny on
ExecuteChangeSet/direct stack changes/IAM modification. Do not test this by
attempting a forbidden write: use reviewed policy/owner evidence or authorised
read-only inspection. Effective grants, session policies, SCPs and boundaries
must be reviewed; local JSON is not an AWS permission simulation.

## Reuse the existing successful change set

Last verified in C2B: **CREATE_COMPLETE / AVAILABLE**, twenty-three Adds,
unchanged Original and Processed templates, stack **REVIEW_IN_PROGRESS**.

`bronze-initial-disabled-recovery-20261202T022557Z-81c5583a`

Use its exact ARN from the C2B receipt, not an inferred/latest name. The execution
role's inline policy is external to the template; the stack/change set still
references the same role ARN. Updating its approved permissions alone does not
change the reviewed resource plan and is not a reason to create another set.
CloudFormation uses the associated [service role](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html)
for stack operations. This reuse conclusion is conditional on fresh service
status and unchanged templates/parameters/bindings; C2C performs no AWS reads.

Stop if the set is missing, failed, executed, obsolete/unavailable, the stack has
left REVIEW_IN_PROGRESS, other operations intervened, or any reviewed input must
change. Such cases may require a newly reviewed change set or recovery, with
separate approval. Do not automatically recreate, update, delete or re-upload.
IAM eventual consistency and untested provider execution remain limitations;
successfully preparing a set is not a guarantee it will deploy.

## Fresh read-only gates for the next increment

1. Owner confirms the corrected inline policy, approved separate execution
   identity, budget/notification checks and acceptance of gross costs without
   credits. Retain USD5 target/USD10 planning ceiling as planning values, not
   caps. Existing credit balances/eligibility and AWS Support outcome aren't
   independently verified here. Reconfirm no active collection or live key.
2. Verify owner execution account/profile/caller/region explicitly; no root,
   developer execution or automatic profile fallback. Check current shared
   Lambda quota/headroom (last10/unreserved10), no reservations and no unexpected
   functions/resources. Do not request a quota increase or change the account plan.
3. Verify exact immutable object **version** with expected-owner HeadObject and
   checksum mode: SHA256,5,255,766bytes,AES256,version match the original receipt.
   Validate local ZIP/built/published template/parameters and historical bundle
   hashes. All three function code bindings must use that version. No upload.
4. Describe exact stack and selected set. Require same stack ID/role,
   REVIEW_IN_PROGRESS, CREATE_COMPLETE/AVAILABLE, no execution/nested stack
   surprises, exact twenty-three native logical IDs/types as Add only. Inspect
   every paginated change and Original/Processed templates against preserved C2B
   copies. No unexpected replacements/removals/modifications or altered options.
5. Recheck collection/queue/schedule false, no reservations, same role boundaries/
   trusts, private encrypted retained resources, no custom initializer/live secret
   or benchmark window. Inspect exact names for conflicts. The two SQS names
   previously returned ambiguous NonExistentQueue; owner-console Sydney queue
   absence checks are required if restricted developer reads remain inconclusive.
6. Confirm runtime-role/log-group/queue/table/bucket/schedule/alarm names are still
   unused as intended. A denied read is UNVERIFIED, not absent. Use existing
   authorised owner-console reads where the release policy lacks IAM/log/alarm/
   control metadata permissions; do not add broad grants or attach later-stage
   policies automatically. Stop before execution if a mandatory check is unresolved.
7. Archive fresh set descriptions, both templates, parameters, IDs, current policy
   confirmation and review results into a new ignored directory with checksums.
   Preserve earlier local reports. AWS documents that executing a set deletes
   other change sets for that stack, so the failed set's historical evidence must
   be archived before execution; don't promise that failed set remains in AWS.
   This service-managed side effect must be acknowledged in the future approval.

## Explicit execution boundary and monitoring

Present the concrete preflight results and exact existing change-set ARN for
owner approval. **No execution is approved by C2C.** The future approval should
also state the failure/rollback choice. For the first controlled disabled attempt,
the proposed choice is **preserve resources on failure** (`DisableRollback=true`,
`RetainExceptOnCreate=false`) with no automatic cleanup. Current historical
OnStackFailure is unset; recheck that before proposing these Execute options.
If the owner chooses another rollback behaviour or the API disallows the option
combination, stop and obtain an approved revised request, not an automatic fallback.

Use one deliberate ExecuteChangeSet request against the exact ARN under the
approved execution identity, CLI retries1 and a unique recorded client token.
A timeout/uncertain response is not permission to execute again. Inspect status
and events read-only first. No direct CreateStack/UpdateStack, role-policy change,
Lambda invoke, key setup or trigger activation is part of execution scope.

Monitor DescribeStacks/DescribeStackEvents with bounded waits and report progress.
Acceptance is **CREATE_COMPLETE**, not merely an accepted request or an event
showing one resource completed. Capture elapsed time and sanitized event status.
Any CREATE_FAILED, rollback status, unexpected resource/activation or prolonged
uncertain state causes a stop and partial-state report. With preserve-on-failure,
some resources may remain created/billable. Do not automatically delete them,
relax IAM, retry execution or initiate rollback/continue-update-rollback.

Retain/Retain policies and DynamoDB deletion protection intentionally preserve
data/roles. Other resources have default deletion behaviour, and resource
providers can fail during partially completed creation. Restricted cleanup
permissions may limit recovery even for empty first-deployment resources. No
guaranteed clean rollback is asserted. Prepare a concrete remaining-resource and
cost inventory for separate owner recovery approval; never delete research data.

## Post-deployment acceptance — read only, no Lambda invocation

- Enumerate all23 completed stack resources and actual IDs against the approved
  inventory; no unexpected custom resources or new costs/services.
- Verify four runtime IAM roles' exact trusts, boundary ARNs and inline policies
  against reviewed documents, with existing owner read access if necessary.
- Verify three Lambda functions' Python3.11/x86_64/code SHA and pinned template
  version, memory/timeouts128/256MiB and10/20s, execution roles/log groups,
  BRONZE_ENABLED=false on dispatcher/worker and no reserved concurrency.
  Do not log GetFunction's signed download URL; use a sanitized query/config view.
- Verify private S3/public blocks/ownership/SSE-S3/versioning/TLS/conditional writes,
  DDB on-demand/protection/default encryption/no TTL and retained-data settings.
- Verify encrypted slots/DLQ, mapping disabled/batch1/concurrency2, schedule
  DISABLED/minuteUTC/no retry; log groups7days; two alarm actions off.
- Verify missing/false control item via an authorised read of only `pk=control`,
  not a write or history scan. If unavailable, keep UNVERIFIED. Confirm no live
  credential was configured using metadata/owner evidence; never retrieve it.
- Verify no automatic invocations/captures or unexpected activation. Do not
  initialize controls, upload static data or configure credentials to test this.

The later credential-free synthetic Lambda import/configuration smoke test
requires its own explicit approval, logs-only synthetic role and disabled gates.
Linux compatibility remains UNVERIFIED until it passes. No live GTFS/OpenAI,
unattended collection or Silver/Gold pipeline is implied.

## Decision

**Conditional GO to seek execution approval** once the owner applies/verifies
this correction, prepares the separate execution identity and every fresh gate
passes. **NO-GO to execute now.** Remaining mandatory manual steps aren't proof
of an implementation defect; provider-version identification/effective account
permissions and Linux execution remain explicitly limited evidence. No further
speculative grants or architecture changes are proposed.

References: [IAM quotas](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html),
[service role](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html),
[ExecuteChangeSet options and side effects](https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_ExecuteChangeSet.html).
