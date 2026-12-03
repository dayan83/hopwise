# Proposed IAM configuration — not attached

For the ordered console setup, mandatory versus later grants, artifact bucket
bootstrap and complete local JSON review bundle, use the
[21B.3C.1 owner guide](../../../docs/data_collection_owner_setup.md).
Keep the bootstrap administrator separate from the planner/release executor:
the explicit IAM denies in those policies apply even alongside other grants.

These JSON files are account-independent **templates** containing `ACCOUNT_ID`.
Do not paste placeholders into AWS. Render copy/paste-ready account-specific
versions into ignored local storage using the verified identity metadata:

```powershell
uv run --offline --frozen python -m data_collection.deployment.iam --identity-file build/bronze/preflight21b3b/identity.private.json --output build/bronze/my-iam-review
```

The helper only reads/writes local JSON. It never creates roles, attaches policies,
contacts AWS or reads credential values. Use a new output directory.

**21B.3C.2C:** the current renderer appends only three approved LogGroup metadata
reads after the complete C2A policy. See the
[execution-readiness guide](../../../docs/data_collection_execution_readiness.md)
for suffix/resource-scope evidence, the separate correction bundle and manual
owner steps. `cloudformation-resources.json` and `cloudformation-runtime-roles.json`
are inline policies on one role: the generator enforces their10,240-character
aggregate, not the6,144 managed-policy limit. Other proposals retain their existing
managed-size check. Update only the existing bronze-resources inline policy;
don't recreate the successful change set solely for this external policy change.
No AWS policy or infrastructure is modified by local rendering.

**21B.3C.3A:** the disabled deployment failed on the dispatcher's qualified
`$LATEST` async-configuration ARN. The renderer now preserves all sixteen C2C
statements and appends only `DispatcherLatestAsyncCreateRead` (Put/Get on that
exact qualified dispatcher). See the [preserved-stack recovery guide](../../../docs/data_collection_preserved_recovery.md).
The separately generated `HopwiseBronzeRecovery` proposal grants only UpdateStack
on one existing stack ID, restricted to Sydney and the explicitly supplied reviewed
service role. It is temporary, owner-only, and is not part of normal IAM bundles.
It does not enforce unchanged template/parameter values; request integrity and
fresh owner approval are separate mandatory controls. Do not rerun the consumed
ExecuteChangeSet, upload code, or apply IAM during local preparation.

**Current 21B.3C.3C:** C3B's one approved recovery reached UPDATE_FAILED while
cleaning up DispatcherAsyncConfig (DELETE_FAILED). The same final statement is
now `DispatcherLatestAsyncCreateReadDelete`, adding only the observed qualified
DeleteFunctionEventInvokeConfig permission alongside Put/Get. All other16
statements and all runtime/planner/owner grants are unchanged; no new function
deletion or qualified wildcard grant. The separately reviewed temporary recovery
policy remains sufficient for the proposed UpdateStack. Use the
[second-recovery guide](../../../docs/data_collection_second_recovery.md) for
the explicit native Original baseline, UPDATE_FAILED/DELETE_FAILED guards and
new request token. Do not reuse C3B's consumed request/token or edit old evidence.

For the targeted **21B.3C.2A** SAM-transform correction, use the
[correction and recovery guide](../../../docs/data_collection_sam_recovery.md).
The generator now adds only `AllowReviewedSydneySAMTransform` to the execution
role's `cloudformation-resources.json`: CreateChangeSet on the exact AWS-managed
Sydney transform. Historical owner bundles are not regenerated in place. Replace
only the owner's `bronze-resources` inline policy after review; planner, runtime
boundaries/trusts and deployment artifacts are unchanged. This local correction
does not apply IAM or authorise recovery/execution.

Recommended first owner action is review/attachment of **preflight-reader.json**
only, then repeat read-only quota/name checks. The owner reports this reader was
attached in 21B.3B.1. The 21B.3B.2 shared-concurrency template now fits the recorded
quota10 without reservations. Remaining feature/name/IAM checks precede creation;
the owner accepted an isolated post-deployment synthetic Linux validation gate.
Linux execution remains unverified and no feed may run before that gate passes.

Use the revised proposal under `build/bronze/preflight21b3b2/iam-review/` (or render
a fresh directory), not the older reserved-concurrency bundle. Owner operations
and CFN resource policies no longer grant PutFunctionConcurrency; persistent
stop, Scheduler and SQS mapping controls provide shutdown. No cloud policy was
attached or changed by the local generator.

Policy groups:

- `developer-planner.json`: proposed managed policy for `hopwise-developer`.
  Named-stack change-set preparation and immutable artifact upload. Explicitly
  denies executing/mutating the stack and direct IAM privilege changes.
- `owner-deployment.json`, `owner-operations.json`: proposed policies for a
  **separate approved non-root owner/operator identity**, not additions to the
  planner identity (its explicit deny would still apply).
- `cloudformation-trust.json`: service-only trust for an owner-created execution
  role. `cloudformation-resources.json` and `cloudformation-runtime-roles.json`
  provide its scoped permissions; neither can edit itself or the boundaries.
- `*-boundary.json`: four owner-created managed policies limiting runtime roles.
  Boundaries do not grant permissions by themselves; the SAM inline roles still
  supply the actual grants. The application stack cannot delete these policies.
- `live-smoke-addon.json`: worker invocation permission, **not initially attached**;
  only for a separately approved live cycle.
- `artifact-bucket-policy.json`: TLS and conditional-write enforcement for the
  separately owner-created private, versioned AES256 code bucket. It creates no
  bucket and grants no public access.
- `owner-role-cleanup.json`: separately approved retired-role cleanup. Do not
  attach it to the planner/operator policies that deny boundary removal. Stop
  collection/remove functions first; historical buckets/tables are not deleted.

All runtime role names and boundary ARNs match `infra/bronze/template.json`.
Policies target the default `hopwise` / `research` / `hopwise-bronze-research`
scope. Changing resource identifiers requires regenerating and reviewing policies;
do not broaden ARN patterns as a workaround. No AdministratorAccess or unrestricted
PassRole is proposed. Account-specific copies and setup metadata stay ignored.

See [the preflight and owner instructions](../../../docs/data_collection_preflight.md)
and [deployment runbook](../../../docs/data_collection_deployment.md).
