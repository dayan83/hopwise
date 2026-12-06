# Historical static schedule matching — Increment 22B

## Method decided before the full matching run

This is an offline, retrospective association of reported GTFS Realtime data with
preserved schedules. It is not proof of the timetable historically in operation,
actual station events, train performance, occupancy or an ML training target.
Neither archive is privileged because it is newer, was retrieved earlier, or
produces a smaller delay. Original Bronze, decoded data and static archives stay
unchanged. No network or passenger-app code is involved.

1. Validate the existing historical inventory, decoded/Parquet checksum chain and
   both static objects/manifests. Use Parquet as the analytical input, without
   regenerating decoded records. Preserve original observation keys and columns.
2. Identify a trip with exact `trip_id`, reported route agreement and optional
   reported direction agreement. A trip instance additionally needs a service date
   and, for frequency services, a supported start time. Technical `service_id` is
   version-specific metadata, not evidence that equal IDs mean equal facts.
3. An explicit valid descriptor `start_date` takes precedence over capture date.
   A contradictory decoded date or invalid explicit date is retained as a problem,
   not repaired using the clock. With no explicit date, consider the current and
   previous Melbourne service dates, additional previous days for >24-hour static
   times, and the next date for advance reports. Calendar exceptions and exact
   start-time evidence may narrow this bounded set; otherwise retain ambiguity.
   This is deterministic inference, not an assumption that delay must be small.
4. Check weekday service plus calendar additions/removals in each archive. For
   ordinary scheduled trips, a supplied start time must equal the first scheduled
   departure (arrival fallback only if that departure is absent), in GTFS elapsed
   seconds. Do not compare modulo 24 or transform trip identifiers. Missing ordinary
   start time does not destroy an otherwise identified scheduled instance.
5. Exact frequency rows (`exact_times=1`) require a reported start on their exact
   headway grid and shift the template by that offset. Missing frequency starts,
   overlapping grids and non-exact frequencies stay ambiguous/unsupported; no
   approximate instance is manufactured. The real metro archives have no frequency
   table, but synthetic tests cover this boundary.
6. Preserve all examined version/date candidates with rejection reasons. Multiple
   eligible dates mean service-date ambiguity. Multiple eligible versions with
   differing relevant trip/stopping facts mean version ambiguity. A unique eligible
   candidate means uniqueness within this archive set, never complete historical
   archive coverage or independent verification of operational version identity.
7. Resolve stop occurrences by exact sequence and stop-ID agreement when both are
   supplied. Stop ID alone can match only one occurrence in a candidate; repeated
   visits stay ambiguous. Stop evidence may reject a version for that stop while
   retaining the trip's wider candidate set and the rejection details. Do not infer
   anything from an omitted realtime stop update.
8. Compare each scheduled fact across eligible stop occurrences. Equal arrivals
   can be used even if departures conflict. A value missing in one remaining
   candidate is not complete agreement. Preserve every conflicting candidate value.
   Compare stop identity/order, route, direction, pickup/drop-off and times without
   equating different hashes with conflict or equal trip IDs with equivalence.
9. Reuse `service_time_utc()`: GTFS elapsed time is anchored at local noon minus
   twelve hours, including DST transition days. Preserve service date and timezone;
   never convert via naive local midnight or replace it with capture day.
10. Calculate predicted minus agreed scheduled time in seconds. Positive is late,
    negative early, zero exact agreement with that baseline. Absolute reported
    event time takes precedence over a reported delay. If time is absent, an
    explicitly supplied delay may generate a separately labelled predicted time
    only with a defensible baseline. Preserve reported and calculated values and
    their difference; never use agreement to select the schedule. No delay
    propagation to unreported stops or implicit zero delays is performed.
11. Non-SCHEDULED trip relationships (including ADDED, CANCELED, UNSCHEDULED,
    REPLACEMENT, DUPLICATED, DELETED and NEW), entity deletion, and SKIPPED/NO_DATA/
    UNSCHEDULED stops are retained and excluded from event-delay calculations.
    Their structural candidate evidence can remain available. Explicit deletion
    is not cancellation; skipped timing is source evidence, not an actual event.
    Absent relationship fields retain NULL in source columns; GTFS's SCHEDULED
    default is used only for eligibility and explicitly flagged.
12. Vehicles use the same exact instance evidence, never capture-time proximity
    to a Trip Update. Keep their measurement timestamp and age. Static route and
    direction can be exposed only as agreed static attributes; do not fill source
    speed, stop sequence, occupancy or direction. Combining vehicle and trip
    histories later needs exact instance keys, as-of relationship/status handling,
    vehicle reassignment checks and preserved measurement chronology.

## Provenance and point-in-time limits

Keep archive/metropolitan hashes, archive observation and known retrieval times,
provider publication time (unknown here), and checksum-linked earlier local
provenance records. The earlier provenance was prepared on 1 December, before
archive ingestion on 5 December; these are different kinds of evidence. File mtime,
ZIP timestamps and HTTP Last-Modified do not establish provider publication.
Compare local evidence time with each observation, including when candidates are
reused across captures. A later retrieval does not invalidate a compatible schedule.
It does flag retrospective information and possible look-ahead leakage. The
collector's configured static reference is lineage, not provider-version proof.
All matching output remains unvalidated for point-in-time ML use. Future training
must use independently reviewed as-of availability, not retrospective coverage.

Primary statuses are mutually exclusive. Reasons and source-quality flags can
overlap. Matched categories are `unique_eligible_match`, `multiple_equivalent_matches`
and `ambiguous_version`; additional categories describe service-date/instance/stop
ambiguity, route/direction/start/stop conflict, calendar mismatch, unmatched IDs,
unsupported relationships or insufficient identifiers. Report each denominator
separately: trip IDs, evidence-specific instance keys and each observation type.

## Execution and output contract

Load each static metadata table once and each stop-time table once, retaining only
relevant trip IDs. Cache instance and stop-resolution keys with route, date, start,
relationship, direction, deletion and configured-provenance evidence intact. Missing
dates also include the observation's local reference day. Never key only by trip ID.
Candidate tables are normalized per matching key, not multiplied into every source
row. Stream Parquet batches; append annotations to original columns one-for-one.
Use integer observation keys in a small SQLite validation index to reject duplicates
exactly. Verify row counts, identity digests, checksums and nullable-field contracts.
Typed Parquet is the interchange format; no new dependency is intended.

Run synthetic edge cases, then a bounded stratified real sample including both
pilot lines, special/unmatched cases and overnight observations. Only then process
all 526,046 trip, 4,431,711 stop and 339,632 vehicle observations. Generated outputs
belong under ignored `data_collection/local_data/schedule_matching/`, with distinct
input/algorithm/scope identities. Never overwrite an earlier validated result.

## Input field availability and compatible reuse

The verified 22A Parquet inputs supply every reported trip/route/start-date/start-time
identifier and every Trip Updates stop ID/sequence in this dataset. No additional
field is essential for the supported exact candidate matcher. The optional feed
header version/modified-trip fields are not projected by 22A; both static archives
lack a provider feed_version, and special relationships are blocked from calculated
event delays, so no original decoded data is regenerated to invent a version mapping.
Original protobuf bytes remain available for a separately justified future projection.

Reported direction is absent, as are vehicle speed, stop ID/sequence/status,
occupancy and congestion. Trip-level timestamps/delays and event uncertainty are
also absent. Original NULL fields stay NULL. `agreed_static_direction_id` is a
separate qualified static fact. Source vehicle measurement time/age remain separate
from capture time. No GPS-derived speed, arrivals, transfers or passenger load is added.

Input checks verify original Bronze integrity, the inventory→decoder→Parquet
checksum chain, Parquet byte sizes/row counts and both static archives. Code/helper
fingerprints, Python/PyArrow/platform/tzdata versions and relevant configuration
identify new outputs. Capture lineage includes original manifest key/hash, raw key
and configured static reference in `capture_index.parquet`.

## Output tables

| Output | Logical key and purpose |
| --- | --- |
| `trip_instances` | `match_id`: evidence-specific identity/date/start/route/direction/relationship/provenance key; primary status, candidates, dates, agreed attributes |
| `trip_candidates` | `candidate_id`: each examined archive/date/template-offset combination, eligibility/reasons, static IDs and local/provider provenance |
| `stop_resolutions` | `stop_match_id`: instance key plus reported stop ID/sequence/relationship; consensus and per-event conflicts |
| `stop_candidates` | stop-match/candidate/occurrence: matching or rejected stop evidence, exact static times and source metadata |
| `matched_trip_observations` | Original `(capture_id, entity_pk)`, unchanged source columns plus matching annotations |
| `matched_stop_observations` | Original `(capture_id, entity_pk, stop_index)`, unchanged source columns plus candidate/fact/delay annotations |
| `matched_vehicle_observations` | Original `(capture_id, entity_pk)`, source measurement fields plus qualified static-instance annotations |
| `capture_index` | Original capture metadata plus a validation ordinal, retaining manifest/raw lineage |
| `trip_id_summary` | Exact reported ID, member statuses, primary category or mixed_outcomes and separate observation counts |

Every table has an explicit nullable Arrow schema in the manifest. UTC timestamps
use `timestamp[us, tz=UTC]`, service dates use `date32`, seconds/counts use integers,
and reasons/date alternatives use typed lists. Candidate IDs can be joined for
inspection, but do not join candidate tables blindly into observations and treat
the resulting duplicated rows as extra reports. Source columns are not overwritten.
The SQLite proof is an auxiliary exact identity index, not another observation database.

Primary stop status concerns stop/time/stopping-policy facts; original trip status
separately records wider route/direction/pattern ambiguity. For example, an
ambiguous trip pattern may still have equivalent arrival/departure facts at one stop.
Differences in pickup/drop-off remain visible even if event times agree. Those
times are scheduled timing records, not proof that passengers boarded or a train stopped.

## Copy/paste operations

From the repository root, all operations are offline. Defaults select the existing
24-hour Bronze dataset, its sole verified Parquet export and both usable archived
static versions. If multiple decoded exports exist, pass `--parquet` explicitly;
the tool does not silently choose the newest. This increment expects the two
reviewed static versions. Additional archives need an explicitly reviewed version set.

```powershell
uv run --offline --frozen python -m data_collection.schedule_matching validate
uv run --offline --frozen python -m data_collection.schedule_matching sample --limit 1000
uv run --offline --frozen python -m data_collection.schedule_matching run
```

The sample is stratified by route, relationship, instance status, stop relationship
and overnight context. It scans input columns to locate strata but bounds matched
observations per table; sample counts are not full-data coverage. Full processing
has no observation sampling. Each command prints its exact output directory.

```powershell
uv run --offline --frozen python -m data_collection.schedule_matching verify "<printed output directory>"
uv run --offline --frozen python -m data_collection.schedule_matching report "<printed output directory>"
```

Global path options precede the operation, for example a separately approved future
daily Bronze input can use `--bronze <dataset> --parquet <export> run`. Keep generated
outputs under ignored `data_collection/local_data/`. The seven-day dataset is not
retrieved or processed here. Future seven-day work can use the same exact keys and
batched annotations, with a separately validated input export and archive set.

Reports contain mutually exclusive primary counts with explicit denominators,
overlapping secondary reasons, pilot/full coverage, event-level facts, delay
comparison distributions, normalized evidence and real lineage examples. If no
real example of a requested category exists, the report says so; synthetic examples
are not presented as historical observations. `SHAREABLE_SUMMARY.md` is a compact
companion for sharing the findings. SQLite/Parquet/JSON research artifacts remain
local and Git-ignored.

## Verified 24-hour assessment (6 December 2026)

The complete run is `match_e738fdf422b4599edb06` under
`data_collection/local_data/schedule_matching/`. All 526,046 trip, 4,431,711 stop
and 339,632 vehicle rows reconciled to unique original identities. No original
observation columns were replaced and no candidate expansion multiplied rows.

| Observation grain | Equivalent candidates | Other preserved outcomes |
| --- | ---: | --- |
| Trip updates | 504,057 (95.82%) | 21,989 unsupported/special relationships |
| Stop updates | 4,158,857 (93.84%) | 272,854 unsupported/special relationships |
| Vehicles | 331,137 (97.50%) | 7,699 unmatched IDs; 796 start-time conflicts |

Both archived versions agree on the relevant facts for eligible observations.
There are no real unique-version or conflicting-scheduled-fact examples in this
window; synthetic tests cover those cases. Agreement recovers useful baselines
without identifying the historically operational timetable. The outputs retain
5,768 evidence-specific instance keys for 2,933 reported trip IDs and 50,078
stop-resolution keys. These are evidence keys, not counts of unique physical trains.

Calculated arrival deltas are available for 3,906,538 stop observations and
departure deltas for 4,113,756. All 3,906,538 comparable arrival pairs agree with
the explicit delay; 164 of 4,113,652 comparable departure pairs differ by 120 seconds.
The absolute prediction takes precedence, with both original values preserved.
No discrepancy is resolved by selecting a different archive. Extreme negative
values also remain flagged for review; these are predicted differences, not
measured actual outcomes.

Matching and serialization took 588.875 seconds on Windows/Python 3.11.14; the
subsequent independent verification took about 88 seconds. Peak process working
set was 659,255,296 bytes. Nine Parquet tables occupy 289,178,427 bytes, plus an
83,668,992-byte SQLite identity proof. Reports, provenance and checksums accompany
these outputs. The original 75.56 MB Parquet export remains unchanged. No new
dependencies were added. New Linux execution has not been verified in this increment.

The earlier archive has checksum-linked local preparation evidence dated
1 December; the newer archive was first retrieved on 5 December, after the source
observations. This distinction is recorded per candidate and capture. Publication
times and the actual operational version remain unknown. All rows are explicitly
not validated for point-in-time ML use.

Generate a fresh report (including route/date/hour/feed/relationship coverage and
real source-to-candidate examples) without rematching:

```powershell
uv run --offline --frozen python -m data_collection.schedule_matching report data_collection/local_data/schedule_matching/match_e738fdf422b4599edb06
```

See the returned local `REPORT.md`, `coverage.json`, `examples.json` and
`SHAREABLE_SUMMARY.md`. Operational completion evidence and preservation checks
are kept alongside the dataset, outside Git.

Example analytical query through the existing PyArrow environment:

```python
import pyarrow.dataset as ds

data = ds.dataset("<output>/matched_stop_observations.parquet", format="parquet")
rows = data.to_table(
    columns=["capture_id", "trip_id", "stop_id", "match_id", "stop_match_status",
             "static_scheduled_arrival_utc", "arrival_time_utc", "arrival_delay",
             "calculated_arrival_delay_seconds", "arrival_delay_difference_seconds"],
    filter=ds.field("arrival_delay_discrepancy") == True,
)
```

22C should build scheduled service and prediction-revision analytical views using
event-level agreement, source chronology and explicit quality filters. Candidate
equivalence is fact-specific; retain conflicting versions and unsupported records
in the intermediate layer. Ground truth, actual train delays and crowding remain
unknown. Future ML features require as-of source availability and provenance review,
while retrospective matching attributes and later archives must be excluded or
explicitly separated to prevent temporal leakage.
