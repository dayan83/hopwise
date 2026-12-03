# Preserved-stack recovery preparation — 21B.3C.3A

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


**Historical C3A plan.** C3B consumed its recovery request and reached UPDATE_FAILED
with DispatcherAsyncConfig DELETE_FAILED. Use the [C3C second-recovery preparation](data_collection_second_recovery.md)
for the qualified Delete correction and proposed native Original baseline. The
old CREATE_FAILED-only procedure and token below must not be reused or bypassed.

Local preparation only. No AWS account calls, IAM application, stack mutation,
invocation, upload or collection activation are authorized by this guide.
Historical evidence is under `build/bronze/deployment21b3c3_20261202T114133Z/`;
the versioned correction bundle is under
`build/bronze/correction21b3c3a_20261202T121216Z/`. Both stay ignored.

The C3 stack last reached CREATE_FAILED: 22 completed resources, only
DispatcherAsyncConfig failed, none pending. A fresh read must establish whether
that state still holds before any separately approved recovery.

## Exact permission changes

The canonical IAM renderer preserves the entire sixteen-statement C2C resources
policy and appends PutFunctionEventInvokeConfig and GetFunctionEventInvokeConfig
on the exact dispatcher ARN qualified by `$LATEST`. No `:*` function grant,
update/delete/list action, runtime boundary, trust or planner change is added.
The failure was an HTTP 403 on Put: the previous unqualified function resource
did not match the qualified request. [Lambda ARN matching](https://docs.aws.amazon.com/lambda/latest/dg/lambda-api-permissions-ref.html)
explains this distinction.

The complete account-specific CFN resources policy is **6,797 characters**, the
unchanged runtime-roles inline policy **2,733**, aggregate **9,530 / 10,240**,
leaving **710**. Counts use compact JSON, excluding formatting whitespace. The
resources document must remain an inline policy, not a 6,144-character managed
policy. The owner must confirm no extra inline policy consumes this aggregate.
See [IAM size limits](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html).

The separate temporary **HopwiseBronzeRecovery** managed-policy proposal grants
only UpdateStack on the **existing exact stack ID**, with Sydney RequestedRegion
and the reviewed CloudFormation RoleArn required. The proposed request explicitly
supplies that RoleARN, so the condition does not rely on an omitted/default role.
The existing deployment policy already permits PassRole for that exact role only
to cloudformation.amazonaws.com; no extra PassRole grant is needed. This proposal
belongs only on hopwise-release-owner, never hopwise-developer or a runtime role.
The developer's explicit execution/direct-stack denies remain intact.

These conditions do **not** enforce UsePreviousTemplate, unchanged parameters,
disabled gates, request token, or a one-attempt limit. Those are reviewed-request,
fresh-check and operator controls, not supported IAM guarantees. The temporary
permission can update the named stack with the allowed service role; detach it
after recovery. The service role's existing least-privilege restrictions remain
essential. See the [CloudFormation authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_awscloudformation.html)
and [service-role behavior](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html).

## Handler and transform assessment

The preserved Sydney EventInvokeConfig schema declares create=Put, read=Get,
update=Update, delete=Delete, list=ListFunctionEventInvokeConfigs. FunctionName and
Qualifier are create-only properties. The observed failure was the create path's
initial Put; no async configuration was confirmed installed. With unchanged
desired properties, Retry is expected to resume failed provisioning through
create/read. This is an assessment, not proof of AWS's internal dispatch sequence.
Public documentation does not promise the exact handler sequence for this case.
No evidence yet requires qualified Update/Delete/List for this specific retry;
do not add them speculatively. Stop and report a different handler denial before
considering any further permission change. The [resource schema reference](https://docs.aws.amazon.com/cloudformation-cli/latest/userguide/resource-type-schema.html)
describes handler-specific permissions.

One residual **delete-path risk** needs owner awareness: the failure-options
documentation warns that resources without a last stable state may be deleted on
a subsequent operation. That does not establish cleanup of this denied-Put
resource, but prevents ruling out its Delete handler. A qualified Delete grant
would need separate evidence/review; it is not included here.

Keep both reviewed capabilities, including CAPABILITY_AUTO_EXPAND. The unchanged
execution role already permits CreateChangeSet on the exact AWS-managed Sydney
SAM transform. The cited SAM permission example addresses change-set creation;
it does not establish an extra caller grant for this previous-template Retry.
No new transform permission is proposed for either identity. Cached processed
templates do not guarantee a managed macro can never be reprocessed; compare
templates before/after and stop on unexpected processing or permission failures.
See [CloudFormation IAM transform guidance](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/control-access-with-iam.html).

## Owner application — only after separate review

1. Use an existing authorized non-root account-owner setup identity, not the
   developer or release identity whose explicit IAM denies prevent policy editing.
2. IAM > Roles > hopwise-research-cloudformation > Permissions > bronze-resources
   > Edit policy > JSON. First compare current complete JSON against the C2C
   before file in the correction bundle. If different, stop. Replace with the
   **complete** `iam/cloudformation-resources.json` from the new bundle; inspect
   all 17 statements and its checksum. Keep bronze-runtime-roles, trust,
   boundaries and managed-policy attachments unchanged. Check the full inline sum.
3. IAM > Policies > Create policy > JSON: use the complete temporary
   `iam/owner-recovery.json`, name it HopwiseBronzeRecovery. If that policy name
   already exists, inspect and stop for review rather than overwrite/reuse it
   automatically. Do not alter HopwiseBronzeDeploymentOwner or HopwiseBronzePlanner.
4. IAM > Users > hopwise-release-owner > Add permissions > Attach policies
   directly: attach only the reviewed HopwiseBronzeRecovery. Confirm the exact
   stack UUID, Sydney condition and role condition. Record policy content/hash
   and attachment evidence separately; allow for IAM propagation.
5. Complete safety group A, then obtain explicit approval of the exact recovery
   request and a fresh read-only preflight. Policy application alone is not
   authorization to update the stack.
6. After a successful separately approved recovery and acceptance, the setup
   owner opens IAM > Users > hopwise-release-owner > Permissions, selects only
   HopwiseBronzeRecovery, chooses Remove and confirms. Reopen Permissions and
   verify the attachment is gone. Do not remove the standing deployment policy. Removing
   the unused managed policy itself is optional and separately approved. Keep
   the required execution-role Put/Get correction for future resource readback.

## A — safety-critical gates before recovery

All require fresh evidence. C3's prior API checks retain their timestamps and
denied statuses; owner confirmations are recorded separately, not relabelled PASS.

- **Worker mapping disabled:** Lambda > hopwise-research-worker > Configuration
  > Triggers > mapping `5b24bb34-e6f1-4095-b6c8-4562d9bddfd3`: Disabled; queue
  hopwise-research-slots, batch 1, max concurrency 2. C3 GetEventSourceMapping denied.
- **Schedule DISABLED:** Scheduler > hopwise-research-collection >
  hopwise-research-minute. Expected dispatcher target/role, no retries. Existing
  owner GetSchedule permission can verify this independently.
- **BRONZE_ENABLED=false** on dispatcher and worker, unchanged code hashes and
  no reserved concurrency. Read only the enable flag/safe metadata; do not dump
  environment variables or request signed code-download URLs.
- **Persistent stop:** DynamoDB table hopwise-research-coordination > exact Get
  of pk=control; absent or enabled BOOL false. No initialization or editing. The
  existing owner GetItem read was denied.
- **GTFS credential absent:** Parameter Store > Sydney > metadata filter exact
  /hopwise/research/gtfs-rt-key; absent. Never retrieve/decrypt a value. C3 metadata
  read was denied; a pre-deployment absence confirmation is not a fresh check.
- **No provisioned concurrency:** Lambda > Concurrency for dispatcher, worker
  and synthetic, all versions/aliases; none configured. These three C3 reads
  were denied. Do not grant extra reads merely to avoid the console checks.
- **No unexpected activity:** verify empty waiting/in-flight/delayed SQS counts,
  no new Bronze raw/capture objects and no unexpected Lambda Invocations since
  C3. Existing CLI reads can inspect queue counts/object prefixes. Use authorized
  CloudWatch console for per-function Sum; missing datapoints are not measured
  zero. Investigate nonzero activity rather than automatically proceeding.
- **Reviewed policies and request:** exact C3 stack/role/state, 22 complete/one
  failed/zero pending, previous templates and all 17 parameter values, same ZIP
  hash/version/size/AES256, correct IAM corrections, expected non-root owner,
  explicit region, no concurrent stack operation. Retain financial safeguards.

The six denied API checks were mapping, provisioned concurrency on three
functions, control item and credential metadata. None is resolved automatically
by this local increment. Full details remain in C3's manual-verification.json.

If an active trigger or collection state is found, report it immediately and
stop. Owner containment is disabling the named schedule and exact mapping while
keeping collection flags false, no credentials/control writes/invocations.
Any containment write still requires separate authority; this task performs none.

## Exact future request and monitoring

The bundle contains `update-stack.PROPOSED.json` and its SHA256, plus
`RECOVERY_COMMAND.PROPOSED.ps1.txt`. The command is text-only, disabled by default,
and requires separate approval, completed fresh preflight evidence, a matching
request hash, expected owner identity and a durable one-attempt intent record.
It is **not executed by rendering or tests**. A prior intent or an uncertain
response prevents automatic resend.

The request uses the exact existing stack ARN, UsePreviousTemplate=true, all 17
parameters with UsePreviousValue=true, both reviewed capabilities, explicit
existing RoleARN, DisableRollback=true, RetainExceptOnCreate=false and a newly
recorded unique token. No replacement template, values, tags, stack policy or
rollback trigger is supplied. UpdateStack supports both failure flags; OnFailure
and OnStackFailure are not UpdateStack fields. Its [API reference](https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_UpdateStack.html)
documents the request options. The installed CLI model is checked offline too.

AWS documents previous-template UpdateStack for Retry after a permission repair.
The example ends UPDATE_COMPLETE; accept CREATE_COMPLETE or UPDATE_COMPLETE only
as the start of actual-resource acceptance, not proof of success. Monitor bounded
stack status/events, including every independent path, retain the new token and
timestamps. On failure/rollback, mismatch, unknown response or deadline: read-only
inspection, preserve resources and stop. Never resend ExecuteChangeSet, reupload,
delete/recreate the stack or auto-clean up. See [failure recovery options](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stack-failure-options.html).

## B — full acceptance after successful recovery, before synthetic testing

- Exactly 23 expected IDs/types, all successfully provisioned; preserve physical
  IDs of the original 22. Reject unexpected replacements, deletions or resources.
- Read actual dispatcher `$LATEST` EventInvokeConfig: MaximumRetryAttempts=0 and
  MaximumEventAgeInSeconds=60. A template declaration is insufficient. Existing
  release-owner API permissions lack this read; use an authorized owner console
  or separately reviewed metadata access, not direct configuration writes.
- Recheck every group A gate; no secret/static/control configuration to test it.
- Verify four runtime role trusts, exact inline grants and permissions boundaries,
  no extras, matching reviewed account-specific IAM and processed template.
- Verify three function runtimes/architectures/memory/timeouts/code hashes/roles,
  no reserved/provisioned concurrency; do not invoke.
- Bronze bucket: private, all public blocks, ACLs disabled/BucketOwnerEnforced,
  SSE-S3, versioning, reviewed policy, retained data. DynamoDB: on-demand, deletion
  protection, default encryption and no TTL. Do not delete research receipts.
- Both queues: encryption, retention, visibility, redrive; disabled mapping batch
  and max concurrency. Schedule target/group/role disabled. No unexpected messages.
- Three log groups, 7-day retention; two alarms actions disabled; no unexpected
  invocation/capture. Compare all original and processed templates and artifacts.
- Use existing API permissions where available and targeted owner-console reads
  for the remaining properties, as listed in the C3 acceptance checklist.

Only then consider separately approved 21B.4A, a credential-free synthetic Lambda
test. Linux runtime compatibility is still unverified; no live GTFS or OpenAI call
is part of recovery or synthetic acceptance. Partial resources may remain billable.
Keep USD5 target / USD10 planning ceiling and existing gross estimates; they are
not hard caps and do not rely on credits.

## Local validation

Pure `data_collection.deployment.recovery` helpers check saved metadata, request
shape, inventory and status transitions. They import no AWS client and execute
nothing. Targeted tests block sockets and cover qualified scope, exact stack/role,
denies, policy sizes, false gates, previous values, completion/failure handling,
replacements and actual async-config readback. Protected hashes establish that
ZIP/templates/runtime and historical bundles remain unchanged. This is not an
effective AWS IAM simulation or a fresh account verification.
