# AWS preflight and IAM review — through Increment 21B.3B.2

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


**The quota blocker is resolved by the 21B.3B.2 shared-concurrency template.**
No quota increase or plan upgrade is required for the recorded 10-slot account.
Technical compatibility is GO; immediate resource creation remains NO-GO until
the owner completes the remaining name/feature checks, IAM/artifact bootstrap and
concrete change-set review/approval. Linux validation remains deferred to the
accepted isolated post-deployment synthetic test. Live/unattended collection is
not approved. This increment made no authenticated AWS calls or AWS changes.

## 21B.3B.2 shared-concurrency decision

`ReservedConcurrentExecutions` is **omitted**, not zero, for dispatcher, worker
and synthetic functions, including SAM Globals and transformed Lambda resources.
The SQS mapping still has maximum concurrency 2. All three enable gates default
false; an absent persistent control record means stopped. The 23-resource design,
runtime code, hard deadlines, locks, feed rate controls and historical retention
are unchanged. A quota of 10 can host these shared executions without allocating
reservations or invoking the 100-unreserved reservation rule.

The local validator optionally reads a saved Lambda GetAccountSettings JSON via
`--account-settings`. It checks four planned shared slots (two SQS workers, one
dispatcher and one sequential synthetic test) as conservative operating headroom,
**not an AWS minimum or an enforced four-invocation cap**. The recorded quota 10 /
unreserved 10 passes with six slots beyond that planning footprint. Recheck before
deployment; shared capacity can be consumed by other functions.

### Reviewed safety dependencies and worst cases

| Situation | Execution / safety effect |
| --- | --- |
| Ordinary delivery | One dispatcher sends two stable minute-derived slot IDs; mapping invokes at most two workers; only one can hold the global lease |
| Duplicate dispatchers | Without a function cap, several can enqueue duplicates. Ten duplicate invocations can enqueue 20 messages, still only two distinct slot IDs for that minute |
| Duplicate/concurrent workers | The mapping cap covers this source only. Even if direct invokes create ten workers, the atomic control/slot transaction permits one global lease owner; claims never expire or get reused |
| Provider rate protection | A persistent 25s start-spacing gate and monotonic last-slot gate survive lease release. Each accepted cycle attempts each of two feeds once. No HTTP/SDK application retries |
| Long/failed invocation | Hard worker timeout <=20s versus 40s lease; lease cannot be stolen while the old permitted invocation is alive. SQS batches reporting >20s remaining are rejected |
| Throttling, late delivery, retries | Delivery more than 20s after its actual due time is discarded. Late dispatch >=60s after its logical minute is discarded. Duplicate claims cannot refetch; missing captures remain gaps |
| Partial writes / abrupt termination | Immutable raw objects and per-feed prepared receipts survive; storage-only reconciliation never refetches old feeds. A lost response remains an explicit unknown |
| Stop during a fetch | An already authorised HTTP call may finish after stop; the next feed rechecks the persistent gate. Existing writes may complete safely. Stop does not recall running work |
| Shared-pool contention | Regional quota 10 caps simultaneous executions, not invocation totals/cost. Other functions or duplicates can starve dispatch/collection and create missing samples, rather than catch-up bursts |

The SQS cap is not a function-wide throttle, and the lease is not a Lambda compute
limit. Reserved concurrency previously gave execution isolation/upper bounds but
was not the live-GTFS mutual-exclusion mechanism. Persistent gates remain essential
for direct invocations, extra mappings, service duplicates and crash recovery.
All producers for this key must keep using the same coordinator; do not add a
parallel collector/table. Restrict invoke permissions and run synthetic tests
sequentially with collection off. Shared execution does not guarantee exact 30s
sampling or preserve availability under unrelated account traffic.

Scheduler retries and dispatcher function-error retries remain zero. AWS may
still redeliver async events on throttling/service errors within the configured
60s maximum age, and Standard SQS may redeliver (maxReceiveCount 2). These are
separate from application HTTP retries. Stable slots, stale rejection and durable
claims provide safety; do not describe delivery as exactly once or retry-free.

### Shutdown and permissions correction

Use persistent `control.enabled=false`, disable Scheduler and disable the SQS
mapping, then restore all three deployment gates to false through a reviewed
update. Verify states, preserve lease/rate/receipt history, and allow already
running work to drain within the 20s timeout (40s before considering a lease
expired). Delayed messages are rejected on later delivery; do not bulk-redrive
stale work. No step sets reserved concurrency to zero or restores a reservation.

The proposed owner-operations and CFN resource policies no longer grant
PutFunctionConcurrency. CFN retains Get/DeleteFunctionConcurrency for observation
and removal of old settings, not as a shutdown dependency. Runtime grants and
four owner-managed boundaries are unchanged. Fresh local proposals are under
`build/bronze/preflight21b3b2/iam-review/`; old account-specific bundles/templates
still describe the reserved design and must not be used for deployment.

No new paid resource, poller or warm capacity is added. The existing illustrative
USD 5.30–5.40 gross / USD 3.29 with eligible allowances model and USD5 preferred /
USD10 planning ceiling remain. Removing free reservations does not create a
discount. Duplicate/throttled invocations can add Lambda/SQS/DynamoDB/log charges;
shared concurrency is not a spending cap. Measure those and missing samples in
the later bounded cloud trial; no cloud latency or cost measurement was made.

## Account evidence (21B.3B.1 snapshot)


Repeated on **2 December 2026, 00:33–00:35 AEDT** (1 December, 13:33–13:35 UTC).
Profile `hopwise`, configured and explicit region `ap-southeast-2`, authenticated
IAM user `hopwise-developer`, account `<owner-account>`; the account matches the
previous verified identity and is not root. Credential values were not inspected
or printed. STS does not establish MFA enforcement or the account billing plan.

### Actual quota and headroom

| Setting | Verified value |
| --- | ---: |
| Lambda AccountLimit.ConcurrentExecutions | 10 |
| Lambda AccountLimit.UnreservedConcurrentExecutions | 10 |
| Existing reserved allocation (difference of the above) | 0 |
| AccountUsage.FunctionCount / TotalCodeSize | 0 / 0 bytes |
| Service Quotas `lambda/L-B99A9384` | 10; Adjustable=true; regional |
| Remaining positive reservation capacity under the 100-unreserved rule | 0 |
| Previous 21B.3B.1 design reservations (superseded) | 1 / 2 / 1 |
| Minimum for that previous reserved design (not required now) | 104 |
| Lambda code-storage quota | 322,122,547,200 bytes (300 GiB) |
| Per-package compressed / unpacked limits | 52,428,800 / 262,144,000 bytes |

The x86 artifact (5,255,766 bytes; 16,159,966 unpacked) fits the returned package
limits. There is no existing Lambda code allocation in this region.

The previous reserved template was blocked by these actual values and
[AWS's reservation rule](https://docs.aws.amazon.com/lambda/latest/dg/configuration-concurrency.html).
Its 104-slot requirement is historical, **not** a current deployment prerequisite.
The approved 21B.3B.2 correction above uses shared concurrency and preserves the
independent [SQS maximum of 2](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html).
No new account read or quota request was performed in this increment. Other
account restrictions/creation permissions remain unverified until owner checks
and the controlled deployment; this offline compatibility result is not a claim
that a real mapping/function was created successfully.

### Resource and stack names

| Target | Observed result | Conclusion |
| --- | --- | --- |
| `hopwise-bronze-research` | DescribeStacks ValidationError, stack does not exist | No existing named stack reported |
| `hopwise-research-{dispatcher,worker,synthetic}` | All ResourceNotFoundException | No function-name conflicts reported; regional function count is zero |
| `hopwise-research-coordination` | ResourceNotFoundException | No existing named table reported |
| `hopwise-research-collection/hopwise-research-minute` | ResourceNotFoundException | No existing named schedule reported |
| Both account-qualified Bronze/artifact bucket names | HeadBucket 404; GetBucketLocation NoSuchBucket | No existing buckets reported; globally unique names are not reserved by these reads |
| `hopwise-research-{slots,dlq}` | AWS.SimpleQueueService.NonExistentQueue | No queue URLs returned; this error can also mean inaccessible, so owner confirmation remains |
| `hopwise-research-collection` schedule group | AccessDeniedException | Name conflict unverified |
| CFN execution role and four runtime roles | AccessDenied | Name conflicts unverified |
| Three `/aws/lambda/hopwise-research-*` log groups | AccessDeniedException | Name conflicts unverified |
| Two named worker alarms | AccessDenied | Name conflicts unverified |

These are point-in-time observations, not name reservations or proof of creation
permissions. Original 21B.3B denials remain preserved in the previous local report;
the newly successful reads supersede those specific blockers.

### Remaining permissions and service-availability limits

There were **24 AWS read operations**, including identity: 3 successful responses,
6 explicit not-found responses, 6 bucket/queue error responses and 9 denials.
The separate local configured-region lookup also succeeded. No retries or
credential/principal switches were used.

| Denied action | Target / owner follow-up |
| --- | --- |
| `scheduler:GetScheduleGroup` | Exact `hopwise-research-collection` group |
| `iam:GetRole` (five calls) | `hopwise-research-cloudformation` and dispatcher/worker/synthetic/scheduler `-runtime` roles |
| `logs:DescribeLogGroups` | Prefix `/aws/lambda/hopwise-research-`; this API needs regional metadata listing permission |
| `cloudwatch:DescribeAlarms` | `hopwise-research-worker-errors` and `hopwise-research-worker-missing` |
| `servicequotas:ListServiceQuotas` | Other Lambda quotas; concurrency's exact GetServiceQuota succeeded |

The approved reader policy intentionally omits these actions. The owner can
complete these checks in an existing authorised console session, or separately
review a small read-only extension: exact group/role/alarm ARNs for the scoped
APIs; region-limited `Resource: "*"` for DescribeLogGroups/ListServiceQuotas.
Do not change or attach policies automatically. Other service quotas, IAM boundary
policy-name availability, account billing/Free-plan feature entitlement and write
permissions have not been established. Service endpoints responded, but that does
not prove permission to create every planned resource. No explicit plan restriction
was returned by these reads; this is not evidence of unrestricted service access.

Owner verification of billing-plan features and remaining relevant quotas stays
manual. Do not manufacture resources, traffic or recurring invocations to raise
new-account quotas. No AWS plan upgrade or additional architecture is proposed.

The initial STS attempt failed TLS certificate verification. Verification was
preserved by exporting existing trusted **public** Windows root/intermediate
certificates to ignored `build/bronze/preflight21b3b/windows-trust.pem` and setting
`AWS_CA_BUNDLE` in the check's child process only. No `--no-verify-ssl`, credential
export, system trust change or AWS profile change was used. Future local checks
may need this reviewed CA bundle; do not disable TLS verification.

## Formal local evidence

SAM CLI and Docker are absent. WSL's executable exists, but no usable WSL/Linux
installation is available. Additional tools ran in isolated uv cache environments,
not the project environment or system installation:

- **cfn-lint 1.61.0**: source template and SAM-transformed template both exit 0,
  **zero errors/warnings**. The original source had four warnings: three redundant
  log-group dependencies and an optional empty StartDate. Dependencies were
  removed; optional dates now require both bounds, with a separate paired-date
  rule even while collection is off.
- **aws-sam-translator 1.118.0**: locally expanded the three SAM functions, yielding
  **23 CloudFormation resources**. Credentials/IMDS were disabled and Python
  socket connections blocked. No managed-policy lookup was needed. This is a real
  local SAM transform, not a claim that cfn-lint itself expanded SAM.
- The targeted validator now checks **80 safety invariants**, plus one when a local
  account snapshot is supplied (**81 passed with the recorded quota10 snapshot**), separately from
  schema validation. Runtime roles have exact names, owner-managed boundaries and
  Retain/UpdateReplacePolicy. Named alarms permit exact IAM scoping.
- Proposed actions, resource-scope support and condition-key applicability were
  cross-checked against AWS's public service-authorization JSON: **297 action
  statements, zero issues**. This is not Access Analyzer, IAM simulation or proof
  of effective permissions. Actual handler permissions remain a deployment gate.

Current evidence stays ignored in `build/bronze/preflight21b3b2/`: source/transformed lint,
built-template lint, transformed resources, quota snapshot, fresh x86 manifest,
local IAM proposal and validation report. Historical evidence remains unchanged
under `build/bronze/preflight21b3b/`: source/transformed lint
JSON, transformed template, account report, public service references, policy
audit, build manifest and account-specific policy proposals. The identity file
contains public account/ARN metadata, not credentials, and is not release content.

The fresh **x86_64** ZIP is 5,255,766 bytes (16,159,966 unpacked), SHA-256
`e5bb5d56b933075ac607489b35e00e13a615b2b0d2c7244e324961f9a9ed9b9d`.
Its hash matches 21B.3A because runtime sources/dependencies are unchanged. Its
adjacent template has changed: use `build/bronze/preflight21b3b2/x86_64/template.json`,
not an old reserved template. `build.json` binds both checksums. ARM remains a future comparison.

**Linux imports/execution are NOT verified.** In 21B.3B.1 the owner accepted
deferring this validation to an isolated synthetic Lambda smoke test **after
controlled disabled infrastructure deployment**. A local Linux test is no longer
a prerequisite to that narrowly scoped creation, but synthetic Linux validation
must pass before any live-feed approval. This acceptance does not authorise
deployment or invocation during preflight. Keep all collection gates false and
use the dedicated logs-only role: no live GTFS endpoints, live-key retrieval or
recurring collection. Do not configure/retrieve the GTFS secret for this test.
The existing synthetic entry point exercises protobuf/profile/compression, not
every boto3 client or both real handler imports. A Linux import probe must also
import boto3/Pydantic and `cloud.runtime`, call both handlers with the enable flag
off, and verify missing configuration fails safely with network blocked/mocked.
Do not treat a successful synthetic payload alone as complete handler validation.

## Proposed permissions and manual owner setup

Tracked [IAM JSON](../infra/bronze/iam/) uses `ACCOUNT_ID` placeholders. Locally
rendered, copy/paste-ready files are under
`build/bronze/preflight21b3b2/iam-review/`. They target exactly the default
`hopwise` / `research` / `hopwise-bronze-research` names. Review the JSON and ZIP,
not only this description. Use a separate existing non-root, MFA-protected owner
session for bootstrap; do not give `hopwise-developer` AdministratorAccess.

1. **Preflight reader completed by owner:** attachment was reported in 21B.3B.1,
   and identity/account/concurrency/core resource reads now work. Do not repeat
   the attachment. Review the shared-concurrency correction and complete the remaining owner-only
   name/feature checks above before proceeding with deployment permissions.
2. After quota/name/feature review and separate infrastructure approval, create
   four customer-managed policies, default IAM path `/`, from the boundary files:

   | Policy name | Source |
   | --- | --- |
   | `hopwise-research-DispatcherBoundary` | `dispatcher-boundary.json` |
   | `hopwise-research-WorkerBoundary` | `worker-boundary.json` |
   | `hopwise-research-SyntheticBoundary` | `synthetic-boundary.json` |
   | `hopwise-research-SchedulerBoundary` | `scheduler-boundary.json` |

   Boundaries cap runtime role grants; they do not grant access by themselves.
   Only the owner can maintain them. The application stack neither creates nor
   edits these managed policies. Do not attach them as ordinary broad user grants.
3. Create IAM role `hopwise-research-cloudformation` with the exact custom trust
   JSON `cloudformation-trust.json` (CloudFormation service principal only). Add
   two inline policies named `bronze-resources` and `bronze-runtime-roles` from
   `cloudformation-resources.json` and `cloudformation-runtime-roles.json`.
   Their combined compact size is below the 10,240-character inline-role limit;
   individual proposed managed policies are below 6,144 characters.
4. Create a managed policy from `developer-planner.json` and attach to
   `hopwise-developer` only after scope review. It permits immutable artifact
   upload and named-stack change-set preparation, **explicitly denies execution,
   direct stack mutation and IAM privilege changes**, and passes only the CFN
   role to CloudFormation.
5. For a **different approved non-root owner/operator identity**, create/attach
   policies from `owner-deployment.json` and `owner-operations.json`. Configure a
   separate temporary-credential CLI profile, referred to as `hopwise-owner` in
   the runbook. It is not assumed to exist now. Adding this policy to the planner
   user will not bypass its explicit denies. Do not change principals silently.
6. Owner-bootstrap the private Sydney artifact bucket named in `setup.json`:
   Block Public Access all four true; BucketOwnerEnforced; versioning Enabled;
   SSE-S3 AES256; no lifecycle expiry; attach `artifact-bucket-policy.json`.
   Use the console or separately reviewed commands; the application CFN role
   cannot create this extra bucket. It is outside the 23-resource stack.
7. Configure Standard SecureString through the protected SSM console field later;
   upload the five reviewed static objects and invoke only the synthetic function
   after their respective approvals. Do **not** attach `live-smoke-addon.json`
   (worker InvokeFunction) until a live two-request trial is separately approved.

Runtime roles are exact named resources under their matching approved boundaries.
CFN can create/set their inline policies only with the required boundary and pass
them only to Lambda/Scheduler. It cannot edit its own role, managed boundaries,
users, arbitrary roles or trust policies. Those roles are retained at stack
cleanup so CFN need not receive boundary-removal permission. Later manual cleanup
uses `owner-role-cleanup.json` from a separately authorised maintenance identity
after functions are stopped/removed; it must not delete research data.

CloudFormation service-role access is powerful: stack operators can cause it to
act even without their own later PassRole permission. Hence the planner denies
execution/direct updates and the owner reviews template, code digest, S3 version,
permissions and changes before execution. Boundaries do not make malicious code
safe; approved worker code can read the one GTFS key and write its logs. Keep
bootstrap/admin access out of the routine planner session. Role trust changes or
new deployment operations fail closed pending a fresh owner permission review.

### Wildcards and limits of enforcement

- Account-concurrency and DescribeLogGroups/DescribeParameters APIs require
  `Resource: "*"`; constrain RequestedRegion. SSM metadata listing reveals names,
  not values. No operator GetParameter/decrypted read is granted.
- CreateEventSourceMapping has no resource ARN scope: `*` is constrained by
  `lambda:FunctionArn` to this worker. Existing mapping management uses an
  account/region UUID wildcard plus the same function condition.
- Mapping ListTags/Tag/Untag do not support FunctionArn conditions. Their UUID
  wildcard permits metadata operations on other account/region mappings; this
  narrow residual permission is explicit, not a runtime invoke grant. Replacing
  it with an unsupported condition would break deployment.
- Log-stream, content-addressed artifact/static/capture keys and the named stack's
  generated ID need suffix wildcards. Runtime KMS uses key ARN wildcard constrained
  to `alias/aws/ssm`, SSM ViaService and the exact parameter encryption context.
- Explicit-deny `Resource: "*"` statements grant nothing. No unrestricted
  `iam:PassRole`, IAM write wildcard or AdministratorAccess is proposed.
- IAM cannot enforce `enabled=false` as the only allowed control-item value, or
  SSM Standard/SecureString selection with these supported condition keys. The
  trusted owner workflow enforces those choices. Operations permissions can also
  enable controls: they are not an irreversible stop-only security boundary.
- The public-reference audit does not evaluate resource policies, SCPs, account
  restrictions, permissions boundaries or live CloudFormation handler behaviour.
  No IAM simulation/Access Analyzer API calls were made.

## Safety, cost and release gates

Unchanged: all three gates false; missing control is stopped; Standard SQS batch 1,
120-second visibility, maxReceiveCount 2, concurrency 2; worker hard timeout 20s
versus 40s lease; atomic persistent claims, stale-slot/min-spacing guards and
stop check before each feed; no application HTTP/SDK retries; 401/403/429 latch stop,
repeated failures stop. Scheduler/function-error retries are zero, maximum event
age 60s; asynchronous service redelivery remains possible as explained above. Private encrypted
S3/table/queues and retained historical data have no automatic deletion. No
provisioned pollers/concurrency, NAT, VPC endpoints, EC2, CMK or running container.

IAM boundaries/roles incur no new ongoing infrastructure charge. This increment
does not change the prior **USD 5.30–5.40 gross/month**, approximately **USD 3.29
with eligible ongoing allowances** model. Credits are not subtracted. The $5
target/$10 planning limit remain goals, not spending caps. A disabled stack may
still cost about $0.20/month gross for two alarms plus retained storage. Artifact
versions, future smoke invocations and usage above model assumptions cost extra.
The existing [cost assumptions](data_collection_aws.md#sydney-cost-model--usd-checked-1-december-2026)
must be rechecked before enabling unattended collection.

Before controlled creation: sufficient rechecked shared-concurrency headroom;
remaining owner feature/name checks; review/bootstrap of the exact boundaries,
CFN role, planner/operator permissions and private artifact bucket; concrete
change-set/code-version review and separate creation approval. Linux deferral to
the isolated synthetic cloud test is **accepted**, not yet passed. Before feeds:
disabled-stack verification, complete synthetic import smoke, secure key/static
checksum checks and new two-request approval. Before a timed
trial: prepare missing benchmark counters, approve exact finite window/cap and
verify stop/recovery procedures. No indefinite collection or deployment approval
is implied by this document.

## Offline regression results

21B.3B.2: **2,519 passed** in 117.59s, including **29 new tests**. The three focused
cloud/deployment/preflight modules contain 173 passing tests within that full run.
New cases cover absent versus zero/inherited reservations, quota10 compatibility,
invalid/insufficient account snapshots, shutdown permissions, ten concurrent worker
instances, duplicate dispatchers, distinct-slot rate protection, throttled backlog,
in-flight stop and interrupted claims. Existing crash/partial-write/recovery,
authentication, deadline, retention and inert-default tests continue to pass.
Source, transformed and built templates lint with zero findings; transformed
functions all omit the reservation property. No old reports or artifacts were
overwritten. Runtime sources/package hash are unchanged; native Linux execution
remains unverified. The older results below remain historical.


21B.3B.1 changed only these preflight/runbook documents and ignored local evidence;
no template, IAM proposal, runtime, dependency or test changes were made. Rechecking
the unchanged template passed **75 safety checks**; focused preflight/deployment
tests passed **79 tests** in 2.08s. The full suite below is the preserved 21B.3B
baseline, not a new full run for this documentation-only follow-up.

`uv run --offline --frozen pytest -q` completed: **2,490 passed** in 204.93s.
There are 31 then-new preflight tests covering bounded role/policy scopes, separate
planner/owner authority, exact PassRole, no historical deletes, initially absent
live-worker invoke permission, action-reference checks, policy-size limits,
paired dates, immutable artifact checksums/version pinning and overwrite refusal.
The focused preflight/deployment/cloud group passed **144 tests**. No existing
test was removed or weakened. Formal source, transformed and built-template lint
all exited 0 with empty findings. No passenger/runtime source was changed.

Additional shared-concurrency references:
[CloudFormation optional reservation property](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-lambda-function.html),
[SQS scaling](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html),
[asynchronous redelivery](https://docs.aws.amazon.com/lambda/latest/dg/invocation-async-error-handling.html).

Authoritative references:
[SQS scaling API](https://docs.aws.amazon.com/lambda/latest/api/API_ScalingConfig.html),
[reserved concurrency](https://docs.aws.amazon.com/lambda/latest/dg/configuration-concurrency.html),
[permissions boundaries](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html),
[CloudFormation service roles](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html),
[public service-authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/service-reference.html).
