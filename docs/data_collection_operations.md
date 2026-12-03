# Bronze collector: deployment and operations

This is the current reusable guide. Historical preflight/recovery notes describe
earlier gates and permission findings; they are not current account state or
permission to repeat old AWS writes. Account-bound bundles, captures, ARNs, signed
requests and execution evidence stay under ignored `build/` and local-data paths.

## Verified milestones (3 December 2026)

The Sydney collector passed credential-free Linux Lambda smoke validation and
two bounded live 10-minute tests. Each archived 19 of 20 paired cycles, with all
38 feed attempts returning HTTP 200 and valid protobuf data. The final confirmation
measured an enabled cold dispatcher handler at 10.101 seconds, initialization at
0.592 seconds and billed duration at 10.694 seconds. The dispatcher timeout is
30 seconds at 128 MB; worker remains 20 seconds at 256 MB. One local rate-gated
gap was retained; no protection was weakened to produce 100% completeness.

A separately approved 24-hour horizon was activated and verified on 3 December,
with native scheduling expiry on 4 December at 12:15:59 UTC and bounded grace
through 12:17:19 UTC. This is dated activation evidence, not a promise that a live
collector is still running when this guide is read. Its first verified paired
capture had HTTP 200, valid protobufs, matching receipts/manifests and raw checksums.
No account-specific deployment files or credentials are published with this guide.

## Reproducible source and local preparation

- `infra/bronze/template.json`: disabled-by-default SAM template. Timestamp
  parameters use whole-second `.000Z` values compatible with Scheduler's provider;
  semantically equivalent bare-second UTC dates can be compared as instants.
  Dispatcher defaults to 30 seconds; its 128 MB allocation is unchanged.
- `infra/bronze/iam/`: account-independent policy/trust templates. Render and
  review a private bundle before applying permissions. Boundaries and the
  CloudFormation execution role keep runtime, deployment and operator authority
  separate; the planner cannot execute change sets. Never use blanket admin access
  as a workaround for a provider permission failure.
- `infra/bronze/requirements.lock`: exact, hashed Lambda dependencies. The builder
  packages an explicit source allowlist into an immutable Linux artifact; it does
  not package the application venv, credentials, raw data or operator helpers.
- `data_collection/deployment/`: offline validators, IAM rendering, packaging,
  static provenance, artifact-version binding, reviewed recovery/reconciliation,
  finite plans and opt-in read-only operational checks.

```sh
uv run --offline --frozen python -m data_collection.deployment.validate
uv run --offline --frozen python -m data_collection.deployment.benchmark --start-utc 2030-01-01T00:00:00Z --minutes 10 --output build/bronze/example-benchmark.json
uv run --offline --frozen python -m data_collection.deployment.horizon --start-utc 2030-01-01T00:00:00Z --hours 24 --output build/bronze/example-horizon.json
```

Choose a real future date when using these local examples. All three commands
are offline: no deployment, uploads, feed requests or credentials. The benchmark
planner still rejects durations above 30 minutes. The separate horizon planner
permits an explicit 1–24 hours and computes its ceilings without enabling anything.
The template validator's parameter-window check remains benchmark-specific; a
longer operational horizon needs its own approved parameter request/duration review.

Build with the existing `data_collection.deployment.build` command and inspect
the package/manifest before generating an artifact-bound proposal with
`data_collection.deployment.publish_plan`. See [packaging and deployment details](data_collection_deployment.md)
and the [IAM renderer guide](../infra/bronze/iam/README.md). Source preparation is
not approval to deploy or rerun historical recovery operations.

## Activation procedure

1. Independently verify non-root identity, region, quotas, naming conflicts,
   reviewed boundary/execution policies and private encrypted/versioned storage.
   Keep credentials in owner-managed SSM SecureString; operators inspect metadata
   only. Do not copy credentials into files, command-line arguments or URLs.
2. Review the native template and immutable artifact version. Keep all gates off
   until synthetic runtime and separately approved live validation pass.
3. Bind a finite future whole UTC minute and EndDate using `.000Z`. An initial
   24 hours generates at most 1,440 dispatch minutes, 2,880 unique slots and 5,760
   feed attempts. The only producer must be the reviewed schedule: no manual
   injection, redrive, retry, catch-up, second collector or silent extension.
4. Prepare/review a normal parameter-only UPDATE using the current template and
   service role. Change only dates and the three enable gates. Keep code, IAM,
   artifact version, memory, worker timeout and dispatcher timeout unchanged.
   Stop on additions, deletions, replacements or unrelated property changes.
5. Keep persistent control stopped while applying the reviewed activation and
   preparing/reviewing the corresponding inactive cleanup change set. Verify
   the exact schedule dates/retries, mapping and function flags.
6. Enable the existing control once, without deleting prior claims/receipts,
   and verify a new paired capture. Valid historical `last_slot` is waiting
   context, not a new success or a failure. Keep the first-capture deadline
   active and reject unexpected new/out-of-window slots.
7. After successful handover, close the local observer. AWS runtime roles,
   Scheduler, SQS and DynamoDB operate independently of the owner's computer
   and expiring human CLI authentication.

## Portable, read-only health command

Copy `infra/bronze/events/operator.example.json` into an ignored directory such
as `build/bronze/operator.json`, then replace only its metadata placeholders with
your verified account/profile, bucket, mapping UUID and approved UTC window. Do
not put keys, tokens or secrets in that file. The all-zero example is synthetic
and is refused for real AWS reads.

```sh
# Local metadata validation only; no AWS calls.
uv run --offline --frozen python -m data_collection.deployment.operations --config build/bronze/operator.json
# Explicit existing AWS read permissions required; never calls the feeds.
uv run --offline --frozen python -m data_collection.deployment.operations --config build/bronze/operator.json --read-aws
```

The helper checks control, current-horizon receipts, recent manifests, schedule,
mapping, queues, errors/throttles and duration/headroom. It makes no secret-value
or billing calls, creates no resources, and starts no polling loop. Use the owner
console for CloudWatch REPORT initialization/billing/memory details and AWS
Billing/Cost Explorer/Budgets. Missing datapoints remain unknown. Fresh feed
headers do not prove fresh GPS; check stale-measurement metadata separately.
Controlled application failures can return Lambda success, so zero Lambda Errors
does not replace checking recent captures. Existing alarms without notification
actions do not provide an overnight alert channel.

The lightweight helper deliberately leaves aggregate HTTP count unknown: manifests
alone do not prove the actual attempt count. Final request accounting reconciles
every slot and per-feed receipt, with unresolved attempting receipts kept unknown.
That more expensive owner audit and its account-bound execution outputs remain
local. This is not a secure aggregate billing counter or global spending cap.

## Expiry, emergency stop and extension

Native EndDate stops new scheduled minutes even if the computer is off. Stable
slot IDs, permanent claims and one attempt/feed bound duplicate work. Async/slot
staleness, lease/deadlines and hard timeout bound already dispatched work; allow
the documented 80-second delivery grace rather than promising all HTTP ends at
the exact schedule EndDate.

EndDate does **not** disable the worker mapping, reset control or restore function
flags. Those owner/CLI cleanup actions are required to remove empty-queue polling
costs. Exact names/UUIDs and reviewed requests belong in your private operator
bundle; do not run the original project's account-specific commands.

For an emergency or normal expiry: authenticate as the approved non-root operator,
set only control `enabled=false`, disable the schedule while preserving its other
properties, disable the reviewed worker mapping, and execute the already reviewed
inactive parameter UPDATE. Try independent stop gates even if one fails. Do not
blindly repeat uncertain writes: inspect state and preserved write intents first.
Observe at least 120 seconds, then verify stopped flags/control, disabled
schedule/mapping, stable captures and empty visible/delayed/in-flight queues.
Never purge/redrive queues, delete receipts or expire history as a cleanup shortcut.

A new horizon requires separate approval and fresh state/date/cap/static validity
review. Do not remove EndDate or automatically renew. Keep emergency access during
collection, then detach temporary operator grants after final stopped readback.
Billing alerts are notifications, not hard caps; estimates exclude promotional
credits and grow with retained data. Source quality flags, absent occupancy,
stale GPS and prediction-versus-observed-outcome distinctions remain research
limitations. Silver/Gold processing and model training are not implemented here.
