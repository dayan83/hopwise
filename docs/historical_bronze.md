# Historical Bronze retrieval and offline decoding — Increment 22A

This workflow copies an audited, finite collection into persistent local storage,
verifies its original evidence and decodes it without fetching another live feed.
It imports no passenger agent, OpenAI, runtime activation or AWS write functions.
It is separate from the running collector and never changes its configuration.

## What is reused, and what is different?

The existing protected 24-hour audit already contains the complete selected source
data. Its files are reused locally rather than downloaded. The new planner adapts
the existing manifest schema 2.0, content-addressed raw keys, slot reconciliation
CSV and durable DynamoDB receipts. SHA-256 uses `deployment.static.file_hash()`.
Protobuf decoding uses the installed GTFS Realtime bindings and the shared
`decode_message()`, `present()`, `enum_name()` and timestamp utilities in `decode.py`.
The live parser's filtering, normalization and skipped-stop rejection rules remain
unchanged. The shared envelope validation was extracted without changing those rules.

The live SQLite collector deliberately produces selected, validated pilot records.
Using that database unchanged for historical intermediates would lose full-network
records, original contradictory source fields and repeated capture observations.
The new tables therefore retain reported full-network facts and explicit presence,
including skipped-stop timing, and attach quality flags instead of pretending those
times are actual station events. No static match or arrival/departure outcome is inferred.

Parquet is the preferred portable intermediate export. PyArrow 26.0.1 is already
in the locked environment through Streamlit, so the bounded batched exporter needs
no dependency addition. It writes seven compressed tables with explicit nullable
schemas, UTC microsecond timestamps and service-date types. These are decoded
Bronze tables, not a completed Silver transformation. PyArrow is not added to the
deployed Lambda runtime or live collector.

SQLite is included in Python and already used by this project. It remains the local
decoding cache/query interface because foreign keys, indexed joins and observation
views preserve capture history without repeatedly decoding source payloads. It also
supports the first profile without a separate SQL engine. SQLite's footprint can be
much larger than compressed protobuf; Parquet provides compact portable outputs.
Original Bronze, the SQLite working database and Parquet outputs stay separate.

## Scope and selection

The initial plan is built from:

```text
build/bronze/benchmark21b4b_20261203T032958Z/collection24h_20261203T115223Z/cleanup_audit_20261204T125229Z/
```

Approved window: 3 December 2026 12:16:00 UTC through 4 December 12:15:59 UTC;
in-flight grace through 12:17:19 UTC. Membership follows **scheduled slot identity**,
not an S3 object's modification time or just when a request happened. The last valid
slot can finish after the scheduling end within grace. Capture IDs and partitioned
keys are recomputed from the 30-second slot and feed. Wrong IDs, times, references,
attempt counts, receipts or audit totals stop processing.

The protected audit hashes are verified before planning. The plan contains only
selected exact keys and expected sizes, original listing ETags/version IDs where
recorded, raw payload hashes, relevant evidence hashes and independent audit totals.
It excludes 76 earlier benchmark manifests and contains no seven-day manifests.
Absolute ceilings for this initial adapter are 2,880 slots, 12,000 objects and 80 MiB
of Bronze bytes. The tighter exact audit inventory governs actual retrieval:

| Item | Expected |
| --- | ---: |
| Scheduled slots | 2,880 |
| Paired-manifest slots | 2,866 |
| Paired HTTP-200/decoded slots | 2,864 |
| Manifests / actual HTTP attempts | 5,732 / 5,732 |
| Successful decodes | 5,730 |
| Failed requests | 2 Vehicle Positions HTTP 502 |
| Rate-gate rejected slots, no feed attempts | 14 |
| Distinct referenced raw objects | 5,452 |
| Raw capture references | 5,730 |
| Repeated raw references beyond first | 278 |
| Compressed raw bytes | 57,945,380 |
| Manifest bytes | 11,096,876 |
| Combined original Bronze bytes | 69,042,256 |

The initial implementation is bounded to a completed window of at most 24 hours.
Future longer windows can be processed as separately approved daily datasets; do
not increase bounds or retrieve the active collection just to exercise the tool.

## Local layout and integrity

```text
data_collection/local_data/historical_bronze/
  approved24h.plan.json
  bronze_<plan-identity>/
    plan.json
    inventory.json
    bronze/bronze/captures/year=.../month=.../day=.../hour=.../<capture-id>.json
    bronze/bronze/raw/<feed>/sha256=<prefix>/<payload-sha>.pb.gz
    evidence/                       # selected original slot/receipt/audit evidence
    retrievals/<UTC>.json
    decoded/v1_<decoder-identity>/
      observations.sqlite3
      decode.json
      parquet/v1_<exporter-identity>/
        <table>.parquet
        manifest.json
      profiles/<UTC>.json
```

The deliberately literal `bronze/` local subdirectory contains complete S3 keys;
the second `bronze` component is the original remote key prefix. Source keys are
not rewritten or recovered from filenames. Generated paths reject traversal and
Windows separators; generated data is already covered by `.gitignore`.

The inventory records each object's SHA-256 over **original compressed/JSON bytes**,
size, original S3 key, source listing ETag, nullable version ID, local reuse/retrieval
time and source method. No remote version ID or independently retrieved compressed
S3 SHA-256 is invented when the old audit did not record it. The gzip-decompressed
length and SHA-256 must match the original manifest; all references must resolve.
ETags are retained as opaque validators, not assumed to be MD5 checksums.

New writes use same-directory staging, fsync and atomic publication, with exclusive
single-writer locks. Existing different objects are errors, never repaired or
overwritten automatically. Missing files require an explicit reader, not a live
fallback. Interrupted retrieval resumes by rechecking existing files. A completed
inventory is immutable; subsequent reuse writes a separate small operation record.
An interrupted lock must be investigated manually before removal. Original build
evidence remains unchanged; it is no longer the only copy of the selected data.

The dataset is not tamper-proof against a person rewriting all bytes and all local
hashes. Protected audit hashes and inventory hashes establish local reproducibility,
not provider signatures. Back up the whole dataset including evidence and inventory.

## Read-only S3 fallback

**No AWS access is needed or used for the initial complete local copy.** The optional
fallback is explicit and exact-key only. It first checks a non-root STS identity,
then uses AWS CLI `HeadObject`/`GetObject`, pins known ETag/version, enforces expected
size, verifies returned checksums where available, and checks manifest/payload
content. It never lists a bucket, writes, invokes Lambda or reads SSM credentials.
CLI retries are disabled. Access restrictions stop the operation; raw AWS stderr
and authentication details are not printed or saved.

For a separately needed retrieval, the minimum is `s3:GetObject` on the selected
`bronze/captures/...` keys and referenced `bronze/raw/...` keys in the existing bucket.
`HeadObject` uses the same permission. `s3:GetObjectVersion` is needed only for explicit
version reads. No ListBucket, PutObject, DeleteObject, DynamoDB, Lambda, CloudFormation
or SSM permission is required. SSE-S3 does not require KMS permissions. Existing
permissions have **not** been freshly tested, because no remote reads were necessary.
If denied, provide a narrow policy for separate owner approval; never broaden access
or use a write operation to probe it.

## Intermediate schemas and identity

`decode.json` records schema/decoder identity, input inventory hash, database hash,
row counts, runtime, size and exact reconciliation. Decoder implementation changes
get a new output directory. Repeating the same decoder/input verifies and reuses
the existing database; it does not append another copy of the rows. Partial derived
databases are not published as completed output and remain available for diagnosis.

| Table/view | Logical key | Meaning |
| --- | --- | --- |
| `slots` | `slot_utc` | Every expected slot, including zero-attempt rate-gate rejections; original CSV row retained |
| `captures` | `capture_id`; unique `(slot_utc, feed_name)` | Original status, attempts, HTTP/decode outcomes, capture/feed times and ages, flags, static reference and manifest lineage |
| `payloads` | original `raw_key` | Distinct referenced compressed object, payload/compressed checksums, sizes, source header and entity count |
| `entities` | `entity_pk`; unique `(raw_key, entity_index)` | Source entity ordinal, ID, explicit deletion presence and message kinds |
| `trip_updates` | `entity_pk` | One distinct-payload trip update, descriptor, timestamps, trip delay, vehicle identifiers and flags |
| `stop_time_updates` | `(entity_pk, stop_index)` | One source stop update, both event submessages and their optional fields |
| `vehicle_positions` | `entity_pk` | One distinct-payload vehicle report with descriptor, position/status/load fields and flags |
| `trip_observations` | `(capture_id, entity_pk)` | Trip update associated with each capture observation |
| `stop_observations` | `(capture_id, entity_pk, stop_index)` | Stop update associated with each capture observation |
| `vehicle_observations` | `(capture_id, entity_pk)` | Vehicle report associated with each capture; measurement age and staleness computed against that capture |

Foreign keys link slot→capture→payload→entity→trip/stop/vehicle facts. Raw objects are
decoded once per content-addressed feed key, while views retain every capture.
Entity ordinals prevent repeated/missing entity IDs from overwriting source rows.
An entity's explicit deletion is retained and is not treated as trip cancellation.
Unrelated entity kinds remain represented in `entities` and in the original protobuf.

Times are UTC ISO-8601 strings or explicitly named source epoch-second integers.
Descriptor `start_date` remains its original YYYYMMDD value; `service_date` is its
validated ISO date. `start_time` is retained unchanged, including values above 24:00.
It is not replaced by the capture date. Invalid timestamps retain their source
integer, with null converted UTC time and a quality flag. Feed age comes from the
capture manifest; vehicle age is recomputed for each capture using reported time.
The stale threshold is the existing 90 seconds; future skew is separately counted.

Scalars are nullable: absent delay/speed/occupancy/status is NULL; explicit zero
remains zero. Enum names and numeric codes are both retained when explicitly present.
Parent-message presence is retained separately (`arrival_present`, `departure_present`,
`trip_present`, `vehicle_descriptor_present`, `position_present`). This distinguishes
an empty event submessage from no event. `presence_mask` bit i describes source
presence of column i in the corresponding column-order constants in
`historical_decode.py`, before the final mask/quality/evidence columns. For ordinary
nullable scalars it agrees with non-NULL; it also preserves presence when nonfinite
numeric source values require a null analytical value plus quality flag.

Negative bearings are preserved as reported, with `bearing_out_of_range`; they are
not silently normalized into a direction. Skipped/NO_DATA stops retain contradictory
timing with flags and `event_evidence='prediction_or_status_only'`. Cancellation and
trip deletion remain their explicit source relationships. Disappearance from later
feeds proves neither cancellation nor actual arrival/departure.

Indexes cover capture time/feed, payload associations, and route/trip/start-date/time.
Full repeated-observation views can be large; filter capture time and route early.
Raw original bytes preserve additional specification fields not projected into this
small first schema, including future extensions/carriage detail. They are not
claimed absent merely because no dedicated column exists.

## Commands

All commands run from the repository root. `uv --offline` controls dependency
resolution; only an explicitly selected S3 fallback can contact AWS.

```powershell
uv run --offline --frozen python -m data_collection.historical plan --audit-dir build/bronze/benchmark21b4b_20261203T032958Z/collection24h_20261203T115223Z/cleanup_audit_20261204T125229Z --output data_collection/local_data/historical_bronze/approved24h.plan.json
uv run --offline --frozen python -m data_collection.historical retrieve --plan data_collection/local_data/historical_bronze/approved24h.plan.json
uv run --offline --frozen python -m data_collection.historical list
uv run --offline --frozen python -m data_collection.historical verify data_collection/local_data/historical_bronze/bronze_a9761fd412a6d959851c
uv run --offline --frozen python -m data_collection.historical_decode data_collection/local_data/historical_bronze/bronze_a9761fd412a6d959851c
```

The decoder prints the exact database path. Use that path for the offline profile:

```powershell
uv run --offline --frozen python -m data_collection.historical_profile "<database path printed by historical_decode>"
uv run --offline --frozen python -m data_collection.historical_parquet "<database path printed by historical_decode>"
```

The Parquet manifest records each table's explicit schema, rows, size, checksum,
source dataset/database identity and PyArrow version. Row counts must equal the
decoder's reconciled counts. Writes go to a new partial directory, then publish
atomically; an existing export is checksum-verified and reused. Corrupt outputs
are errors, not automatically replaced. Partial failed exports remain diagnostic
evidence. Capture-linked views are materialized in Parquet so each observation is
available without requiring SQLite joins. Predicate filtering uses Parquet row-group
statistics; no claim of partition pruning or a new cloud ingestion pipeline is made.

Only if exact local objects are missing and read access is separately needed:

```powershell
uv run --offline --frozen python -m data_collection.historical retrieve --plan data_collection/local_data/historical_bronze/approved24h.plan.json --allow-s3-read --profile hopwise-owner --bucket <existing-approved-bronze-bucket>
```

Do not run this fallback merely to check authentication. No key or live endpoint
credential belongs in these commands. An identical existing plan is reused; a
different plan cannot overwrite it. Use a separately named plan for a different
approved daily window. Offline verify/decode/profile require neither the original
audit directory nor any AWS access once materialization is complete.

Example SQL, using Python's `sqlite3.connect()` or a local SQLite viewer:

```sql
SELECT slot_utc, worker_status, http_attempts
FROM slots WHERE durable_manifests = 0 ORDER BY slot_utc;

SELECT capture_id, captured_at_utc, trip_id, stop_id, stop_sequence,
       arrival_time_utc, departure_time_utc, arrival_delay, departure_delay,
       stop_relationship, quality_flags
FROM stop_observations
WHERE route_id = 'aus:vic:vic-02-BEG:'
  AND captured_at_utc >= '2026-12-03T12:16:00Z'
  AND captured_at_utc < '2026-12-03T12:20:00Z';

SELECT raw_key, COUNT(*) AS captures
FROM captures WHERE raw_key IS NOT NULL
GROUP BY raw_key HAVING COUNT(*) > 1;
```

## Profile interpretation and next matching increment

The profile reports capture/slot completeness, per-feed/hour entity observations,
field presence, relationships, quality flags, feed/measurement ages, stale reports,
unique reported identifiers, repeated vehicle measurements and stop prediction
revisions. Presence rates describe fields actually supplied, including explicit
zeros; they are not service reliability or occupancy estimates. Empty supplied
identifier strings should be separated from usable IDs in downstream work.
Raw payload duplication, repeated measurements and repeated capture observations
are separate counts. A revision compares reported values; it is not a measured delay
against a static baseline. Skipped timing is excluded from prediction comparison.

Percentiles in this new profile use linear interpolation at `(n - 1) * p`. The old
24-hour audit used nearest-rank `ceil(n * p) - 1`. Consequently p90/p95 values can
differ even for the same input measurements, particularly across jumps in stale
feed ages. For example, Vehicle Positions feed-age p95 is 936.843 seconds here
versus 940.664 seconds in the old audit. Counts, medians and audited presence/stale
counts reconcile; this percentile-method difference is not missing data.

Verified initial profile: 2,933 reported trip IDs, 16 route IDs and 515 vehicle IDs;
526,046 Trip Update observations, 4,431,711 stop updates and 339,632 vehicle observations.
All trip/route/date/start-time identifiers are supplied, while direction IDs,
trip-level timestamps/delays and Trip Update vehicle IDs are absent. All vehicle
reports provide vehicle ID, timestamp, latitude/longitude and bearing, but speed,
odometer, current stop sequence/ID/status, congestion and occupancy are absent.
85,105 distinct-payload vehicle facts have out-of-range bearing and retain that flag.
These are observed availability findings, not assumptions from supported protobuf fields.

Vehicle measurement age has a 39.349-second median and 541.682-second p95;
88,143 observations (25.95%) exceed 90 seconds. There are 129,820 repeated identical
vehicle measurement reports and 400,104 revised identified stop-update reports.
Explicit trip relationships include 19,841 ADDED and 2,148 CANCELED reports; these
are repeated source observations, not counts of distinct added/cancelled services.
Arrival/departure uncertainty fields are absent. Stop-level reported delays and
predicted times are available, but verified actual station outcomes are not established.

The persistent original Bronze copy is 69,042,256 bytes. The SQLite working cache
is 1,196,924,928 bytes and the seven Parquet tables total 75,563,724 bytes. On the
observed Windows machine, local copy/verification took 112.89 seconds, decoding and
reconciliation 979.92 seconds, profiling 270.22 seconds and Parquet export 271.64
seconds (the last two ran concurrently). No cloud performance inference is made.

Increment 22B should retain candidate version provenance from the versioned static
archive, rather than select the newest file. Match exact trip/route and service date
(calendar plus exceptions), retain descriptor start time for the instance, then
stop sequence with stop-ID agreement. Preserve the collector's configured static
reference as lineage, not proof of the timetable actually used by the provider.
Re-use the established Melbourne GTFS elapsed-service-day/DST conversion for >24-hour
times. Do not substitute capture day for service day or infer matches from line names.

Classify separately: one eligible candidate (still qualified by provenance), multiple
candidates with equivalent relevant stop/time facts, conflicting facts, service-date
mismatches, unmatched identifiers, and explicit non-scheduled/special services.
Compare actual versioned scheduled fields before labelling candidates equivalent.
Additional future support may project frequency-instance/modified-trip or platform
properties from the retained original protobuf when those fields are used; never
invent those values. The initial data has all essential trip/date/time/stop lineage
fields available for a bounded version-aware join. No complete Silver join, geofencing,
verified outcome labels, end-to-end journey planning or ML training is implemented.

The consolidated local completion report contains actual decoded counts, profile
findings, runtimes, storage, checksums and validation results. All data and reports
remain ignored local research material. No historical source evidence or private
learning-guide content is modified or published by this increment.
