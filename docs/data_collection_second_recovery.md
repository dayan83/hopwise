# Second preserved-stack recovery preparation — 21B.3C.3C

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


Local preparation only: no AWS account calls, IAM application, recovery, package
rebuild/upload, invocation, credential/control configuration or activation.
The ignored review bundle is
`build/bronze/correction21b3c3c_20261202T132006Z/`. C3B evidence remains under
`build/bronze/recovery21b3c3b_20261202T130018Z/`, untouched.

## Confirmed failure and smallest correction

C3B sent its one approved UpdateStack. CloudFormation attempted cleanup only of
the failed DispatcherAsyncConfig, but the execution role lacked qualified
DeleteFunctionEventInvokeConfig. The stack reached UPDATE_FAILED; that resource
is DELETE_FAILED, original22 remain CREATE_COMPLETE with identical physical IDs,
none pending. The prior token is consumed.

The existing qualified dispatcher statement is renamed
**DispatcherLatestAsyncCreateReadDelete** and extended with only
`lambda:DeleteFunctionEventInvokeConfig` on the exact dispatcher `$LATEST` ARN.
Put/Get remain; the other sixteen statements, runtime grants/boundaries/trusts,
planner and owner policies remain unchanged. No qualified wildcard, Update/List
or new `lambda:DeleteFunction` permission is added. Previously reviewed unqualified
function-management permissions are preserved, not misrepresented as absent.

Compact CFN resources policy: **6,844** characters; unchanged runtime-roles inline:
**2,733**; aggregate **9,577 / 10,240**, leaving **663**. The owner must confirm
there are still only these two inline policies. Use INLINE bronze-resources,
not a managed policy; formatting whitespace is excluded from these counts.

## Provider lifecycle and missing configuration

The cached Sydney schema declares create=Put, read=Get, delete=Delete,
update=Update and list=ListFunctionEventInvokeConfigs. Its delete handler declares
only DeleteFunctionEventInvokeConfig. C3B proves that handler was reached; it
does not prove that the configuration exists, because authorization failed.
The earlier Put denial and the later owner GET denial cannot establish existence.
No remaining additional permission requirement is concretely demonstrated.

The [Lambda Delete API](https://docs.aws.amazon.com/lambda/latest/api/API_DeleteFunctionEventInvokeConfig.html)
documents ResourceNotFoundException/404 when its target does not exist. The
[provider contract](https://docs.aws.amazon.com/cloudformation-cli/latest/userguide/resource-type-test-contract.html)
requires a delete of an already missing resource to report NotFound. It is unsafe
to assume that adding permission makes a never-created config delete return
success. The cached schema contains no handler implementation or error mapping,
and the active regional provider version was not recorded. Actual error translation
and stack-level handling of NotFound/DELETE_FAILED remain unverified. No new
adapter normalizes 404 to success, no direct API cleanup is proposed. If the next
operation ends in NotFound, another lifecycle denial or an uncertain state, stop
and report; do not grant more permissions or retry automatically.

## Independently verified template finding and proposed baseline

The full saved C3B Original and Processed bodies were independently loaded and
compared with the historical reviewed Processed body, rather than trusting C3B's
summary booleans. All three are exactly equal as complete JSON objects, including:

- All23 IDs, types, properties and dependency structure.
- All conditions, parameter declarations/rules and outputs/metadata.
- Runtime trust/role policies/boundaries and Retain/default-delete settings.
- Three immutable S3 artifact bindings, including the exact version ID.

All17 actual parameter values equal the historical approved values; all three
collection gate values remain the string `false`. The C3B Original differs from
the old SAM Original only in the already-reviewed SAM expansion. There is no
substantive effective configuration difference. The old failed Original comparison
stays **FAIL** in its original report/ledger.

AWS documents [Original versus Processed stages](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/template-macros-troubleshoot-processed-template.html),
the [SAM expansion](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/transform-aws-serverless.html),
and [reuse of the previous template](https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_UpdateStack.html).
The reviewed documentation does not explicitly guarantee that UsePreviousTemplate
on every SAM stack replaces its Original representation with Processed. That
explanation is an inference from the observed request and returned bodies, not a
documented universal behavior.

**Proposed new baseline, requiring explicit owner review:** future Original and
Processed must both equal the complete historical reviewed native Processed
template. Its canonical JSON SHA256 is
`b7b2bb67cc089750d3d5c305df92abd1a5cead9909881ca501398c2b2142cbe7`.
The bundle retains separate files and hashes for each source, structural comparisons,
resource/property fingerprints and the old failed assertion. This is not a rule
that accepts either stage interchangeably or ignores differences. Any changed
property, condition, role, retention setting, artifact version or gate must stop
the next attempt. The baseline proposal is not yet approved or freshly verified.

## Appropriate next request and existing owner permissions

AWS's [preserved-stack Retry procedure](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stack-failure-options.html)
supports an UPDATE_FAILED stack and shows previous-template UpdateStack with
rollback disabled. With unchanged effective configuration and an observed IAM
cleanup denial, this remains the smallest justified proposed operation. The
particular DELETE_FAILED/NotFound orchestration is not fully specified by those
docs; C3B's message about skipped deletion is not authorization for manual cleanup.
Cleanup/reprovisioning is limited to DispatcherAsyncConfig; original22 must be
preserved. No template replacement, new stack, change set, rollback or direct
Lambda write is justified. If this path is rejected/fails, stop for an evidence-based
owner/provider review rather than selecting an alternative automatically.

`HopwiseBronzeRecovery` is unchanged: only UpdateStack on the exact existing
stack, Sydney and explicit reviewed RoleArn. Existing narrowly scoped PassRole
is reused. It authorized C3B's caller path; no new caller permission failure was
observed. Continued attachment/effective access must be confirmed before a future
write, not inferred forever from that success. No policy recreation or extra SAM
permission is proposed. IAM does not enforce previous-template, parameter values,
one attempt or preservation of the22; request review and fresh checks remain required.

The new request has a new token, exact stack ARN, UsePreviousTemplate=true, all17
UsePreviousValue=true parameters, both capabilities, unchanged explicit service
role, DisableRollback=true and RetainExceptOnCreate=false. It supplies no new
template/value/tag/stack policy, validation bypass or direct Lambda action.
Success normally ends UPDATE_COMPLETE; CREATE_COMPLETE is acceptable only with
complete actual-resource validation. An accepted request alone is insufficient.

## Manual owner steps — separate from this local preparation

1. Review complete JSON, action/resource semantic diff, size and proposed native
   Original baseline in the new bundle. Preserve all earlier evidence.
2. With an authorized non-root setup owner, IAM > Roles >
   hopwise-research-cloudformation > Permissions > bronze-resources > Edit > JSON.
   Compare current policy with the C3A before file. If anything differs, stop.
   Replace the **complete inline JSON** with the C3C file after approval. Confirm
   all17 statements, Put/Get/Delete on only dispatcher:$LATEST, unchanged
   bronze-runtime-roles/trust/attachments and aggregate9,577 characters.
3. Do not modify/recreate HopwiseBronzeRecovery, HopwiseBronzeDeploymentOwner,
   SignInLocalDevelopmentAccess, planner, runtime roles or boundaries. Confirm the
   temporary policy still has the exact C3A content and is attached only to the
   release owner; reattach only after separate owner authorization if it was removed.
4. Explicitly approve the new native Original baseline and failed-config-only
   cleanup/reprovision scope, then authorize fresh read-only preflight and one
   concrete new request. Do not reuse C3B's consumed request or token.

## Freshness and one-attempt safeguards

Reusable evidence: C3B owner confirmations of unchanged runtime restrictions,
mapping/provisioned concurrency/control/key absence and lack of observed activity,
plus the standing recovery policy's scope. Reuse only while still applicable with
no intervening changes/activity; repeat a console inspection only if that basis
is uncertain. Do not repeat denied reads merely to reproduce a denial. Keep prior
API denial and owner-confirmation records separate.

Fresh immediately before the next attempt:

- Owner confirms the new three-action inline correction is actually applied.
- Expected separate identities, explicit Sydney, live temporary authorization;
  exact UPDATE_FAILED/DispatcherAsyncConfig DELETE_FAILED,22 complete/zero pending,
  physical IDs and no intervening stack operation.
- Both template stages equal the explicitly approved native baseline; all17
  parameters/capabilities/role unchanged; exact artifact HEAD/checksum/size/AES256;
  three deployed hashes/configurations and compatible quota/headroom.
- Accessible schedule/collector flags disabled, no reservations, empty queues,
  no new raw/capture objects or unexpected activity. Confirm continued applicability
  of owner-only mapping/provisioned/control/key/invocation evidence; investigate
  any new activity rather than claim missing datapoints are measured zero.
- Same approved new request bytes/token, no prior token use/intent; policy and
  source integrity, explicit baseline/cleanup approvals and financial safeguards.

The text-only command defaults all approvals false. It requires a fresh complete
review (<=180seconds), exact request hash, approved baseline, expected identity,
state/parameters/IDs and a new fixed token-attempt directory. The copied request
is rehashed, durable intent written before one call, AWS_MAX_ATTEMPTS=1, normal
TLS with the reviewed CA, explicit profile/region. Any prior intent, denial,
no-updates response, timeout or uncertain outcome stops without resend.

## Acceptance after separately approved recovery

All23 resources must be provisioned, the original22 IDs unchanged, no unexpected
replacement/deletion/activation, exact approved template/parameters/artifact retained.
Read actual dispatcher `$LATEST` EventInvokeConfig: MaximumRetryAttempts=0 and
MaximumEventAgeInSeconds=60. Do not substitute template declarations, default-looking
UI or NotFound for readback. Existing release-owner GET was denied; use authorized
owner-console/metadata evidence or leave UNVERIFIED, without adding read grants here.

Complete runtime role trust/boundary/inline/no-extra checks, function runtime/code/
memory/timeout/roles/log groups, no reserved/provisioned concurrency, private SSE-S3
versioned storage/public blocks/ownership/policy, on-demand protected default-encrypted
no-TTL table, encrypted queues/redrive/retention, disabled mapping/schedule,7-day
logs, alarms actions disabled, credential absent and no unexpected activity/capture.
Keep persistent control absent/stopped. No invocation, key/static/control setup or
activation is needed to verify infrastructure. C3B's detailed owner checklist remains
applicable; missing API access requires manual evidence, not an automatic PASS.

An active trigger/collection state is critical: report and stop. Owner containment
can disable the exact schedule/mapping and leave flags false under separate authority;
no agent containment write is authorized here.

After eventual success, setup owner removes only HopwiseBronzeRecovery from
IAM > Users > hopwise-release-owner > Permissions, verifies detachment, and keeps
standing deployment/sign-in grants and the execution-role configuration grants.
Then a separately approved credential-free21B.4A synthetic test may be considered.
Linux runtime remains unverified. Retain existing costs/budget targets without
credits or hard-cap claims. Current state is historical; no account was contacted.
