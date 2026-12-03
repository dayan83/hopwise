# AWS Bronze collector — Increment 21B.2

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


Status: **implemented and tested offline; not deployed**. Prepared 1 December
2026 for Sydney (`ap-southeast-2`). Approximately 30-second, 24/7 collection remains
the approved design target. No schedule or unattended collection is enabled.
Deployment and live benchmarking require separate approval.

## 21B.3B.2 low-quota compatibility

The recorded Sydney account has Lambda quota10, unreserved10 and no functions.
The template now omits ReservedConcurrentExecutions for all three functions,
including transformed resources. **No quota increase or account upgrade is needed
for this configuration.** This supersedes the previous reserved design's 104-slot
requirement. SQS source maximum concurrency remains two; persistent slot claims,
global 40s lease, 25s rate gate, stale checks, <=20s hard timeout and stop-before-
feed controls are unchanged. All collection triggers remain disabled initially.

The distinction matters: shared quota10 limits simultaneous Lambda executions,
and the mapping cap limits that one source. Neither limits all worker invoke
paths to two. DynamoDB protects provider collection even when direct/duplicate
invokes contend. Normal planned overlap is at most two mapping workers plus one
dispatcher and one sequential synthetic test; duplicates can consume the entire
shared pool and add cost or cause missing captures. No exact cadence/capacity or
global spending guarantee is introduced.

Shutdown now uses persistent stop + Scheduler disable + mapping disable, followed
by a reviewed update of all enable gates to false. It never sets/restores function
reservations. Already authorised HTTP may finish; the next feed rechecks stop.
Claims/receipts survive, stale work cannot catch up and history is not deleted.
Proposed owner/CFN permissions remove PutFunctionConcurrency; runtime permissions
and boundaries are unchanged. No AWS IAM changes were made.

The 23-resource plan, raw-first persistence and illustrative USD5.30–5.40 gross /
USD3.29 eligible-allowance model remain. Reservations were free; their removal is
not a new cost saving. Extra invocations/contended DDB requests/polling/logs are
unmeasured overhead to validate in the future trial. USD5 preferred/USD10 ceiling
remain planning objectives. No provisioned pollers, warm capacity or new resource
was added. The owner-accepted isolated cloud-synthetic Linux gate is still pending.

The [current preflight](data_collection_preflight.md) and
[runbook](data_collection_deployment.md) record remaining name/feature/IAM setup
and explicit creation approval gates. Quota compatibility is GO; actual creation
remains NO-GO until those owner prerequisites are complete. No account call,
deployment, upload, invocation or live-feed request was made in this increment.

Validation: **2,519 offline tests passed**, including 29 new safety regressions;
80 targeted template checks, **81 with the saved account snapshot**; cfn-lint
1.61.0 source/transformed/built templates have zero findings. Official SAM
translator 1.118.0 expanded 23 resources with network blocked, and all three
transformed functions omit reservations. A fresh x86 build retains the previous
ZIP hash; use its updated adjacent template and IAM proposals under ignored
`build/bronze/preflight21b3b2/`. Linux package execution is still pending.

[SQS maximum concurrency is independent of reservations](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html);
[asynchronous throttling can still cause redelivery](https://docs.aws.amazon.com/lambda/latest/dg/invocation-async-error-handling.html).

## 21B.3B preflight and permission review (historical evidence)

The [preflight report](data_collection_preflight.md) records verified identity
`hopwise-developer` (not root), account `<owner-account>`, profile `hopwise`, Sydney.
Only authorised read-only AWS checks ran. Quota, stack, function, table and
schedule reads were denied; bucket/queue absence responses are inconclusive.
There were no IAM changes, uploads, resource creation, invocations or feed calls.

Formal validation is now complete: **cfn-lint 1.61.0 reports zero findings for
both source and locally SAM-transformed templates**. aws-sam-translator 1.118.0
expanded 23 resources with network connections blocked. The safety validator
checks 75 invariants. Four optional-date/dependency warnings were corrected;
runtime roles now have exact names, owner-managed boundaries and retention.
These deployment-only changes do not alter runtime collection or its budgets.

The [proposed IAM JSON](../infra/bronze/iam/) and
[runbook](data_collection_deployment.md) separate a planner from a different
owner executor, narrow CFN execution permissions and runtime permissions. IAM
bootstrap and a private versioned artifact bucket are owner prerequisites, outside
the 23-resource stack. Uploads use conditional, checksum-verified creation and an
explicit object-version-pinned template, not implicit SAM packaging resources.
Named roles require CAPABILITY_NAMED_IAM. None of these permissions is attached.

**Creation remains NO-GO** pending owner quota/feature/conflict review, IAM/code
approval and Linux execution or an explicitly approved disabled-stack synthetic
fallback. Docker/usable WSL are unavailable; native package execution is unproven.
The fresh x86 ZIP checksum matches 21B.3A, but its adjacent template is updated.
No extra ongoing paid infrastructure is added: prior USD 5.30-5.40 gross / USD 3.29
with applicable allowances remains an assumption, not measured AWS cost or a cap.

## 21B.3A deployment preparation (historical evidence)

The disabled-by-default [SAM template](../infra/bronze/template.json), separate
hash-locked dependency build, reviewed-static upload planner and targeted offline
template/IAM checks are now implemented. The [deployment runbook](data_collection_deployment.md)
contains future commands, approval boundaries, account/quota prerequisites,
synthetic/one-cycle/30-minute stages, emergency stop and recovery/retention steps.
No authenticated AWS command, deployment or collection was executed.

The template defines 23 resources: private versioned S3/bucket policy, retained
on-demand coordination table, encrypted Standard queue/DLQ and transport policies,
three small functions/log groups, separate runtime roles, bounded async dispatch,
disabled mapping/Scheduler/group/role, and two native alarms. A missing persistent
control item is stopped; explicit disabled initialization is a later owner action,
not a deployment-time custom resource. All three activation gates default false.
Only Sydney resources are created. Retain/UpdateReplacePolicy protects historical
S3/table data; there is no raw-data lifecycle or table TTL.

Both Linux Python 3.11 architectures built from the same 20-package hash lock,
including vendored boto3/botocore 1.44.16. Source allowlisting and trimming unused
botocore service models keep the package small. A repeat offline x86 build matched
the first checksum exactly:

| Artifact | Compressed bytes | Uncompressed bytes | SHA-256 |
| --- | ---: | ---: | --- |
| x86_64 | 5,255,766 | 16,159,966 | `e5bb5d56b933075ac607489b35e00e13a615b2b0d2c7244e324961f9a9ed9b9d` |
| arm64 | 5,111,031 | 15,716,625 | `afeb97e655c8fc9af65c7b5e84596c39200c644a10c10bc98df49e561c42ab04` |

Current artifacts and per-member build manifests are ignored under
`build/bronze/release-x86_64/` and `release-arm64/`. Native wheel tags/ELF CPU
headers and required SDK service-model fields were verified locally. This does
**not** establish Linux execution, actual IAM permissions or AWS performance.
At that increment Docker, SAM CLI, AWS CLI and cfn-lint were unavailable locally;
the formal validation gate has since been completed in 21B.3B. Linux execution
remains unverified.
The new local checker passes 61 safety checks; focused deployment/cloud tests pass
113 cases. The full suite passed **2,459** tests, including 48 new deployment cases.

Reviewed static preparation verified both archives against original provenance
and emitted five checksum-addressed upload entries plus a reviewed registry under
ignored `data_collection/local_data/gtfs/deployment_21b3a/`. Nothing was uploaded,
and no mapping was newly approved. Source/version/calendar/download uncertainty
is retained. Full static data is excluded from both Lambda ZIPs.

Cost refinements: the template selects DynamoDB's default AWS-owned encryption
(no extra KMS charge), native JSON/INFO logging for existing telemetry, and a
logs-only synthetic smoke function with no ongoing invocations. The two alarms
are already modeled. Reserved concurrency has no extra reservation fee;
new-account quota eligibility must still be checked by the owner. Artifact/static
uploads and stored code versions add small costs. With an illustrative 4,000 log
bytes/cycle instead of the original 2,500 allowance, gross grows by about $0.08/month:
initial planning is roughly **$5.30–5.40 gross**, with about **$3.29** under the same
available ongoing allowances. Log volume and cold-start billing are unmeasured.
The original arithmetic below remains the 21B.2 baseline; no price/performance
guarantee or credit-dependent sustainability claim is introduced.

The finite benchmark planner caps the prepared schedule at 30 minute slots,
60 unique collection slots and 120 scheduled provider requests. Native EndDate,
stable slot deduplication and freshness checks stop new work without relying on
the laptop staying on. It is not a global cap against manual invocations or an
owner extending the window. The local validator enforces the <=30-minute window;
CloudFormation only requires explicit dates. Detailed SQS-delay/per-operation
counter instrumentation is a documented next-increment prerequisite for stage 3,
not a capability claimed from current aggregate telemetry.

The collector's retrieval, coordination, normalization and passenger application
logic are unchanged in 21B.3A. The old minimal requirements file below is now only
a historical reference; deployment uses `infra/bronze/requirements.lock` and the
new build command rather than relying on Lambda's mutable bundled SDK version.

This supersedes the 21A.4 paid-waiting Lambda / Secrets Manager / S3-coordination
proposal and its $20.06–22.94 gross estimate. Original captures, reviewed mapping,
pricing evidence and historical results remain unchanged.

## Selected architecture

**Scheduler → minute dispatcher Lambda → Standard SQS → short collector Lambda**.
Use DynamoDB coordination, Standard SSM SecureString and private S3 Standard.
Start cloud benchmarking at **256 MiB**, comparing 128 and 512 MiB. No paid sleep.
SQLite stays local. Silver Parquet and Gold datasets are future work.

```mermaid
flowchart LR
    E[Scheduler: every minute] --> D[Short dispatcher]
    D --> Q[Standard SQS: delay 0 / 30 seconds]
    Q --> W[Short Bronze worker]
    C[DynamoDB: stop, lease, slots, receipts] <--> W
    K[SSM SecureString] --> W
    W --> S[S3: gzip source + capture manifests]
    W --> L[Sanitized JSON logs]
    S -. future .-> V[Silver Parquet]
    V -. future .-> G[Gold research data]
```

| Approach | Benefit | Trade-off | Gross month 1 at 128 / 256 / 512 MiB |
| --- | --- | --- | ---: |
| Minute Lambda with two cycles and 30s billed wait | Fewest scheduling components | Idle billing; persistent coordination still needed | $7.06 / $10.30 / $16.78 |
| **Delayed SQS + short worker** | No billed wait; independent capture recovery | Queue jitter, duplicates, extra IAM/coordination | **$4.76 / $5.30 / $6.38** |
| Always-running VM/container | More direct cadence control | Patching, restarts, fixed capacity; unnecessary here | No unverified price claim or alternative implementation |

These modeled comparisons use three active seconds/cycle, the same storage and
coordination assumptions and 30-day months. Waiting is conservatively modeled as
`30 + 2 × active_seconds` per minute. No other production approach is implemented.
The preferred $5 gross target is close, not assured: 256 MiB at 2s models $4.94;
at 3s $5.30. The $10 ceiling appears feasible, subject to cloud measurements.

## Files and dependencies

| Module | Responsibility |
| --- | --- |
| `data_collection/cloud/runtime.py` | Inert-by-default handlers, dispatch, validated scheduling and bounded worker |
| `data_collection/cloud/coordination.py` | Injected DynamoDB transactional claims/global gate and receipts; SSM secret reader |
| `data_collection/cloud/bronze.py` | Lightweight full-network envelope profile, gzip/checksums, immutable S3 writes/reconciliation |
| `data_collection/cloud/costs.py` | Fully offline itemized cost arithmetic |
| `data_collection/cloud/requirements.txt` | Collector-only tested top-level versions; packaging prerequisites below |
| `data_collection/http_capture.py` | Shared bounded HTTP fetch with optional caller deadline |
| `data_collection/collector.py` | Existing local SQLite/normalized workflow; still exports `fetch_feed` |

Cloud imports exclude OpenAI, Streamlit, SQLite, observation models and the full
normalizer. Existing safe HTTP logging, fixed errors and KeyID authentication
are reused. Cloud code does not load `.env` or construct AWS clients at import.

Package only `data_collection/__init__.py`, `config.py`, `http_capture.py`, `cloud/`
and root `safe_logging.py`, plus dependencies. Do not copy the whole repository,
Windows venv, `.env`, local data, tests, UI or analytical libraries into Lambda.
Top-level versions match `uv.lock`; the requirements file is **not a complete
Lambda deployment lock**. Freeze all transitive dependencies and a compatible
boto3/botocore/s3transfer bundle for Linux Python 3.11 before deployment. Lambda
provides boto3, but relying on its unpinned future version is not the release plan.
No SDK installation or AWS credential-chain access occurred in this increment.

ARM64 is plausible for Python/httpx. Pydantic-core/protobuf may use native wheels:
verify Linux CPython 3.11 ARM64 wheels in an appropriate build environment first.
No ARM emulation or AWS performance measurement was performed. 128 MiB may fit
observed feeds but not the largest accepted 8 MiB protobuf after decoding. Compare
peak memory, cold starts and billed duration at 128/256/512 MiB with identical data.

## Scheduling and coordination

Scheduler target input: `{"scheduled_time":"<aws.scheduler.scheduled-time>"}`.
The dispatcher accepts an aware minute-aligned timestamp from the current minute.
It sends one batch containing logical `:00`/`:30` slots with delays 0/30s and actual
readiness (`due_utc`). In 60s mode it sends one message. No sleeps or send retries.
Partial batch sends are reported; missed work is not caught up.

Scheduler offers **60-second precision**, even with its flexible window disabled.
Within a pair readiness is about 30s apart; across minutes, delivery/queue jitter
can create shorter/longer gaps. SQS timers are minimum delays, not exact timing.
[Scheduler precision](https://docs.aws.amazon.com/scheduler/latest/UserGuide/schedule-types.html),
[Standard SQS timers](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-message-timers.html).

The worker accepts delivery only 0–20s after due time; the logical slot and due
must correspond to the same dispatcher phase. No stale, future or out-of-order
catch-up collection. Actual capture timestamps are stored separately.

One DynamoDB table with string partition key `pk` stores:

- `control`: Boolean `enabled`, owner, lease expiry, next permitted start, last
  logical slot, failed-cycle count. Missing control or non-true enabled is stopped.
  Provision this item **disabled** initially.
- `slot#<epoch>`: durable owner, actual start, attempt state and fixed final outcome.
  `finished` means execution ended, not that both feeds succeeded.
- `slot#<epoch>#<feed>`: attempting receipt, then prepared manifest metadata before
  S3 writes. Small separate items avoid repeatedly rewriting combined metadata.

One transaction requires: enabled control; no live lease; 25s minimum between
cycle starts; later logical slot; fewer than three fully failed cycles; no prior
claim. Reads are strongly consistent. Reserved expression words use aliases.
A **40s lease** exceeds the required **20s hard Lambda timeout**. Soft work budget
is at most 18s and shrinks with remaining time. SQS handling rejects remaining
time above 20s. Do not call the worker from an unbounded host and assume that
lease safety. Lambda hard termination is part of overlap prevention; HTTP/SDK
phase timeouts alone are not hard preemption.

AWS calls: 2s connect / 3s read, one total attempt. Provider HTTP: 4s phase timeout,
caller deadline, 8 MiB body cap, zero retries, no redirects/environment proxies.
The global gate allows at most three cycle starts/minute and two requests/cycle:
at most six requests/rolling minute. This is below the documented Metro quota,
24 calls/60s, provided all collectors using this key share the gate and normal
AWS clock synchronization. Unrelated programs using that key are outside it.
[Provider quota/authentication](https://opendata.transport.vic.gov.au/dataset/gtfs-realtime).

Stop/lease is checked before each feed. HTTP 401/403/429 persists emergency stop
immediately and skips the other feed. Three cycles with zero successful HTTP
fetches close the failure gate until owner review. Single-feed provider failures
preserve the other feed; configuration/storage failures stop further cycles where
coordination remains available. An in-flight request cannot be recalled.

Claimed slots never fetch again, including after crashes. Queue redelivery is
possible; duplicate/stale work is acknowledged without refetch. Uncertain outcomes
remain uncertain: **no exactly-once claim**. There is no automatic TTL/history
deletion; incomplete receipts may be the only surviving provenance.

## S3 layout, commits and recovery

```text
bronze/raw/<feed>/sha256=<prefix>/<original-sha256>.pb.gz
bronze/captures/year=YYYY/month=MM/day=DD/hour=HH/<capture-id>.json
bronze/static/sha256=<content-sha256>/schedule
bronze/static/sha256=<content-sha256>/mapping
bronze/static/sha256=<content-sha256>/provenance
```

UTC capture partitions use logical slot time; actual start/capture times are in
each manifest. Raw keys deduplicate across dates. Discover captures via manifests,
not raw-object creation times. Capture ID is SHA-256 of slot + feed. Use a dedicated
bucket namespace/table for this source, not unrelated parallel experiments.

Each feed independently: persist attempting receipt → fetch once → prepare gzip
(`mtime=0`), original SHA-256 and quality → persist prepared receipt → conditional
raw PUT → conditional terminal-manifest PUT. Then continue only if time/stop allows.
Success uses **four S3 PUTs/cycle plus one static-reference GET**, no preliminary
HEAD/LIST or per-capture S3 claim. Failed HTTP gets a metadata-only manifest.

Manifests retain version, identity, slot/actual/source timestamps, attempts/status,
hashes/bytes, static reference, source attribution, freshness/quality and fixed
errors. A bounded malformed/unsupported protobuf response remains raw evidence
with partial/decode flags; it is not approved analytical output. Credential echoes,
oversized or inappropriate HTTP bodies are excluded. Presence counts distinguish
absent fields from explicit zero. Predictions are not observed outcomes.

S3 writes use `If-None-Match: *`, transmitted-body checksum and SSE-S3. Identical
existing objects are byte-compared; conflicts never overwrite history. A 409 or
unknown write outcome is left for reconciliation, not automatic SDK retry.
Compression versions should remain pinned: alternate gzip encoding is conservatively
a conflict even when decompressed content might match.
[S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html).

With collection stopped, `store.reconcile(coordinator.receipts(slot))` validates
stored gzip length, bounded decompression and original checksum, then commits
exact prepared manifests. Attempt-only state reports `response_not_durable`.
Missing raw data or unavailable storage reports an unrecoverable/unavailable outcome;
it never substitutes a new feed response. Already committed independent feeds survive.
No mutable daily index or merged hourly protobuf is required.

## Static timetable reference

`archive_static()` is an explicit owner operation, never scheduled. Archive original
national/Metro ZIPs, reviewed mapping and provenance as checksum-addressed bytes.
Keep unknown publisher version/download dates null; do not reinterpret filesystem
times. Preserve the approved Belgrave/Lilydale train-only selections.

Prepare a small registry JSON using **actual reviewed values**: `review_status`
=`reviewed`, `static_feed_id`, canonical `mapping_sha256`, national/Metro checksums,
reviewed mapping-file checksum, real validity dates, download date and feed version.
Archive its exact bytes as `kind="provenance"` and configure its returned hash.
The worker verifies hash, review status, static ID and mapping fingerprint before
provider HTTP. It does not load all static trips or perform pilot matching.

Owner acceptance must also verify referenced ZIP/mapping objects exist and that
calendar validity remains appropriate. Registry reading does not itself prove that
all archives were uploaded, automatically enforce calendar expiry, refresh static
schedules or reapprove route selections. New static versions apply to future
captures without rewriting old references.

## Secure configuration and resource settings

Use **Standard SSM SecureString**, standard throughput, with AWS-managed `aws/ssm`.
One retrieval/decrypt per cycle; no warm-cache savings assumed. Standard SSM
storage/interactions have no additional SSM charge; KMS operations can be billed.
Secrets Manager adds secret/retrieval charges unnecessary for this owner-managed
key. Restrict access to one parameter ARN. A customer CMK gives finer key-policy
control but adds key costs. Do not enable advanced tier/higher throughput by accident.
[SSM pricing](https://aws.amazon.com/systems-manager/pricing/),
[SecureString](https://docs.aws.amazon.com/systems-manager/latest/userguide/secure-string-parameter-kms-encryption.html),
[KMS pricing](https://aws.amazon.com/kms/pricing/).

| Setting | Required policy/value after future approval |
| --- | --- |
| Region | `ap-southeast-2`; other regions rejected |
| Handlers | `data_collection.cloud.runtime.dispatcher_handler` / `worker_handler` |
| Runtime/memory | Python 3.11 compatible; worker initially 256 MiB; compare 128/512; dispatcher 128 MiB |
| Enablement | Exact `BRONZE_ENABLED=true` only after approval; missing/invalid means disabled; persistent control must also be true |
| Resource references | `BRONZE_BUCKET`, `BRONZE_TABLE`, `BRONZE_QUEUE_URL` (Sydney Standard queue) |
| Secret path, not value | `BRONZE_PARAMETER` |
| Static reference | `BRONZE_STATIC_FEED_ID`, `BRONZE_MAPPING_SHA256`, `BRONZE_STATIC_MANIFEST_SHA256` |
| Sampling | `BRONZE_INTERVAL_SECONDS=30`; optional explicit 60s experiment |
| Optional operating hours | Both `BRONZE_START_HOUR_UTC` / `BRONZE_END_HOUR_UTC`, 0–23; absent means 24/7. UTC hours do not follow Melbourne DST |
| Worker timeout/lease | Hard timeout **20s**, soft budget <=18s, global lease 40s |
| Concurrency | No function reservations; SQS mapping maximum 2; persistent gate permits one actual cycle |
| Queue | Standard, SSE-SQS, batch 1, batching window 0, visibility >=120s, bounded redrive/DLQ; no provisioned polling |
| Scheduler | One minute, UTC, flexible window OFF, retries 0, max event age 60s, initially disabled |
| Async dispatch | Function-error retries 0, max age 60s where applicable; worker still handles duplicates |
| Logs | INFO JSON, log-group retention **7 days initially**, configurable during provisioning; native Lambda REPORT for memory |
| S3 | Private/block-public-access, bucket-owner-enforced, HTTPS, SSE-S3, versioning, conditional creates |
| History | No expiry/lifecycle deletion or DynamoDB TTL by default |
| Network | Managed Lambda egress, no customer VPC/NAT, no public function URL |

SQS maximum concurrency has minimum two and is independent of function
reservations. The current low-quota design uses no reservations. Maximum concurrency disables the usual low-traffic two-poller optimization;
the cost estimate includes empty polling.
[SQS scaling](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-scaling.html),
[visibility configuration](https://docs.aws.amazon.com/lambda/latest/dg/services-sqs-configure.html).

Least privilege, to be reviewed/tested before resource creation:

- Scheduler role: invoke only dispatcher. Dispatcher: send to its named queue and
  write its named log group. No feed key or S3 access is needed for dispatch.
- Worker: consume named queue; get one SSM parameter/decrypt as required; Get/Put/
  Update and transactional writes on the named DynamoDB table; read static and
  Get/Put Bronze prefixes; write its log group. No delete, public ACL, broad secret
  enumeration, IAM administration or Silver/Gold access.
- Separate owner role: upload static artifacts, update stop control, manage the
  approved resources. Bucket policies enforce HTTPS/conditional writes.

No IAM/queue/bucket policy was deployed here. Injected fakes do not prove real
service contracts, access permissions or account eligibility.

## Monitoring and emergency stop

Worker events include random run ID, slot, actual start/interval, inferred missing
logical slots, attempted feeds, successful HTTP fetches, committed capture count,
bytes, duration and fixed per-feed status/freshness/quality. Full-network summaries
include vehicle timestamp presence/invalid/stale/future counts and age min/max,
occupancy field presence, prediction/delay presence, explicit cancellations and
skipped-stop timing contradictions. Pilot matching/full normalized analytics are
deferred. Fresh headers do not prove fresh measurements; missing delay is not zero.

HTTP/AWS transport debug text is redacted. Logs exclude credentials, signed URLs,
raw exceptions/bodies, passenger questions and personal data. Logging is best effort;
durable receipts/manifests establish capture state. Lambda's native REPORT records
billed duration, allocated memory and Max Memory Used; the worker does not pretend
to measure its peak memory.

Use native metrics plus two standard alarms initially, for example missing worker
invocations and errors/backlog age. Rejected invocations are not successful captures.
Later successful slots record intervening gaps; total outages need the native
missing-activity alarm. Review detailed capture failures/freshness using logs and
reconciliation. No custom per-capture metrics or automatic fine-grained capture-
success/freshness alarm pipeline is deployed. On-demand log scans and extra alarms
add cost; avoid an always-running monitoring process.

Emergency procedure after an approved deployment:

1. Set `control.enabled=false`, preserving lease/rate history. Each next feed
   checks it, but an in-flight HTTP call cannot be recalled.
2. Disable Scheduler and the SQS event-source mapping. Verify both disabled
   states; do not set a function reservation to zero. Stop dispatch to avoid queue
   growth, and allow already-running work to drain safely.
3. Preserve all history. Inspect fixed categories, incomplete receipts, DLQ,
   recent headers/measurement ages and actual intervals.
4. Reconcile prepared receipts with collection stopped. Never refetch old slots;
   retain explicit response-loss gaps. Do not bulk-redrive stale queued work.
5. Fix the cause; review static validity/quota/configuration. Reset the failed-cycle
   counter only after review, wait out the lease, then explicitly re-enable.

Lifecycle/retention remains owner-configurable in future resource provisioning,
with **no historical expiry by default**. Small objects rarely justify immediate
IA/Glacier transitions and transition fees. Archive each new static version before
switching future references; preserve versions referenced by older captures.

## Sydney cost model — USD, checked 1 December 2026

Anonymous public pricing documents were read; no AWS account APIs were called.
Catalogue publication dates were 25–29 November. Ignored local evidence:
`aws_pricing_21a4.json`, `aws_pricing_21b2_dynamodb.json`. Recheck before deployment.

| Rate | USD |
| --- | ---: |
| Lambda x86 / ARM | 0.0000166667 / 0.0000133334 per GB-second |
| Lambda requests | 0.20 per million |
| Scheduler Sydney paid tier | 1.20 per million |
| SQS Standard | 0.40 per million requests |
| S3 Standard | 0.025 per GB-month |
| S3 PUT / GET | 0.0055 / 0.00044 per 1,000 |
| DynamoDB on-demand writes / strong reads | 0.71 / 0.1425 per million units |
| DynamoDB storage, gross | 0.285 per GB-month |
| Standard SSM / standard-throughput API | No additional SSM charge |
| KMS symmetric decrypt | 0.03 per 10,000; AWS-managed key storage has no monthly fee |
| CloudWatch log ingest / storage | 0.67 per GB / 0.033 per GB-month |
| Standard alarm | 0.10 per metric-month |

Regional catalogue sources:
[Lambda](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSLambda/current/ap-southeast-2/index.json),
[S3](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonS3/current/ap-southeast-2/index.json),
[Scheduler](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSEvents/current/ap-southeast-2/index.json),
[SQS](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSQueueService/current/ap-southeast-2/index.json),
[DynamoDB](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonDynamoDB/current/ap-southeast-2/index.json),
[CloudWatch](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonCloudWatch/current/ap-southeast-2/index.json).

Assumptions: 30 days, 24h/day, 86,400 cycles and 172,800 captures; 43,200 dispatches
at 128 MiB × 0.3s; worker 256 MiB × **3s**. Runtime assumptions are not AWS
measurements. Estimate 864,000 SQS operations including five 20s pollers plus
send/receive/delete. Four S3 writes and one static GET/cycle. Allow 16 DynamoDB
write units (transaction doubling and prepared receipts <=3 KiB) and six strong
read units/cycle. One SSM/KMS decrypt/cycle, no warm-cache assumption. Larger
receipts, duplicate writes and recovery add requests.

Raw generation: measured evening projection 2.70 GiB/month; allow 2.5 KiB/capture
manifest and 0.30 GiB static archives. Coordination history allows two 3,000-byte
receipts + a 400-byte slot/cycle. Month-average retention is `(month − 0.5) × new
monthly data`, not a constant first-month footprint. Log allowance 2,500 bytes/cycle
+ 300/dispatch, 7-day retention. Benchmark actual log/receipt sizes.

| Month-1 item | Gross | With ongoing allowances available |
| --- | ---: | ---: |
| Lambda compute | 1.107 | 0 |
| Lambda requests | 0.026 | 0 |
| Scheduler | 0.052 | 0 |
| SQS including polling | 0.346 | 0 |
| S3 PUT / GET | 1.901 / 0.038 | 1.901 / 0.038 |
| S3 storage | 0.046 | 0.046 |
| DynamoDB writes / reads | 0.982 / 0.074 | 0.982 / 0.074 |
| DynamoDB retained records | 0.073 | 0 |
| SSM + AWS-managed key storage | 0 | 0 |
| KMS decrypt | 0.259 | 0.199 |
| Logs ingest/retention | 0.145 | 0 |
| Two standard alarms | 0.200 | 0 |
| Small notification/control/transfer reserve | 0.050 | 0.050 |
| **Total** | **5.298** | **3.290** |

The net column assumes available shared monthly allowances: Lambda 1M requests /
400,000 GB-seconds; Scheduler 14M; SQS 1M; KMS 20,000; DynamoDB 25 GB storage;
applicable CloudWatch logs/standard alarms. On-demand DynamoDB requests are **not**
covered by free provisioned RCU/WCU. No legacy S3 12-month trial allowance is
subtracted for this new account. Other workloads can consume these allowances.
[Lambda](https://aws.amazon.com/lambda/pricing/),
[Scheduler](https://aws.amazon.com/eventbridge/pricing/),
[SQS](https://aws.amazon.com/sqs/pricing/),
[DynamoDB](https://aws.amazon.com/dynamodb/pricing/on-demand/),
[CloudWatch](https://aws.amazon.com/cloudwatch/pricing/).

### Interval, operating hours and retained history

Same 256 MiB/3s assumptions; cells are **gross / allowance-adjusted monthly USD**,
not cumulative costs. Off-hour scenarios assume polling is also disabled then;
leaving the event mapping active adds empty-poll costs. Optional-hour comparisons
are not approval to replace 24/7 research collection.

| Sampling / hours per day | Month 1 | Month 6 | Month 12 |
| --- | ---: | ---: | ---: |
| 30s / 24h | 5.30 / 3.29 | 6.42 / 3.68 | 7.77 / 4.15 |
| 60s / 24h | 2.96 / 1.64 | 3.53 / 1.84 | 4.20 / 2.07 |
| 30s / 18h | 4.04 / 2.47 | 4.88 / 2.76 | 5.89 / 3.11 |
| 60s / 18h | 2.29 / 1.23 | 2.71 / 1.38 | 3.21 / 1.55 |

60s sampling retained 58.3% of pilot vehicle measurements; 300s retained 13.2%
relative to 30s in the single evening experiment. Prefer 30s within the agreed
budget. Do not automatically reduce sampling or delete history to hit a target.
SQLite's 60 GiB/month projection is neither cloud storage nor future Parquet size.

| Worker memory | 2s cycle | 3s cycle | 5s cycle |
| --- | ---: | ---: | ---: |
| 128 MiB x86 | 4.58 | 4.76 | 5.12 |
| **256 MiB x86** | **4.94** | **5.30** | **6.02** |
| 512 MiB x86 | 5.66 | 6.38 | 7.82 |
| 256 MiB ARM, equal duration assumption | 4.79 | 5.08 | 5.65 |

At 256 MiB x86, each extra second/cycle adds about $0.36/month gross; one extra S3
PUT/cycle adds $0.475. Long 18–20s invocations can exceed $10, especially as history
grows. Gate unattended enablement on measured gross projections with headroom.
Memory can affect duration; equal-duration comparisons are sensitivities, not
cloud performance claims. Model 6/12-month retained storage; costs grow beyond
the first year too. No retention deletion is implicit in the estimates.

No NAT, provisioned concurrency/pollers, CMK, RDS, Silver/Gold compute or model
training is required. Same-region service transfer/internet ingress has no planned
per-GB charge; small outbound traffic is reserved above. Tax/FX, support, bulk
exports, backups/PITR, static refreshes, extra versions, queries/log scans and
failed/redelivered requests cost more. Neither budgets nor this model cap bills.

Reproduce without network access:

```powershell
uv run --offline --frozen python -m data_collection.cloud.costs
```

Import `estimate(interval=60, hours=18, month=12, memory=256, seconds=3,
arm=False, allowances=False)` for alternatives.

## Free plan and promotional credits

AWS's billing guide says the **Free plan ends after six months or credit exhaustion,
whichever comes first**. Closure can interrupt access to historical data. Its current
FAQ contains both 6-month credit-expiry wording for the new signup experience and
12-month wording elsewhere. The owner must verify their actual plan/credit expiry
and eligible services in Billing; this increment did not inspect the AWS account.
Do not assume one year of Free-plan operation.
[Billing plan rules](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html),
[Free Tier FAQ](https://aws.amazon.com/free/free-tier-faqs/).

If all usage is eligible and credits remain, the $3.29 net baseline could mean
**$0 out of pocket while those credits and plan access last**. Afterwards, the net
column applies only if ongoing allowances remain available; otherwise use gross.
Credits are temporary. Budgets are alerts, not hard caps. Do not create Organizations
or Control Tower; these can change plan eligibility. Plan archival access before
Free-plan expiry; account closure is not a research retention strategy.

The public [Free Tier catalogue](https://aws.amazon.com/free/) lists S3 and DynamoDB
on both plans. Other selected services publish pricing/free offers, but this does
not prove all requested features are enabled for this specific account. Public
pages did not establish its complete entitlement matrix. **Owner verification of
Sydney Lambda, Scheduler, SQS, SSM/KMS, CloudWatch, S3 and DynamoDB availability is
a deployment prerequisite.** Do not silently upgrade/substitute services. No known
premium-only feature is needed: no provisioned polling/concurrency, advanced SSM,
organization, customer CMK or hardware purchase.

## Offline validation

```powershell
uv run --offline --frozen pytest -q tests/test_data_collection_cloud.py
uv run --offline --frozen pytest -q
uv run --offline --frozen python -m evals.multiturn --suite destination --all
uv run --offline --frozen python -m evals.multiturn --all
uv run --offline --frozen python -m evals.answer_quality
uv run --offline --frozen python -m benchmarks.destination --all
uv run --offline --frozen python -m benchmarks.pattern_budgets
```

Final results (1 December 2026):

| Check | Result |
| --- | --- |
| Full offline pytest | **2,411 passed**, 140.60s; 65 new cloud cases |
| Focused cloud + existing HTTP-log safety tests | **72 passed** |
| Scripted destination | **6/6 scenarios, 11/11 turns**, zero errors/misses |
| Scripted basic multi-turn | **5/5 scenarios**, zero errors/misses |
| Scripted answer quality | **10/10**, zero fixture misses |
| Destination benchmark | **26/26**, previous-selection checks 26/26, zero misses |
| Pattern-budget benchmark | **17/17**, zero fixture misses; fixed10 unchanged |

Cloud tests inject S3, DynamoDB, SSM/SQS and HTTP fakes; network access is forbidden.
They cover lossless raw/checksums/provenance, conditional conflicts, independent
commits, malformed/stale/duplicate events, concurrent lease contention and owner
fencing, stop/rate/failure gates, deadlines, partial HTTP/storage failures,
interruption/reconciliation, missing credentials/static provenance, missing/zero
fields, import isolation, SDK retry/region settings and redaction. A logging-wrapper
idempotence regression was corrected before the final full run. No existing
passenger behavioural test was removed or weakened.

All 120 saved 21A.3 payloads were also replayed into a new local fake-S3 directory:
all round-tripped losslessly and all 120 manifests reconciled without refetch.
The light profile marked 60 Trip Update captures partial for existing skipped-stop
timing contradictions and 60 Vehicle Position captures successful. Its criteria
differ from full normalization; original source bytes were not corrected/rewritten.
All **247 checked source files remained unchanged**. Report:
`data_collection/local_data/gtfs/bronze_21b2_offline_fcebc067bcc6/verification.json`.
Local traced Python peak ~9.6 MB and total replay ~21.2s include tracing/filesystem
emulation; **neither is an AWS latency or memory measurement**. Manifests averaged
1,748 bytes in this replay, under the planning allowance.

No AWS service, live GTFS or OpenAI calls were made. Only anonymous public
pricing/documentation was retrieved. No cloud resources, polling, Silver/Gold
pipeline, model training, Git staging, commit or push was performed.

## Next increment and deployment gates

Prepare a reviewable Linux deployment package and bounded cloud-benchmark plan;
then seek separate approval for resource creation and live requests. Before that:

1. Owner confirms account service entitlement/expiry, provider quota/key, static
   validity and archive completeness. Preserve original/reviewed provenance.
2. Freeze SDK/transitive dependencies and verify Lambda-compatible wheels. Test
   actual SDK contracts, IAM, conditionals and queue settings. Compare 128/256/512
   MiB using the same saved payloads; ARM only after packaging validation.
3. Keep Scheduler/event mapping disabled and both enable gates off initially.
   Review private storage, 7-day logs, alarms, $5/$10 budgets and emergency stop.
4. Propose a strict cycle/request/end-time cap for a future single-coordinator
   trial, with no retries, immediate stop and no historical deletion.
5. Measure billed duration/Max Memory Used, cold/warm starts, intervals/jitter,
   successful/missing/rejected slots, freshness, request units/bytes/log volumes
   and month-12 **gross** projection. Check worst-case payload/memory/deadline risks.
6. Accept only with data-quality and cost headroom. Long runtimes, larger feeds,
   unsupported account features or incomplete static archives remain blockers.
   Obtain separate authorization for unattended enablement.

Actual AWS contracts/IAM, service availability, Linux packaging and cloud timing
are not proven by offline fakes. This increment is a tested collector foundation,
not deployment approval or a claim of guaranteed 30-second or <=$5 operation.
