# Historical train-data collector (through 21B.3B)

> **Historical increment notes.** These sections preserve the design, permission
> findings and approval boundaries at the time they were written. They are not
> current AWS state or authorisation to repeat a previous operation. See the
> [current deployment and operations guide](data_collection_operations.md) for
> the verified 3 December milestones and reusable procedures. Account-specific
> policy bundles, captures and execution evidence remain local and untracked.


This is a standalone, one-shot data-engineering entry point. It imports no agent,
OpenAI, legacy PTV client or Streamlit code. Nothing polls inside the passenger app.
Its default command uses synthetic data; no background process or cloud resource
is created. The approved initial cloud research **design target is 30 seconds**
(21A.4); it does not enable any schedule or authorize deployment. A separate
explicit foreground experiment remains offline by default. The approved 21A.3
execution is recorded below; the earlier five-minute proposal is historical.

## Historical static schedule matching (22B)

The [offline matching workflow](historical_schedule_matching.md) associates the
verified 24-hour decoded Parquet observations with both preserved static timetables.
It retains exact instance/stop candidates, calendar and provenance uncertainty,
independent arrival/departure fact agreement and reported-versus-calculated predicted
delays. Original observations remain one-for-one, including unmatched and special
relationships. No actual station outcome, timetable-in-use proof or ML label is
inferred, and no live collection, passenger application or original data is changed.

## Historical Bronze retrieval and offline decoding (22A)

The [historical Bronze workflow](historical_bronze.md) plans an exact audited daily
window, reuses original local manifests/raw snapshots where complete, and creates
typed full-network SQLite intermediates and Parquet exports offline. It keeps every capture observation
while decoding deduplicated payloads once. Original receipts, failed and partial
captures, field presence and skipped-stop timing remain available for analysis.
This is a local research workflow, separate from the active AWS collector and the
future version-aware Silver schedule join. It makes no live feed or OpenAI calls.

## Versioned static timetable preservation (21B.5)

The standalone [static GTFS archive](static_gtfs_archive.md) now preserves original
ZIP bytes, content-addressed metropolitan members, provenance and append-only
source observations under ignored `data_collection/local_data/static_gtfs/`.
It supports offline import/list/verify and an explicitly enabled, bounded public
static download with conditional retrieval. It does not change the live collector,
its registry, runtime, infrastructure or collection cadence.

The earlier `8c5c477b2046…` archive and current `20471d23f822…` archive are both
preserved. Their service envelopes differ, and exact trip IDs can be shared while
calendar compatibility changes. The bounded offline six-capture comparison found
533 of 548 unique IDs in both versions, but 326 entity-level version matches remain
ambiguous. Calendar coverage is not proof of the version in use; the old registry
reference remains unchanged. See the linked guide for exact hashes, current/old
counts, missing provenance, commands, matching strategy and 79 focused offline checks.

## 21B.3B account preflight and IAM review

Read-only AWS checks verified profile `hopwise`, IAM user `hopwise-developer`
(not root), masked account `<owner-account>` and Sydney region. Quota/resource checks
were denied or inconclusive. Source and SAM-transformed templates passed formal
lint; targeted safety checks pass 75 invariants. No usable local Linux environment
is available, so native execution remains unverified. See the
[preflight findings and proposed permissions](data_collection_preflight.md) and
[updated execution runbook](data_collection_deployment.md). No resource creation,
IAM change, upload, change set, Lambda invocation or live feed call occurred.
Creation remains gated on owner review, quota/feature/conflict verification and
Linux validation or an expressly approved synthetic-cloud fallback.

## 21B.3A deployment packaging and infrastructure (offline preparation)

A disabled-by-default AWS SAM template, pinned/hash-locked Linux builds for x86_64
and ARM64, static-source upload planner and finite benchmark planner are prepared.
The [deployment runbook](data_collection_deployment.md) separates offline steps
from future authenticated commands requiring owner approval. No AWS resources,
uploads, GTFS requests or recurring collection were enabled. Original reviewed
sources and passenger functionality are unchanged. The full offline suite passed
**2,459 tests**; targeted template/IAM safety checks passed. Formal SAM lint was completed in
21B.3B; Linux execution and effective AWS permissions remain prerequisites.

See [AWS architecture](data_collection_aws.md) for package hashes, financial
assumptions, account/feature/quota caveats and remaining benchmark instrumentation.

## 21B.2 cost-optimized Bronze collector (offline implementation)

The new `data_collection/cloud/` package implements a short Lambda worker,
minute dispatcher with delayed Standard SQS messages, DynamoDB slot/lease/stop
coordination, SSM SecureString retrieval and immutable S3 Bronze capture commits.
It is disabled by default and has not been deployed. No live AWS account, GTFS or
OpenAI requests were made; only public pricing/documentation was consulted.

This supersedes the earlier paid-waiting Lambda/Secrets Manager/S3-coordination
proposal below. At 256 MiB and an assumed three seconds/cycle, the new estimate
is **USD 5.30 gross / 3.29 with available ongoing allowances per initial month**.
Retained history grows: month-12 estimates are 7.77 / 4.15. These are planning
assumptions, not measured cloud costs or spending caps. The preferred USD 5 gross
target depends on measured duration; the USD 10 ceiling appears achievable but
must be checked before unattended enablement. The design target remains 30s/24h.

The raw-first path preserves full-network gzip protobufs, original SHA-256,
per-feed UTC manifests, reviewed static references, quality flags and independent
failure recovery. It does not normalize into SQLite on Lambda or claim actual
station outcomes. Local normalization and SQLite continue to work unchanged.
`collector.fetch_feed` remains compatible; HTTP fetching now lives in
`http_capture.py`, with an optional caller deadline for the cloud worker.

Offline validation: **2,411 pytest tests passed** (65 new cloud cases); scripted
destination 6/6 scenarios and 11/11 turns; basic multi-turn 5/5; answer quality
10/10; destination benchmark 26/26; pattern-budget benchmark 17/17. All had zero
fixture misses. Saved-capture replay verified all 120 payloads and storage-only
reconciliation, with 247 source files unchanged. The full cloud design,
itemized cost/retention comparisons, recovery procedure, configuration, account
plan caveats and remaining deployment gates are in
[data_collection_aws.md](data_collection_aws.md).

AWS Free-plan access is not guaranteed for a year: verify actual account and
credit expiry in Billing. No schedule, resource creation, deployment or ongoing
collection has been authorized by this implementation.

## 21A.4 correction and approved cloud design target (historical proposal)

This increment changes standalone normalization and documentation only. It made
no live feed, OpenAI or AWS account API requests, enabled no recurring collection
and created no cloud resources. Public AWS documentation/pricing documents were
read for the design estimate. Passenger functionality is untouched.

### Skipped-stop status is independent of invalid timing

The previous decoder validated arrival/departure messages first. On a skipped
stop, contradictory timings were rejected, but a status row was emitted only
when timing messages were absent. Thus valid explicit `SKIPPED` evidence was lost
from normalized data even though the raw protobuf remained available.

`parse_feed()` now checks an identifiable skipped stop before processing its
timing submessages. It emits **one `stop_status` observation**, preserves stop
ID/sequence and both the original trip and stop relationships, rejects any
arrival/departure submessages separately and leaves event time, scheduled time,
reported stop delay and uncertainty null. It does not invent a prediction or
convert a skipped stop to a cancelled trip. Explicit trip cancellation handling,
valid predictions and `NO_DATA` timing validation remain unchanged.

The existing typed status model and SQLite columns already support this; no
database migration is needed. Two additive JSON quality counters distinguish
`skipped_stop_status_candidates` (full-feed candidates before pilot filtering)
and `rejected_skipped_timing_messages`. Rejected timing still increments
`validation_failures`, preserving partial-quality reporting. Old captures leave
these newly introduced counters null/unmeasured; newly decoded feeds explicitly
measure zero where appropriate. Future captures identify collector version
`21A.4`; historical source-version metadata is not rewritten.

### Saved-capture replay verification

All 120 saved 21A.3 captures were decoded offline into a new ignored directory:
`data_collection/local_data/gtfs/correction_21a4_1d5fc3e0ffd7/`.
The full verification is `verification.json`, with corrected local SQLite and a
separate duplicate-replay verification copy. No live requests were made.

| Check | Result |
| --- | --- |
| Original valid trip/event records | All 46,953 original observation keys preserved |
| Corrected trip/event + status records | 47,370 |
| New pilot skipped-status records | 417 |
| Full-feed skipped-status candidates / rejected timing messages | 443 / 797 |
| Vehicle records | 1,855; all reported fields and measurement keys preserved |
| Fabricated time/delay values on skipped-status records | 0 |
| Replaying the corrected dataset again | 0 inserts, 49,289 duplicate links |
| SQLite integrity | `ok` |
| Original capture/report/database changes | None; 242 source file hashes verified |

One expected interaction is explicit: existing same-cycle matching now sees
`SCHEDULED` Trip Update evidence on skipped-only services. Thirty-one vehicle
observations gain that **derived association**, while their reported fields and
measurement identities stay identical. Since the existing observation key hashes
the association too, those 31 observation keys differ on fresh normalization.
The key algorithms are unchanged; historical databases are not rewritten and
repeated corrected input still deduplicates. The replay report records this
separately instead of claiming every vehicle key stayed identical.

Full offline regression on the final code:
`uv run --offline --frozen pytest -q` — **2,346 passed**. The 35 new skipped-stop
cases cover missing/zero/malformed/empty timing, arrival/departure combinations,
identity validation, unchanged trip cancellation and valid predictions, raw
retention, SQLite links/deduplication, cross-feed association and legacy quality
counter compatibility. No live fixtures or API credentials are needed.

### Initial 21B architecture, superseded by 21B.2 above

The owner approved 30-second sampling as the **design target**. The proposal in
[data_collection_aws.md](data_collection_aws.md) uses private encrypted Sydney S3
Bronze storage, minute-triggered Lambda with two bounded cycles, persistent slot
claims and rate/stop controls. It compares delayed-SQS workers and alternatives,
including scheduler jitter and duplicate/stale delivery. Exact 30s scheduling
is not promised. SQLite stays local; Silver Parquet and Gold/ML pipelines are
future work and are not implemented.

Verified Sydney pricing and measured-volume assumptions give an initial gross
estimate of **USD 20.06-22.94/month** at 512 MiB x86 and 32-40 billed seconds per
minute, with no credits/free-tier offsets. USD 25 is a planning budget, not a hard
cap; 55s invocations approach USD 28.34 before extra growth/traffic. Prices, source
documents, formulas and limitations are in the architecture document. AWS runtime
performance and future Parquet size have not been measured.

Remaining deployment gates: implement/test a raw-first S3 adapter, storage commit
and recovery protocol, external deadline support, IAM/secrets, private storage,
auditable scheduling/rate controls, monitoring and shutdown. Review retention
without enabling deletion of research history; then obtain separate approval for
resource creation and a bounded hosted test before any unattended enablement.

## 21A.3 controlled frequency experiment (1 December 2026)

The owner-approved foreground experiment completed **60 cycles / 120 HTTP
requests**, with 120 successful fetches and protobuf decodes, one attempt per
capture, no request failures and no retries. It ran from **17:39:26 to 18:08:58
AEDT**, within its 30-minute scheduling window. The first/last samples were at
offsets 0/1,770 seconds; no catch-up cycles, overlapping collection or extra live
requests were used for analysis. No OpenAI call, background scheduler, cloud
deployment or passenger-application change occurred.

Original run, raw protobufs, manifests and SQLite are preserved in the ignored
directory `data_collection/local_data/gtfs/experiments/21a2_live_owner_approved/`.
Detailed JSON and readable tables are in `analysis_21a3/detailed_report.json`
and `analysis_21a3/detailed_report.md` beneath it. The ignored offline analysis
utility is `data_collection/local_data/gtfs/analyse_21a3.py`. It reads saved bytes
and creates separate SQLite projections; it has no network or credential-loading
path. Original run files are not overwritten. The reviewed mapping is unchanged.

### Measured information retention

Aligned 60/300-second subsets contain 30/6 cycles from the same 60-cycle source.
Each selected cycle has one successful capture of each feed. Trip Updates have
60/30/6 unique header timestamps and payloads. Vehicle Positions have 58/30/6
unique header timestamps but 60/30/6 unique payloads: a repeated header timestamp
does not guarantee unchanged content. Content checksums remain necessary.

| Metric | 30 seconds | 60 seconds | 300 seconds |
| --- | ---: | ---: | ---: |
| Full-network unique vehicle reports | 8,196 | 4,895 | 1,161 |
| Pilot unique vehicle reports | 1,342 | 782 | 177 |
| Pilot vehicle reports retained relative to 30s | 100% | 58.3% | 13.2% |
| Pilot repeated vehicle-report proportion | 30.1% | 18.5% | 6.8% |
| Full-network unique arrival/departure prediction states | 19,369 | 18,192 | 12,536 |
| Pilot unique arrival/departure prediction states | 3,124 | 2,915 | 2,239 |
| Pilot observed prediction revisions | 3,424 | 2,698 | 1,159 |
| Pilot exact 30s revision transitions still observable | 100% | 78.1% | 25.2% |
| Pilot median positive measurement update interval | 32s | 61s | 290s |
| Pilot p95 positive measurement update interval | 68s | 100s | 342s |

Unique reports here include source measurement timestamps and content, excluding
feed header/entity IDs. Their counts also equal distinct timed coordinate samples
in this experiment. Repeated content is not evidence that a train is stationary.
Positive measurement intervals describe observed source-timestamp advances, not
every upstream update. Revisions describe reported forecasts, not actual delay
outcomes. The median absolute time/delay revision was 60 seconds for each sampler;
the pilot p95 was 60/120/120 seconds and maximum 600/600/240 seconds respectively.

The exact-revision metric requires both adjacent baseline forecast states to be
observed. A coarser sampler can detect a net change while missing intermediate
revisions. Relative vehicle retention is 59.2%/15.4% at 60/300 seconds when the
30s baseline is restricted to the same observed end time; exact revision retention
is 80.5%/29.9%. Thus the information loss is not solely an end-of-window artifact.
No missing observations were forward-filled.
The 30s baseline can itself miss intermediate upstream updates; 100% retention
means 100% of this sampled reference, not complete operational ground truth.

### Freshness and exploratory GPS assessment

At 30s sampling, median header age was 6.86s for Trip Updates and 17.21s for
Vehicle Positions. Individual vehicle ages were substantially less uniform:

| Scope / sampling | Median | p90 | p95 | Maximum |
| --- | ---: | ---: | ---: | ---: |
| Full network / 30s | 38.38s | 357.36s | 503.84s | 906.61s |
| Full network / 60s | 39.01s | 357.36s | 504.47s | 906.61s |
| Full network / 300s | 36.61s | 341.42s | 491.68s | 906.61s |
| Pilot / 30s | 37.28s | 289.96s | 477.84s | 882.81s |
| Pilot / 60s | 37.33s | 282.64s | 477.56s | 882.81s |
| Pilot / 300s | 32.47s | 267.74s | 462.79s | 762.74s |

At 30s, 18.4% of pilot vehicle reports were older than 90 seconds and 9.6% older
than five minutes. Coarser subset age differences can reflect sampling phase;
they do not show that polling less frequently improves source freshness.
All Trip Updates omitted individual measurement timestamps. Feed age therefore
cannot establish the age of each forecast. Percentiles use nearest rank;
ordinary sample medians are reported separately.

Four purposively selected matched trips cover both lines and both static direction
codes. Each appeared in all 60 captures, with 48-54 distinct coordinate pairs;
the five-minute subsets retain only six points. Five-minute straight-line steps
reached 3.85-5.28 km in these examples, omitting many intervening 30s positions.
An added-service example has 56 captures/42 coordinates, versus five five-minute
points. None of these examples has missing frames inside its observed presence
span. They show useful trajectory detail, not universal feed reliability: the
population has stale measurements, and four one-second source-timestamp
regressions occurred on other Lilydale services.

Detailed point sequences and timestamps are retained locally. No geofence, stop
arrival/departure inference or rail-path distance was implemented. Vehicle stop
IDs/sequences/status were absent; past-dated stop times and missing uncertainty
do not prove actual outcomes.

### Matching, occupancy and observed source limitations

- Full-network entity-weighted static matching was 96.8% for Trip Updates and
  97.9% for vehicles. Pilot matching was 85.2%/88.8%; unique-trip rates were
  83.6%/84.8%. The detailed report includes all denominators per interval.
- Nine pilot added-service identities stayed consistent, with no gaps inside
  their observed Trip Update spans. Seven were also represented by associated
  vehicle reports. One vehicle persisted for a capture after its corresponding
  Trip Update disappeared; it correctly remained unmatched in that snapshot,
  despite earlier added-status evidence. Disappearance is not cancellation.
  Added IDs are not forced into the static schedule, and their physical vehicle
  type is not inferred from identifier text or the train-route ID alone.
- Eleven full-network trip instances explicitly reported cancellation; none
  were in the pilot. Two full-network instances had changes between reported
  `SCHEDULED` and `CANCELED` states. These are source statuses, not inferred from
  missing records or a claim about every service on a line.
- No aggregate, carriage or stop-departure occupancy field appeared in any
  capture. This establishes no usable crowding target for this experiment;
  it does not mean trains were empty or that occupancy can never be published.
- Negative bearings persisted: 2,836/12,723 full-network vehicle reports and
  288/1,919 pilot reports. All reported bearings fell within [-90,270) degrees,
  compatible with a signed-angle convention but insufficient to verify one.
  Finite original values and flags remain preserved; no correction was applied.
- The source supplied contradictory timing values on `SKIPPED` stops: 797 event
  observations overall, including 745 pilot observations across repeated
  snapshots. These are not 745 separate cancelled services. Existing validation
  rejects those predictions, and raw bytes retain the evidence. The collector gap
  identified here was corrected in 21A.4 above: the explicit skipped status now
  survives independently while invalid timing remains rejected.

### Storage estimates and recommendation for 21B

Raw feeds cover the full network; normalized SQLite covers the pilot only.
Observed full-network decompressed bodies total 8.67/4.32/0.87 MiB for the
30/60/300s subsets. Gzip bodies total 1.92/0.96/0.19 MiB. All selected payloads
are distinct, so content-addressed raw deduplication saved no additional space.
Corresponding SQLite projections occupy 42.73/21.59/4.72 MiB.

The following **planning extrapolations** assume continuous 24/7 operation for
30 days at this observed evening load and compression/deduplication/density.
They are not forecasts or cloud price estimates. Fixed SQLite schema overhead
is counted once; long-run index growth, off-peak density and outages are unknown.
These are generated-volume / 30-day-retention scenarios, not a claim that the
current seven-day stop-on-age policy would collect continuously for a month.
Actual resident storage depends on a separately implemented retention policy.

| Estimated GiB / 30 days | 30 seconds | 60 seconds | 300 seconds |
| --- | ---: | ---: | ---: |
| Decompressed raw bodies | 12.19 | 6.08 | 1.22 |
| Deduplicated gzip bodies | 2.70 | 1.35 | 0.27 |
| Capture manifests | 0.48 | 0.24 | 0.05 |
| Pilot SQLite prototype | 60.02 | 30.29 | 6.57 |
| Gzip + manifests + pilot SQLite | 63.21 | 31.88 | 6.89 |

**Recommend a 30-second interval for the initial 21B research collector**, subject
to a separately approved deployment and durable storage/retention plan. It
preserves substantially more GPS and revision history for the stated modelling
objectives. Sixty seconds is an explicit lower-storage compromise for forecast
snapshots (93.3% of pilot prediction states retained), with materially reduced
GPS/revision coverage. Five minutes is too sparse for the intended exploratory
station-event work in these observed examples. No default interval was changed.

The skipped-status issue is corrected in 21A.4. Before AWS, address timestamp regression monitoring,
durable raw/capture/normalized storage, access/secret management, overlap prevention,
shared quotas, failure monitoring and shutdown. The local raw retention policy
stops on limits rather than pruning; SQLite remains uncapped. Its large projected
footprint justifies reviewing normalized representation, compression and capture
links before unattended deployment. Thirty-second polling cannot repair stale
upstream positions or supply absent actual-event/crowding labels.

One evening half-hour on one date cannot establish off-peak/weekend/seasonal
behaviour, long-term identifier stability, outage rates or monthly volumes.
Repeat broader validation only under a new explicit authorization. All current
analysis and projected databases were produced offline from the approved captures.
SQLite integrity and analysis invariants passed; hashes confirm that original
`report.json` and `observations.sqlite3` were unchanged by analysis. Credential
scans found no key exposure. Generated data/reports and the analysis utility are
gitignored. No staging, commit, push or deployment was performed.
Focused offline safety regression:
`uv run --offline --frozen pytest -q tests/test_data_collection_readiness.py -k "experiment or failure_manifests"`
passed **16 cases** (67 deselected). No production code or tests were changed in
21A.3; the full project suite was not rerun for this analysis-only increment.

## 21A.2 historical collection readiness

This increment used synthetic fixtures and existing saved reports only. It made
no live GTFS/PTV or OpenAI requests and changed no passenger-application code.
The reviewed static mapping and original 21A.1 captures remain unchanged.

### Version 2 records and migration

New normalized records use `record_schema_version="2.0"` and SQLite schema 2.
Vehicles now retain latitude/longitude, bearing (degrees), speed (metres/second),
odometer, raw direction ID, original trip relationship, stop ID/sequence/status,
congestion, aggregate occupancy and separate carriage occupancy where supplied.
Source, vehicle-measurement, capture and collection start/finish times remain
distinct. Coordinates must be finite and in range; bearing is [0,360), speed and
odometer are nonnegative. Missing fields are null, not defaults from protobuf.
The saved 21A.1 feed contains 47 negative reported bearings (two pilot vehicles).
V2 retains finite original values in `reported_bearing`, leaves validated `bearing`
null outside [0,360), and adds `vehicle_field_issues`/quality counters. It does not
rotate or reinterpret those values or discard otherwise valid GPS coordinates.
Explicit zero coordinates, speed, direction, stop sequence and occupancy survive.
Carriage percentage -1 remains the explicit unavailable sentinel; no carriage
values are aggregated into a fabricated vehicle load.

Opening a v1 database makes a consistent SQLite backup named
`<database>.pre_v2_<random-id>.sqlite3`, then migrates in one transaction under a
write lock. Original rows, keys, first capture times and schema tags stay intact.
New columns are null in historical rows: no coordinates, direction, matching
labels, source version or capture membership are invented. Unknown future database
versions fail closed. Migration failure rolls back table/version changes; the
backup remains available. Migrate during a stopped local collection, not while
other programs are writing. No actual 21A.1 database was migrated in place.

### Identity, repeated observations and static association

There are two deliberately different keys:

- `observation_key` retains the source-feed timestamp and reported content. An
  identical feed deduplicates; a later feed or changed prediction remains history.
- `measurement_key` excludes feed-header/capture time, entity ID and derived
  matching annotations. It identifies unchanged reported content across feeds.
  Changed prediction values or vehicle measurements produce new keys. A new
  timestamp with unchanged GPS is still a new reported measurement, not proof
  that the train moved. Same-timestamp corrections are retained too.

Both include static snapshot and trip-instance identity (service date/start time
when present); they do not merge trip IDs across timetable versions. Each attempt
has a collection row. `collection_observations` links every selected row, including
duplicates, to its capture; `measurements.first_available_utc` is the earliest
recorded Hopwise capture time for that content. It is not the provider publication
time. Legacy v1 capture membership cannot be recovered and is not fabricated.
Legacy quality records remain version 1; newly added metrics were not measured
for those historical captures.

`matching_status` distinguishes `exact_static_trip_id`, `explicit_added` and
`unmatched`. Exact trip-ID membership is not a calendar-validity guarantee.
Original `schedule_relationship` stays unchanged. A vehicle may additionally
carry `associated_trip_schedule_relationship` from an unambiguous, exact
trip/route/service-date/start-time join to this cycle's Trip Updates. This never
borrows an old cycle's status or uses identifier prefixes. Added services retain
their reported stop/time/delay fields without invented scheduled baselines.
Static-match counts and added-status counts are independent evidence and can
overlap if a publisher marks a static ID as added.

Service dates are preserved as reported, not replaced by the capture date.
`service_time.service_time_utc()` supports elapsed GTFS times beyond 24:00 using
the documented local-noon-minus-12-hours time base and `Australia/Melbourne` DST.
It is an explicit static-time utility, not an automatic schedule enrichment path.

### Raw snapshots and retention controls

The normal collection CLI now archives the complete validated network feed before
committing pilot observations. Library callers pass a `RawSnapshotStore` explicitly.
Default archive location is `<database stem>_snapshots` beside SQLite:

```text
<archive>/raw/<feed>/<hash-prefix>/<sha256>.pb.gz
<archive>/captures/YYYY/MM/DD/<capture-id>_<feed>.json
```

Payloads are lossless and content-addressed per feed. Identical bodies share one
object while every attempt receives a separate manifest. Manifests contain the
unique per-feed capture ID, cycle collection ID, start/completion/capture times,
feed timestamp, original size/hash,
static snapshot/mapping IDs, schema/collector version and fetch/decode outcomes.
They include provider/license attribution, never credentials or request headers.
Manifest capture outcomes describe fetching/decoding; uncomputed insertion,
deduplication and repetition counters are omitted. SQLite is authoritative for
normalized transaction success and final counters. Objects/manifests use temporary files, fsync and
atomic rename. Filesystem and SQLite commits are not a distributed transaction;
an interruption can leave an unreferenced raw object or a `started` database row.

Only successfully decoded, supported full-dataset protobufs get raw bodies.
Malformed/unsupported/authentication/error responses get safe metadata only.
Bodies echoing the actual key are rejected. Individually invalid observations are
counted and omitted from normalization; their valid feed envelope is preserved
for offline investigation. Archive failure prevents a misleading successful
normalized collection. Reads verify the content-addressed checksum and bounded
decompression.

Defaults: gzip, 1 GiB total archive files, 10,000 capture manifests, seven-day age
threshold and the existing eight-MiB decompressed feed limit. Configure using
`--compression gzip|none`, `--raw-max-bytes`, `--raw-max-captures`,
`--raw-max-age-days` and `--archive`. Limits **stop new archive writes**, recording
`retention_limit` in SQLite; they never silently delete older data. The owner must
explicitly back up/archive or remove old runs before resuming. SQLite has no
automatic pruning. These are local single-writer safeguards; shared-writer/S3
quotas and lifecycle enforcement remain AWS prerequisites. Custom destinations
must also be gitignored.

The official [Transport Victoria dataset](https://opendata.transport.vic.gov.au/dataset/gtfs-realtime)
lists CC BY 4.0. Keep attribution with any redistributed derived/raw data, identify
changes and recheck current licence/entitlement terms before cloud redistribution.
No captured dataset or credential belongs in Git.

### Freshness and matching quality

Quality separates full-feed header age from individual TripUpdate/vehicle
measurement ages. It reports missing, stale and future measurement timestamps,
min/max age, missing reported event delays, explicit cancellations, validation
failures and pilot static/added/unmatched cohorts. Pilot repeated-measurement
counts come from previously committed content, not the header timestamp.
Counts retain explicit denominators (`trip_updates`, `vehicle_observations`,
`stop_time_observations`, `pilot_entities`, `pilot_measurements_checked`).
Divide by a nonzero denominator only; zero eligible records means an unknown rate.
Full-network raw metrics and normalized pilot metrics are not interchangeable.

Default warning thresholds are 300 seconds for the header, 90 for measurements
and 60 seconds of allowed future clock skew. `--feed-stale-after` and
`--measurement-stale-after` configure the ordinary CLI; `CollectorConfig` also
allows future-skew configuration. Thresholds are saved per capture. Stale rows
remain stored, with timestamps and warning counters, rather than being replaced
or discarded. A missing delay is not on time; a missing entity is not cancelled.

### Bounded frequency experiment (21A.2 preparation; 21A.3 execution above)

The foreground utility schedules both feeds at 30-second offsets, at most 60
cycles / 120 HTTP requests in a 30-minute scheduling window. It disables retries
and redirects, executes sequentially, skips missed slots rather than catching up,
and starts no request after the deadline. An already running network operation
still finishes under the existing HTTP/decompressed-body limits; 30 minutes is
not an OS-enforced kill timer. Authentication/429 stops immediately, including
before the second feed when applicable. Three consecutive failed cycles stop the
experiment; retention/storage failures also stop it. Ctrl+C exits and writes the
available report. SQLite preserves interrupted attempt records independently.

The [provider documentation](https://opendata.transport.vic.gov.au/dataset/gtfs-realtime)
was rechecked on 1 December 2026: Metro permits 24 calls/60 seconds. Two calls
every 30 seconds use about four/minute, below that published limit. Other users
of the same entitlement share its quota; this does not reserve capacity.

Offline synthetic run, using a virtual clock (no waiting or credentials):

```powershell
uv run --offline --frozen python -m data_collection.experiment --output local_data/gtfs/experiments/21a2_synthetic
```

**Command used for 21A.3. Do not repeat without new explicit owner approval and
a fresh output directory:**

```powershell
uv run --offline --frozen python -m data_collection.experiment --live-experiment --mapping data_collection/local_data/gtfs/static_4166e0caaf5e/pilot.reviewed.json --output data_collection/local_data/gtfs/experiments/21a2_live_owner_approved
```

`uv --offline` only controls dependencies; `--live-experiment` enables real GTFS
requests. The new output directory must not exist. There is no OpenAI path.
The completed 21A.3 run consumed its separate authorization. The earlier 21A.1
authorization did not authorize this experiment or future repetitions.

Each run saves SQLite, raw objects/manifests and `report.json`, including separate
30/60/300-second comparisons selected from aligned scheduled offsets. Missing
slots stay missing; no forward fill or additional API requests occur. Reports
compare unique source timestamps/payloads, vehicle measurements, GPS intervals,
measurement ages, prediction changes, duplicate observation/measurement links,
missing delays and data volumes. Measurement/prediction metrics cover the pilot;
raw feed hashes/sizes cover the network. This is descriptive sampling analysis,
not station-event inference, observed outcome labels or model training.

Remaining before AWS: choose durable object/manifest/normalized storage, enforce
shared quotas and reviewed retention/deletion rules, preserve refreshed static
snapshot provenance, add overlap protection/monitoring/shutdown and decide how
added services and old measurements enter modelling. Five-minute planned default
is unchanged; no cloud or unattended collector was enabled.

An offline replay of the original 21A.1 captures into a separate v2 directory
retained all 803 trip/stop rows, all 21 pilot vehicles with GPS, 824 capture links,
13 added trip entities and five exactly associated added-service vehicles.
SQLite integrity was `ok`; original inputs/databases were not modified. The
ignored validation report is under
`data_collection/local_data/gtfs/readiness_21a2_offline_705bdedaf455/validation.json`.

Validation on 1 December 2026: `uv run --offline --frozen pytest -q` completed
with **2,311 passed**, including 83 new readiness test cases (164 collector cases
including the original 81). Coverage includes migration/rollback, null/zero and
bad-field handling, snapshot integrity/quotas, repeated captures/measurements,
freshness, added-service joins, GTFS service dates/DST and experiment safety.

The synthetic CLI also completed 60 cycles / 120 intercepted requests. Its aligned
30/60/300-second subsets contain 60/30/6 cycles, 30/30/6 distinct vehicle
measurements and 29/29/5 prediction changes. These are expected fixture properties,
not measured live benefits of a particular collection frequency. The ignored
report is `local_data/gtfs/experiments/21a2_synthetic_validation_20261201/report.json`.
Credential scans found no key exposure; captures, databases and reports remain
excluded from Git. No live experiment or deployment occurred during 21A.2.

## 21A.1 controlled live validation completed (1 December 2026)

**The owner-approved one-shot validation succeeded.** Both official endpoints
accepted the dedicated `KeyID` header and returned HTTP 200 with valid GTFS 2.0
protobufs. Exactly one live request was made per feed, with retries and redirects
disabled. No alternate authentication was attempted, no OpenAI calls occurred,
and no recurring collection or cloud deployment was enabled.

The initial prerequisite check found only synthetic data. The owner subsequently
provided `data_collection/local_data/gtfs/gtfs.zip` (294,363,511 bytes). Its
`2/google_transit.zip` metropolitan member has now been inspected offline and
the reference files safely extracted. The original download remains unchanged.
The owner explicitly approved both train routes and the intentional exclusion of
separately identified replacement-bus routes. A byte-identical reviewed mapping
and a separate approval/provenance record preserve the original candidate and all
source checksums. No route or trip mapping was silently changed during promotion.

The live run is `20261201T053734Z_c9355dfbb44c`, captured around **16:37 AEDT**.
All later parsing, profiling, matching and replay used saved bytes offline. These
are single-snapshot findings, not evidence of coverage on other dates or times.

### Reviewed static mapping and preserved provenance

Local artifacts, all excluded from Git:

```text
data_collection/local_data/gtfs/static_4166e0caaf5e/
  pilot.candidate.json
  pilot.candidate.provenance.json
  review-summary.json
  pilot.reviewed.json
  pilot.reviewed.provenance.json
  reviewed-summary.json
  21a1_live_authorization_consumed.json
  metro_google_transit.zip
  agency.txt, routes.txt, trips.txt, stops.txt, stop_times.txt
  calendar.txt, calendar_dates.txt
```

The reviewed mapping conforms to the existing `CorridorMapping` schema and includes
4,665 explicit trip-to-route mappings from the source `trips.txt`.

| Selection | Exact GTFS route ID | Source short name | Source type | Static trip records |
| --- | --- | --- | --- | --- |
| Reviewed train route | `aus:vic:vic-02-BEG:` | Belgrave | 400 | 2,003 |
| Reviewed train route | `aus:vic:vic-02-LIL:` | Lilydale | 400 | 2,662 |
| Excluded replacement-bus route | `aus:vic:vic-02-BEG-R:` | Replacement Bus | 400 | Excluded |
| Excluded replacement-bus route | `aus:vic:vic-02-LIL-R:` | Replacement Bus | 400 | Excluded |

Selection uses actual short/long route metadata, not legacy PTV IDs, identifier
suffix guesses or destination labels. Replacement-bus records also have type
400, so that value alone does not distinguish these records from train routes.
The long names are `Belgrave Line` and `Lilydale Line` respectively for both the
train and corresponding replacement-bus records.

The source contains 34 metropolitan routes, 43,196 unique static trip records and
2,873 stop records. Both selected routes have calendar coverage from **25 November
2026 to 28 February 2027**, after considering weekdays and explicit date exceptions.
On the reference date 1 December 2026, the calendars activate 108 Belgrave and 203
Lilydale static trip records. These are schedule records, not observed live trains;
the coverage envelope does not guarantee a complete timetable throughout that period.

All 4,665 candidate trip IDs have stop-time records: 91,700 rows in total
(43,298 Belgrave; 48,402 Lilydale). Checks found no missing stop references,
invalid sequence values, duplicate trip/sequence keys or malformed nonempty
arrival/departure time strings in those pilot rows. Source checksums and the
candidate's schema/CSV consistency were verified. The existing 81 collector
tests still pass; no collector runtime or passenger code changed in preparation.

Provenance retains full source route rows, service calendars/exceptions, direction
counts, file hashes and review status. The archive SHA-256 is
`8c5c477b2046290952b44e6f843934837e3afaff9009dc9111fdac15ea266d49`;
the metropolitan archive SHA-256 is
`4166e0caaf5e8be4b9fa4e59927f5d4bd3ba6868683e93039bfd572334e4087a`.
The latter is the mapping's `static_feed_id` identity basis.

This feed supplies no `feed_info.txt`, so `gtfs_feed_version` is null rather than
invented. The exact downloader timestamp/source download URL were not recorded;
they remain null. The sidecar separately preserves the filesystem modification
time and the nested ZIP timestamp as evidence, without calling them a verified
download/export time. Both `/local_data/` and `/data_collection/local_data/` are
ignored; neither archives nor generated mappings belong in the release commit.

### Measured authentication, freshness and size

| Live capture | Trip Updates | Vehicle Positions |
| --- | --- | --- |
| Live requests / HTTP status | 1 / 200 | 1 / 200 |
| Fetch elapsed time, including body read | 0.384896 s | 0.350278 s |
| Decompressed response bytes | 121,965 | 26,418 |
| Protobuf initialization / header version | Valid / 2.0 | Valid / 2.0 |
| Source timestamp UTC | 05:37:31 | 05:37:14 |
| Source age at collection | 3.826 s | 21.426 s |
| Full-network entities | 315 | 188 |
| Belgrave entities | 30 | 13 |
| Lilydale entities | 14 | 8 |
| Combined pilot entities | 44 | 21 |

The elapsed times are one measured request each, not a latency distribution.
Both headers were fresh under the configured 300-second threshold. Vehicle
measurement age is separate: full-network median 43.426 s, p95 546.426 s and
maximum 673.426 s; 21/188 measurements exceeded 300 s. In the pilot, median age
was 41.426 s and maximum 211.426 s; 5/21 exceeded 90 s, none exceeded 300 s.
A fresh feed header does not imply equally fresh vehicle measurements.

### Exact static matching and direction coverage

| Scope | Trip Updates exact trip-ID match | Vehicle Positions exact trip-ID match |
| --- | --- | --- |
| Full network | 300/315 (95.238%) | 183/188 (97.340%) |
| Pilot combined | 31/44 (70.455%) | 16/21 (76.190%) |
| Belgrave | 17/30 (56.667%) | 8/13 (61.538%) |
| Lilydale | 14/14 (100%) | 8/8 (100%) |

All entities in both feeds supplied nonempty trip ID, route ID, start date and
start time. Thus matching denominators here include every relevant entity, not
just an identifier-complete subset. All matched trip calendars were active for
their reported service date; no matched route-ID conflicts were found.

The 13 unmatched pilot Trip Updates are all Belgrave records explicitly marked
`ADDED`. All five unmatched Vehicle Positions join by the exact combination of
trip ID, start date and start time to `ADDED` Trip Updates. This is evidence for
retaining a separate added-service cohort, not a reason to rewrite identifiers
or force a static match. It does not establish why a service was added or prove
its physical vehicle type. The approved route-ID scope remains unchanged.

Live `direction_id` was absent for **all** entities. Static lookups identify
direction codes 0/1 for 18/13 pilot Trip Updates, leaving 13 unknown, and 9/7 pilot
vehicles, leaving five unknown. Both codes occur on each line among matched
services. These are static-derived codes, not reported live direction or an
independently established cityward/outbound label. There were 167 exact trip-instance
joins between the two full feeds; the feeds are separate snapshots, not atomic.

### Observed timing, stop and occupancy fields

| Field / denominator | Full network | Pilot combined |
| --- | --- | --- |
| Trip Updates stop rows | 2,515 | 424 |
| Stop ID present | 2,515/2,515 | 424/424 |
| Stop sequence present | 2,515/2,515 | 424/424 |
| Arrival message present, per stop row | 2,344/2,515 (93.201%) | 394/424 (92.925%) |
| Departure message present, per stop row | 2,476/2,515 (98.449%) | 409/424 (96.462%) |
| Event time present, per arrival/departure message | 4,820/4,820 | 803/803 |
| Event delay present | 4,704/4,820 (97.593%) | 695/803 (86.550%) |
| Event delay missing | 116/4,820 | 108/803 |
| Explicit zero event delay | 1,746/4,820 | 193/803 |
| Negative reported event delay | 835/4,820 | 60/803 |
| Event uncertainty / source scheduled-time fields present | 0 / 0 | 0 / 0 |
| Vehicle latitude, longitude and bearing present | 188/188 each | 21/21 each |
| Vehicle measurement timestamp present | 188/188 | 21/21 |
| Vehicle current stop ID / stop sequence / status present | 0 each | 0 each |
| Vehicle occupancy status / percentage present | 0 each | 0 each |
| Carriage-detail records | 0 | 0 |
| Stop departure-occupancy status present | 0/2,515 | 0/424 |

Neither vehicle speed/odometer nor congestion fields were supplied. No supported
aggregate, carriage or departure-occupancy fields were observed; this is **not**
an empty-train finding or a claim that the provider never publishes occupancy.

All 2,515 stop IDs exist in the static stop table. Exact trip/sequence joins
cover 2,320 rows overall and 235 pilot rows; unmatched added trips lack a static
trip/sequence baseline. Joined stop IDs had no conflicts. For 4,460 comparable
events overall, including 451 pilot events, reported delay exactly matched the
reported time minus the matched static schedule. This checks internal baseline
consistency, not the accuracy of an observed arrival/departure outcome. Existing
stored source scheduled times remain null; the audit did not overwrite records
with derived schedules or infer a baseline for added trips.

Two full-network trips explicitly reported `CANCELED`; neither was in the pilot.
There were no `SKIPPED` stop statuses in this snapshot. Zero observed pilot
cancellations/skips is not an all-clear or proof about other moments.

There were 366 event times at/before the source header time overall, including
90 pilot events. **They are retrospectively dated reports, not verified actual
outcomes.** Every event omitted uncertainty, and TripUpdate measurement timestamps
were absent. The [GTFS reference](https://gtfs.org/documentation/realtime/reference/)
allows both estimated and actual times; missing uncertainty is unknown. This
sample cannot distinguish a measured past event from a past prediction that was
never corrected. Do not label these records as actual ground truth.

### Sanitized representative live records

Two events on the same reported Belgrave trip/stop illustrate why event type matters:

```json
{
  "trip_id": "02-BEG--77-T5-3613",
  "route_id": "aus:vic:vic-02-BEG:",
  "service_date": "20261201",
  "stop_id": "11123",
  "stop_sequence": 21,
  "arrival": {"reported_time_utc": "2026-12-01T05:45:00Z", "delay_seconds": -60, "uncertainty": null},
  "departure": {"reported_time_utc": "2026-12-01T05:46:00Z", "delay_seconds": 0, "uncertainty": null},
  "event_evidence": "reported timing; actual outcome unverified"
}
```

The arrival report is early; the departure report has zero deviation. It would
be incorrect to label this an observed early departure. All 60 negative pilot
delay values were arrival reports in this snapshot. Missing delays on added
services remain null, including the captured trip
`vic:02BEG:_:H:vpt._Belgrave_3453_20261201`; they do not become zero.

```json
{
  "trip_id": "02-LIL--77-T5-3214",
  "route_id": "aus:vic:vic-02-LIL:",
  "service_date": "20261201",
  "vehicle_timestamp_utc": "2026-12-01T05:34:04Z",
  "latitude": -37.817966,
  "longitude": 144.966827,
  "current_stop_sequence": null,
  "current_status": null,
  "occupancy_status": null,
  "occupancy_percentage": null
}
```

These are selected public operational fields only. No key, request headers,
registration, raw exception, passenger details or question text is included.

### Live storage, replay and validation artifacts

The existing parser/store retained **803 trip/stop observations and 21 vehicle
observations**, with two collection rows, zero validation failures and SQLite
integrity `ok`. Storage retained 108 null delays, 193 explicit zero delays and
60 negative delays. All 21 occupancy values remained null. An offline replay
into a separate SQLite backup inserted zero rows and identified 803/21 duplicates;
the original live database was not populated with replay metadata.

Ignored output directory:
`data_collection/local_data/gtfs/live_validation_20261201T053734Z_c9355dfbb44c/`.
It contains `capture_report.json`, `profile_report.json`, `assessment_report.json`,
`storage_verification.json`, `approval_execution_receipt.json`,
`observations.sqlite3`, an offline verification copy and two capped gzip
protobuf captures. Reports retain source hashes, HTTP metrics, denominator-based
full-network/per-line coverage and curated examples. Original candidate files,
approval provenance, source ZIP and source hashes remain intact.

The local one-shot script requires an explicit flag and refuses to consume the
same approval twice. The profiling script has no network path. Actual responses
were fetched once, then replayed through `collect_once` via `MockTransport`; no
second request was made to populate SQLite or calculate metrics. The normal
collector CLI, data schemas and passenger application were not changed.

**Full offline regression: 2,228 tests passed.** No implementation fix was required
for these successful captures, so no new production-code test was added.

### Synthetic storage checks completed

The existing CLI was run twice against a separate ignored database:

```powershell
uv run --offline --frozen python -m data_collection.collect --dry-run --db local_data/gtfs/validation_21a1.sqlite3
```

Both synthetic feeds decoded and stored successfully. After two cycles SQLite
contained one trip row, one vehicle row and four collection-metadata rows. Each
second-cycle feed reported zero new inserts and one duplicate. Read-only
`PRAGMA integrity_check` returned `ok`. The existing collector tests passed
**81/81**. No runtime fix or new test was necessary for this prerequisite check.

Example records below are **synthetic**, with frozen fixture timestamps; they
provide no evidence about current Metro services or live field availability:

```json
{
  "trip_id": "synthetic-trip-1",
  "service_date": "2026-11-30",
  "feed_timestamp_utc": "2026-12-01T00:00:00Z",
  "stop_sequence": 4,
  "scheduled_time_utc": null,
  "predicted_time_utc": "2026-12-01T00:02:00Z",
  "reported_delay_seconds": 30,
  "event_evidence": "prediction_or_status_only"
}
```

The synthetic vehicle row retained `occupancy_status=null` and
`occupancy_percentage=null`, rather than inventing an empty train or zero load.
The later authorized live run also passed storage/replay checks, as reported above.

### Obtaining or refreshing the static prerequisite

1. Open the official [GTFS Schedule dataset](https://opendata.transport.vic.gov.au/dataset/gtfs-schedule)
   and select **Data → GTFS Schedule → Download**. The catalogue currently lists
   a roughly 281-MB ZIP; use its current download control, not an old copied URL.
2. Save it under ignored `local_data/gtfs/static/`. Record the download UTC time,
   source URL and archive SHA-256. Preserve the original archive and identify the
   metropolitan branch, documented as folder `2`; inspect/extract its nested
   feed archive if present. Do not extract unreviewed ZIP member paths blindly.
3. Retain `routes.txt`, `trips.txt`, `stops.txt`, `stop_times.txt`, `agency.txt`,
   service calendars/exceptions and `feed_info.txt` when supplied. Record nested
   archive/file checksums and the supplied feed version. Establish actual validity
   from those files and the selected services, not the catalogue's rolling-window
   description or archive filesystem modification time.
4. Supply the extracted metropolitan folder path. Inspect real route metadata and
   its trip/service references to identify all applicable Belgrave/Lilydale IDs.
   Legacy PTV route IDs and destination labels are not substitutes.
5. Generate a candidate JSON using the existing `CorridorMapping` schema. Keep
   download/version/validity/route-evidence provenance in an adjacent file, with
   `review_status="candidate"`; the current mapping schema forbids extra fields.
   Do not label it reviewed or use it for a live request until the owner reviews
   the actual selections. The current selections have now been approved and a
   reviewed copy preserved; repeat this process for future schedule updates.

Example checksum command after obtaining the archive:

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath local_data/gtfs/static/gtfs.zip
```

### Profiling method and gaps identified at 21A.1

The authorized probe used **`max_retries=0`** for exactly one attempt/feed. The
normal CLI has bounded transient retries, so it is not an exact single-attempt
profiler. Authentication failures already do not retry. The consumed-approval
marker prevents repeating this one-shot capture; future live requests need their
own authorization. No alternate authentication mechanism was tried.

The local profiler used the captured protobuf bytes before projection, and the
existing parser/store received those same bytes through an offline transport.
The capture report records sanitized HTTP status, fetch elapsed time, byte count,
decoding and freshness. Presence checks use protobuf `HasField`, preserving
missing versus explicit zero values. Full-network, combined-pilot and per-line
denominators are separate; entities with missing identifiers would remain in
those denominators. All captured entities happened to have usable trip IDs.

Code review and the capture identified these limits in the **v1** collector.
The 21A.2 section above describes the implemented GPS/raw-retention/membership
changes; the original capture and its measurements are not rewritten:

- Collection metadata stores attempts, source hash/size and safe error category,
  but not HTTP status or HTTP-only latency. Start/finish times describe the
  collection, not an isolated HTTP measurement. Auth failures lose the 401/403
  distinction in persisted metadata.
- `Quality` is a full-feed counter set, not a per-line profiler. Outside/unmapped
  counts concern observation rows; they are not interchangeable with entity counts.
  It does not calculate static matching or all requested field-presence rates.
- The normalized projection omits direction ID, position coordinates, vehicle
  stop/status/sequence and carriage-only occupancy. The captured feeds supply
  GPS coordinates, but the normalized vehicle schema does not retain them. The
  one-off raw archives preserve this evidence for this run only. A versioned
  schema change or reviewed raw-retention path is needed before unattended
  collection if location-based modelling is an objective.
- Most scheduled times require later static schedule enrichment. Existing route
  lookup does not validate stop membership, calendars or every trip-instance join.
- Identifiers, source/measurement/collection times, mapping/source hashes and
  reported facts are retained. The normal collector retains neither raw bytes
  nor explicit per-collection observation membership. Hashes cannot recover
  omitted fields or reconstruct an exact repeated/revised snapshot. The capped
  raw archives and capture manifest enabled exact offline replay for this
  validation; that is not yet a general collection/retention capability.

The v2 collector addresses these storage/provenance gaps locally. Durable cloud
storage, retention enforcement and operational controls still precede unattended
collection. No passenger code needs to change.

### Modelling suitability and collection frequency

| Potential target | Assessment from the single live capture |
| --- | --- |
| Service-level reported delay | Feasible to retain reported stop-event histories for a trip instance; no trip-level delay was supplied. Added services need a separate static-baseline policy |
| Stop-level reported delay | IDs/sequences and many event delays are available; static schedule checks agree where a baseline exists. Preserve event type and missing delays |
| Changes in predictions | Repeated captures could support this, but one snapshot cannot demonstrate changes over time or establish operational outcome ground truth |
| Actual arrivals/departures | Not established; a prediction or past event timestamp is insufficient |
| Inferred arrivals/departures | GPS/time is available, but sampled vehicle stop/status/sequence is absent. V2 retains GPS; denser longitudinal validation and explicit uncertainty are still needed |
| Cancellation reports | Two explicit full-network reports, none in the pilot. Use publisher status only; disappearance/deletion is not proof of cancellation |
| Occupancy tracking | No aggregate, carriage or departure-occupancy fields observed. No usable live crowding target established; missing is not empty or zero |

Keep the planned five-minute interval unchanged for the initial coarse
prediction-history pilot. As an engineering assessment, it is likely too sparse
to resolve station arrival/departure transitions reliably. After live profiling,
consider a separately approved 30–60-second comparison experiment, respecting
measured feed cadence/cache behaviour and shared quotas. Higher sampling alone
does not turn predictions into verified events. No new interval or recurring
process has been enabled.

The mapping review, one-request authentication checks, field profile and SQLite
validation are complete; 21A.2 adds local GPS/raw retention and capture membership.
Before 21B, review durable retention, sampling, failure monitoring and deployment
controls, plus modelling policy for added/unmatched services and stale measurements.
Maintain compatible static snapshots as schedules change. One live snapshot does
not establish reliable historical outcome or crowding labels.

## Sources and credentials

Checked against public documentation on 1 December 2026:

| Feed | Documented HTTPS endpoint |
| --- | --- |
| Metro Train Trip Updates | `https://api.opendata.transport.vic.gov.au/opendata/public-transport/gtfs/realtime/v1/metro/trip-updates` |
| Metro Train Vehicle Positions | `https://api.opendata.transport.vic.gov.au/opendata/public-transport/gtfs/realtime/v1/metro/vehicle-positions` |

The endpoints come from the official [trip-update OpenAPI document](https://opendata.transport.vic.gov.au/dataset/2d9a7228-5b81-40d3-8075-ae7a3da42198/resource/0010d606-47bf-4abb-a04f-63add63a4d23/download/gtfsr_metro_train_trip_updates.openapi.json)
and [vehicle-position OpenAPI document](https://opendata.transport.vic.gov.au/dataset/2d9a7228-5b81-40d3-8075-ae7a3da42198/resource/e2158e21-e6cb-4611-919f-90117b36a610/download/gtfsr_metro_train_vehicle_positions.openapi.json).
They describe binary protobuf responses, a 30-second cache and approximately
20–27 requests/minute. The trip-update description excludes replacement buses,
deviations and platform information; do not assume comprehensive disruption or
stopping coverage. Service Alerts are optional and deferred from this capture.

**Authentication discrepancy:** the [dataset page](https://opendata.transport.vic.gov.au/dataset/gtfs-realtime)
explicitly specifies a `KeyID` request header and 24 Metro calls per 60 seconds.
The downloadable OpenAPI files instead list APIM subscription authentication.
This implementation follows the dataset's `KeyID` instruction. Obtain a separate
Transport Victoria GTFS-Realtime entitlement/key; legacy `PTV_DEV_ID` and
`PTV_API_KEY` are never substituted. On 1 December 2026 the approved `KeyID`
requests returned 200 for both feeds. Resolve any future 401/403 with the
provider; there is no alternate-header/query fallback.

Only the live CLI loads `.env`, with existing environment variables taking
precedence. Configure `GTFS_RT_KEY`, and optionally the two `GTFS_RT_*_URL` values
shown in `.env.example`. The URLs must be HTTPS without user information, query
or fragment. Redirects are rejected, so the key is never forwarded to a redirect
target. No credentials, headers, key-bearing URLs, error bodies or raw exceptions
are logged or stored. Raw retention includes only decoded, bounded GTFS protobuf
bodies and sanitized manifests in ignored local storage.

## Architecture and use

```text
CLI (offline by default or explicit live probe)
  -> collector.collect_once(config, store, mapping)
  -> bounded HTTP -> presence-aware protobuf decode
  -> full-feed quality metrics -> reviewed corridor selection
  -> atomic normalized observation + collection-metadata transaction
```

| Module | Responsibility |
| --- | --- |
| `data_collection/config.py` | Separate credentials, URL validation and fixed error categories |
| `data_collection/models.py` | Versioned typed observations, quality counts and collection metadata |
| `data_collection/corridor.py` | Reviewed GTFS route mapping; optional local trip-to-route lookup |
| `data_collection/decode.py` | Binary/schema validation, field presence and pilot selection |
| `data_collection/collector.py` | One collection cycle, retries, timing, freshness and safe logging |
| `data_collection/storage.py` | SQLite schema, stable deduplication keys and transaction boundaries |
| `data_collection/synthetic.py` | Explicitly synthetic protobuf inputs for the default command |
| `data_collection/collect.py` | CLI opt-in boundary and bounded quality report |
| `data_collection/raw_snapshots.py` | Content-addressed full-network snapshots, attempt manifests and non-deleting retention limits |
| `data_collection/service_time.py` | Explicit GTFS elapsed service-time conversion, including DST |
| `data_collection/experiment.py` | Bounded foreground experiment; synthetic virtual-clock default |
| `data_collection/sampling.py` | Aligned offline sampling comparisons from capture membership |

The only added dependency is `gtfs-realtime-bindings` (locked to 2.2.0), using
protobuf already present in the project. SQLite comes with Python. All timestamps
are timezone aware; collection clocks must return aware datetimes.

```powershell
uv run --offline --frozen python -m data_collection.collect --dry-run
# Omitting --dry-run also stays synthetic/offline.
uv run --offline --frozen python -m data_collection.collect --db local_data/gtfs/demo.sqlite3
uv run --offline --frozen pytest -q tests/test_data_collection.py
```

Dry-run intentionally writes synthetic observations to a separate SQLite file;
it means no live network, not no filesystem writes. Defaults are
`local_data/gtfs/synthetic.sqlite3` and, for live probes,
`local_data/gtfs/observations.sqlite3`. Avoid mixing synthetic and live databases.

## Pilot mapping and schedule joins

First obtain/review a matching [Transport Victoria static GTFS snapshot](https://opendata.transport.vic.gov.au/dataset/gtfs-schedule).
The metropolitan-train branch is documented as folder `2`; extract the nested
feed locally. This increment does not download the schedule. Review `routes.txt`
and provide its exact GTFS route identifiers for Belgrave and Lilydale. A line may
have multiple relevant GTFS route IDs. Do not copy the numeric IDs from Hopwise's
legacy PTV services, infer membership from destination labels, or guess prefixes.

Create an ignored local mapping such as `local_data/gtfs/pilot.json`:

```json
{
  "schema_version": "1.0",
  "static_feed_id": "owner-recorded-static-snapshot-checksum",
  "gtfs_feed_version": null,
  "routes": {
    "REPLACE_WITH_ACTUAL_GTFS_BELGRAVE_ID": "Belgrave",
    "REPLACE_WITH_ACTUAL_GTFS_LILYDALE_ID": "Lilydale"
  },
  "trip_routes": {}
}
```

These are placeholders, not usable provider IDs. Record the schedule checksum or
version in `static_feed_id`; if available, set `gtfs_feed_version` to the actual
`feed_info.feed_version`. An explicit mismatching realtime feed version fails
closed. Missing feed-version evidence remains unknown. Check snapshot validity
manually before unattended collection; a mapping file is not proof of currency.

`--trips path/to/trips.txt` streams a local static trip-to-route lookup and retains
only reviewed routes. It can resolve a missing realtime route ID from a trip ID;
conflicting identities are rejected. Otherwise unmapped records are counted and
excluded from the pilot. Full-feed quality counts are taken before selection, so
missing IDs and outside-corridor records remain visible. Collection is independent
of passenger requests. Pilot and missing-ID selection can still bias later models.

The next schedule-enrichment step needs matching `trips.txt`, `routes.txt`,
`stops.txt`, `stop_times.txt`, service calendars/exceptions, agency timezone and
version provenance. Join trip instance using service date/start time as required,
then stop sequence/ID, never a legacy run reference alone. Repeated stops need
sequence disambiguation. For [GTFS service times](https://gtfs.org/documentation/schedule/reference/#field-types),
retain times beyond 24:00 and apply the documented service-day time base, including
DST. This collector performs no static scheduled-time calculation. A missing
service date is not guessed from the collection date.

## Record semantics and schemas

New records have `record_schema_version="2.0"`; historical v1 rows remain v1.
`source_schema_version` retains the
supported GTFS header version, `1.0` or `2.0`. See the exact fields in
`data_collection/models.py` and the [GTFS-Realtime reference](https://gtfs.org/documentation/realtime/reference/).

| Record | Main fields |
| --- | --- |
| Shared observation | `collected_at_utc`, `feed_timestamp_utc`, `entity_id`, `trip_id`, `service_date`, `trip_start_time`, `route_id`, `static_feed_id`, `source_name`, both schema versions |
| Trip/stop observation | `observation_type` (arrival/departure/stop_status/trip_status), stop ID/sequence, `scheduled_time_utc`, `predicted_time_utc`, `reported_delay_seconds`, separate `trip_reported_delay_seconds`, prediction uncertainty, trip measurement time, original trip/stop schedule relationships |
| Vehicle position/occupancy | GPS/bearing/speed/odometer, vehicle ID/measurement time, raw direction/stop/status/trip relationship, aggregate/carriage occupancy; shared trip identity/provenance |
| Collection metadata | Random collection ID, start/finish, feed name/time/age, freshness/status, source hash/size, attempts, seen/selected/inserted/duplicate counts, validation failures, safe error category, mapping checksum and full-feed quality counts |

`HasField` distinguishes absent scalars from explicit zero, including occupancy
`EMPTY`. Occupancy categories are not a numeric scale; percentages are optional
and may exceed 100. Aggregate vehicle fields are captured; carriage-only fields
are not aggregated. No occupancy fields were observed in the 1 December snapshot;
that does not establish their availability at other times.

Arrival and departure are separate rows. Stop-level delay is preserved independently
of trip-level delay; no delay propagation or estimate subtraction is performed.
The `predicted_time_utc` column holds the reported event time provisionally; past
timestamps alone do not prove an actual event. `event_evidence` explicitly carries
`prediction_or_status_only`. No observed arrival/departure outcome labels exist.
`scheduled_time_utc` is populated only when an explicit source scheduled-time field
is present; otherwise it is null until future schedule enrichment.

An explicit `CANCELED` trip relationship is retained as a trip-status record,
without fabricated stop events. Entity deletion or feed absence is not a cancellation.
Missing fields stay null. Contradictory timing on `NO_DATA`/`SKIPPED` stops is
rejected and counted; an identifiable `SKIPPED` status survives independently
as `stop_status` after 21A.4. Differential feeds and unsupported versions fail closed.

## Storage, quality and interruptions

SQLite has flat `trip_observations` and `vehicle_observations` tables, collection
metadata with JSON `quality`, a measurement registry, capture-membership links
and a schema-version table. Carriage occupancy is a JSON array, not flattened
into aggregate vehicle load.
Missing values use SQL NULL. Records can later be exported with a normal SQL
reader to partitioned Parquet; no Parquet/S3 framework is introduced here.

Observation keys hash source/schema, source time, trip/date/start-time, entity,
stop/sequence, observation type and the retained reported facts. Collection time
is excluded. If feed time is missing, the source-payload hash provides the fallback.
Repeated snapshots deduplicate, while new source times and changed reported facts
at the same source time are retained. First collection time is preserved. Each run
still gets separate metadata. These keys do not establish cross-version trip identity.

Each feed's `started` metadata is committed first. Observation inserts and final
metadata commit together, using SQLite transactions, WAL and a five-second busy
timeout. Interrupted writes roll back; surviving `started` entries are visibly
unfinished. Re-run the command after a failure: observation keys prevent duplicate
history. A storage failure is not a successful empty collection. The tested v1-to-v2
migration takes a backup and preserves historical values; unknown versions fail
closed and future changes require a reviewed migration.

The report distinguishes:

- `records_seen`: candidate observation rows encountered before pilot selection.
- `records_selected`: valid pilot rows before database deduplication.
- `records_retained`: newly inserted rows; `duplicate_observations` counts conflicts.
- `quality`: full-feed entity/trip/stop/vehicle counts, published delay/timestamp and
  occupancy coverage, missing identifiers, deleted/unrelated entities, excluded
  routes and validation failures. These metrics precede pilot filtering/deduplication.

One cycle shares a collection ID across its feed rows. Feed freshness uses the
collection time versus source header time: stale after 300 seconds, future-skewed
below -60 seconds, unknown when absent. Historical records are retained with these
qualifications. `partial` means validation/freshness limitations, not a proven outage.

HTTP read/connect operations are bounded (10-second default phases; connect capped
at five seconds), with at most three attempts/feed, 0.5/1-second ordinary backoff
and an eight-MiB decompressed body cap. A 60-second feed deadline is checked between
attempts/chunks; it cannot pre-empt an in-progress HTTP operation and is not a
strict end-to-end wall-clock limit. Use an external job timeout when scheduling.
Short numeric `Retry-After` values up to five seconds are honoured; longer/date-based
instructions defer the feed to a later run. Authentication errors do not retry.
No redirects or live fallback exist. One feed failure does not hide the other.

## Raw retention design

See the implemented 21A.2 raw storage and configurable non-deleting retention
policy above. The original 21A.1 two gzip captures remain intact in their own run
directory. Local databases, migration backups, WAL/SHM files, raw samples and both
local-data directories are gitignored. Keep custom output paths excluded too.
Future S3 retention/lifecycle and per-day object limits require separate review;
the local database currently has **no automatic pruning**.

## Controlled live probe (owner action only)

1. Obtain the dedicated GTFS key/entitlement and review the documented auth discrepancy.
2. Create the reviewed local static mapping; optionally supply matching `trips.txt`.
3. Set `GTFS_RT_KEY` locally or through managed secrets. Do not pass keys on the CLI.
4. Start with one feed and inspect the sanitized quality report:

```powershell
uv run --offline --frozen python -m data_collection.collect --live-probe --mapping local_data/gtfs/pilot.json --feed trip_updates
# Once that succeeds, test both feeds and optional static trip lookup:
uv run --offline --frozen python -m data_collection.collect --live-probe --mapping local_data/gtfs/pilot.json --trips local_data/gtfs/static/trips.txt
```

Here `uv --offline` controls dependency installation only; **`--live-probe` deliberately
enables GTFS HTTP requests**. Neither command calls OpenAI. They run once and exit.
Check source freshness, retained coverage, missing route/trip IDs and actual occupancy
publication before promising a useful delay/crowding dataset. These are examples
for a separately approved future probe, not instructions to repeat the consumed
21A.1 authorization. The completed two-request validation is reported above.

## Future AWS enablement (not authorized)

The 21B.2 [AWS collector design and implementation](data_collection_aws.md)
supersedes the earlier scheduling proposals. Thirty seconds is the approved design
target; the cloud adapter is implemented offline, but no schedule or deployment
has been enabled. S3 Bronze is the planned primary cloud
persistence, with local SQLite only for debugging. Future Silver/Gold work is
separate. The document covers Sydney costs, idempotency, private storage, timing
jitter, least privilege, quality monitoring, retention and shutdown. No deletion
of historical research data is enabled. Resource creation, bounded hosted tests
and unattended operation each require their own owner approval.

## Later passenger-count ingestion

Do not download multi-GB CSVs as part of this increment. A later bounded streaming
ingester should keep source checksums/model versions and preserve privacy bins.
The official [dataset limitations](https://opendata.transport.vic.gov.au/dataset/train-service-passenger-counts)
describe modelled counts, transfer ambiguity, disruption-related accuracy losses,
and missing-source counts that may appear as zero. These are not live headcounts
or precise ground truth.

The [published dictionary](https://opendata.transport.vic.gov.au/dataset/train-service-passenger-counts/resource/3efba881-89bc-40f9-8e82-c1b433dd1422)
defines boardings, alightings and arrival/departure loads rounded to tens, with
IEC 60559 tie handling. Its business day runs from 03:00 to 02:59 next day, and
`Train_Number` identifies a service for that business date. Preserve these source
semantics rather than replacing them with current calendar dates or live GTFS IDs.

Mapping historical train number/line/direction/station/sequence/scheduled times
to a current GTFS trip is not assured. It requires compatible historical schedule
snapshots and a reviewed, uncertainty-labelled crosswalk; never join solely on
train number or a PTV run reference. Future model splits should respect service
dates and source revisions, avoid prediction/outcome leakage, and evaluate missing
coverage before training any delay-risk or crowding recommendation model.
