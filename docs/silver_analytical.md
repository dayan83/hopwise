# Silver analytical datasets — Increment 22C

Silver makes the existing verified research data easier to query. It is a local
Python/PyArrow layer, not another ingestion system or a replacement for Bronze.
No AWS, live feed, PTV or OpenAI calls are involved. The active seven-day collection
is neither read nor changed. All generated outputs stay under ignored
`data_collection/local_data/silver/`; notebook source has no embedded data or outputs.

## Logical versus physical architecture

The 22A export already preserves source observations and field presence. 22B adds
exact instance candidates, agreed scheduled facts and calculated predicted delays.
Copying those millions of rows into another file would add storage without new
information. Silver reads those immutable Parquet files directly, pushes source
filters/projections into Arrow and appends analytical fields when requested.

| Dataset | Grain | Physical storage |
| --- | --- | --- |
| `trip_observations` | Original capture/entity | Logical view of 22B matched trips |
| `stop_prediction_history` | Original capture/entity/stop-update index | Logical view of 22B matched stops |
| `vehicle_observations` | Original capture/entity | Logical view of 22B matched vehicles |
| `capture_quality` | Original capture, including failed captures | Existing 22B capture index |
| `collection_slots` | Expected collection slot | Existing 22A slot table |
| `match_instances`, `match_candidates` | 22B evidence key and candidate | Existing 22B tables |
| `stop_match_resolutions`, `stop_match_candidates` | 22B stop evidence/candidate | Existing 22B tables |
| `scheduled_services` | Agreed exact scheduled instance associated with observations | Compact new Parquet |
| `scheduled_stops` | Scheduled instance + sequence + original stop ID | Compact new Parquet |
| `service_links` | One original 22B match key, nullable Silver service ID | Compact new Parquet |
| `stop_links` | One original 22B stop-match key, nullable occurrence ID | Compact new Parquet |
| `vehicle_measurements` | Vehicle + measurement timestamp + payload variant | Compact new Parquet |
| `service_coverage` | Resolved service association over the study window | Compact new Parquet |
| Prediction revisions | Each original stop observation in one resolved service/stop history | On-demand Python view |

The service population is **associated with reported observations**, not every
service in the timetable, every service that operated, or completed journeys.
No unobserved schedule population is materialized. Full associated stopping patterns
are included in `scheduled_stops`, but the count of stops actually represented by
reports is separate. A scheduled stop is not an observed station event.

## Identities and uncertainty

A trip definition, scheduled instance, capture observation and measurement are
different things. Silver preserves the original trip/capture/entity/stop-index keys
and existing 22B `match_id`/`stop_match_id`. Its observation ID includes the Bronze
dataset namespace, logical observation type and complete original key. A trip ID
alone never identifies a service instance.

Only 22B `unique_eligible_match` and `multiple_equivalent_matches` keys can link to
`scheduled_services`. Exact trip, service date, route, scheduled start and equivalent
ordered-pattern fingerprint define that association. The namespace and date support
multiple days. Explicit Trip Updates and Vehicle Positions can link to the same
association only through these agreed identifiers/facts, never capture proximity.
Candidate archives/IDs and original evidence keys remain accessible. Different
dates, starts or patterns cannot collapse into the same association.

Ambiguous, unmatched, special/cancelled/added and conflicting-start keys remain
nullable links. A calculated event-level delay may still be usable without a
complete service identity; revision comparisons require the stronger resolved
service **and** occurrence identities. This deliberately preserves 22B's distinction
between individual scheduled facts and whole-service resolution.

Stop identity includes sequence, so repeated visits remain distinct. Source stop
and platform identifiers survive. Station grouping uses only an explicit agreed
`parent_station`; otherwise the original stop ID remains the grouping key. It does
not infer station relationships from names or remove platforms. Metadata disagreements
produce null agreed metadata plus `static_attribute_conflicts`; candidate metadata
is retained in 22B and the original archives.

Dates and GTFS >24-hour/DST time semantics are inherited from 22B, not recalculated
from capture date. Scheduled UTC fields have corresponding timezone-aware
`Australia/Melbourne` fields; these represent the same instant. Source timestamps
are unchanged. Static direction is separately identified and never fills missing
reported direction.

## Data dictionary

| Field | Meaning |
| --- | --- |
| `observation_id` | Stable, source-dataset-scoped complete observation key |
| `match_id`, `stop_match_id` | Original evidence-specific 22B resolution keys |
| `service_instance_id` | Nullable agreed schedule association; not proof of physical operation |
| `stop_occurrence_id` | Nullable scheduled stop visit; distinct sequences survive |
| `capture_local`, `capture_local_date`, `capture_local_hour` | Melbourne representation of original capture time |
| `capture_local_weekday` | Monday=0 through Sunday=6 |
| `trip_update_timestamp_utc` | Original parent Trip Update timestamp; remains null when absent |
| `static_scheduled_arrival_utc`, `static_scheduled_departure_utc` | Original agreed 22B baselines |
| `arrival_time_utc`, `departure_time_utc` | Direct source event predictions, not actual outcomes |
| `*_effective_prediction_utc`, `*_prediction_origin` | 22B direct/derived/absent prediction distinction |
| `calculated_*_delay_seconds` | Predicted timestamp minus agreed scheduled timestamp |
| `*_delay`, `*_uncertainty` | Explicit nullable source values; missing is not zero |
| `until_*_scheduled_seconds`, `until_*_prediction_seconds` | Event time minus capture time, preserving fractional seconds |
| `*_scheduled_time_passed_at_capture` | Scheduled time <= capture; no evidence of actual occurrence |
| `eligible_arrival_delay`, `eligible_departure_delay` | Explicit conservative analytical subset, below |
| `measurement_id` | Exact vehicle/timestamp/payload variant; null if ID or timestamp is missing |
| `measurement_timestamp_group_id` | Vehicle/timestamp group which may contain conflicting variants |
| `vehicle_timestamp_utc`, `measurement_age_seconds`, `stale_measurement` | Original measurement time, age and freshness classification |
| `conflicting_payloads` | More than one payload at the same vehicle/timestamp |
| `first_capture_utc`, `last_capture_utc`, `observation_count` | Retrospective measurement visibility, not inference-time features |
| `potential_left_censored`, `potential_right_censored` | Scheduled endpoints extend beyond study start / in-flight grace end |
| `retrospective_summary`, `retrospective_static_association` | Explicit warning that the record uses retrospective information |

Original quality flags, field-presence masks, relationships, candidate counts,
temporal provenance and reported-versus-calculated discrepancies remain available.
Convenience quality flags expose equivalent schedules, version ambiguity (including
equivalent versions), unmatched trips, unsupported relationships, cancellations,
skipped stops and start conflicts. Event/stop conflict fields remain in the source view.
`capture_quality` retains provider failures and quality-partial captures even when
there are no decoded observations. `capture_has_quality_flags` exposes the original
capture flags; it does not redefine provider failure or discard valid rows from a
capture containing some independently invalid evidence.

## Analytical filters and denominators

Without an eligibility argument every original observation remains accessible.
No physical row is permanently removed.

- `eligibility="arrival_delay"` or `"departure_delay"`: require the existing
  `match_can_calculate_delay`, an available calculated delay, no stop/event fact
  conflict, no explicit delay discrepancy, and absolute delay <= the existing 22B
  7,200-second review threshold. Missing discrepancy is allowed if comparison was
  unavailable; missing calculated delay is never zero. Source values stay unchanged.
- `eligibility="vehicle_measurement"`: require vehicle ID and reported measurement
  timestamp, valid latitude/longitude, nonnegative source age and source stale flag=0.
  The existing >90-second source stale threshold is reused, not recomputed. This
  is useful for vehicle-only investigation and does not require a trip association.
- Prediction revisions additionally require one resolved service and stop occurrence.
  Ineligible event reports remain in the history and interrupt comparisons. No
  unsupported relationship can become a confirmed event merely by carrying timing.

Raw calculated delay availability must reconcile to 22B's 3,906,538 arrivals and
4,113,756 departures. Analytical inclusion/exclusion counts are separate and are
reported in the Silver manifest/report, including extreme and discrepancy counts.
Those reason counts can overlap. This is descriptive research filtering, not a
new matching rule or irreversible quality decision.

## Prediction histories, measurement histories and gaps

`data.revisions(service_id, occurrence_id, event="arrival")` sorts original rows by
capture time and a deterministic observation key. It distinguishes first observed,
repeated, changed, missing, ineligible and reappearing-after-gap predictions.
An absent 30-second slot or missing/ineligible prediction breaks continuity. No
revision delta bridges that gap. Multiple records for the same occurrence/capture
are labelled ambiguous rather than arbitrarily sequenced. First means first in
this supplied history, not the first prediction ever. An unchanged timestamp with
different delay/uncertainty remains inspectable in the retained original fields;
the revision classification specifically concerns predicted event **time**.

Vehicle measurements use all relevant reported payload fields, including trip
descriptor, timestamp, coordinates, bearing and statuses. Same coordinates are
not sufficient. Same timestamp with changed payload yields separate variants.
Capture time, age, stale classification and first/last visibility are not part of
measurement payload identity. All capture-level observations survive. The catalog's
first/last capture references and source match IDs support lineage; recomputing
`measurement_id` in the logical vehicle history retrieves every original reference.
A catalog association stays null if its contributing observations do not all
support the same service. No GPS-derived speed, stop events or crowding is added.

Coverage summaries distinguish collection slots, decoded reports, resolved schedule
associations, represented stops and measurement freshness. Reporting gaps are
differences between observed service slots, not inferred cancellations or outages.
Potential censoring is based on scheduled endpoints versus study boundaries; false
flags do not establish complete histories or operation. Repeated observations are
not independent services, and delay distributions are not actual punctuality.

## Build, verify and inspect

Run from the repository root using the existing environment:

```powershell
uv run --offline --frozen python -m data_collection.silver build
uv run --offline --frozen python -m data_collection.silver verify "<printed Silver directory>"
uv run --offline --frozen python -m data_collection.silver inspect "<printed Silver directory>"
uv run --offline --frozen python -m data_collection.silver report "<printed Silver directory>"
```

Input verification checks the 22B proof, all source/output hashes, schemas/counts
and original lineage without rerunning matching. The manifest fingerprints matching
inputs, implementation and settings. Repeated builds verify/reuse existing results;
changed inputs/code get a new dataset ID. A changed view implementation requires
rebuilding its versioned output, rather than silently changing an old view's meaning.
Publication uses a separate partial directory; failed partial evidence is retained.

```python
from data_collection.silver import SilverDataset
import pyarrow.dataset as ds

data = SilverDataset.open("<printed Silver directory>")
data.tables
data.schema("stop_prediction_history")
small = data.read("stop_prediction_history", route_id="aus:vic:vic-02-LIL:",
    service_date="2026-12-04", eligibility="arrival_delay", limit=100,
    columns=["observation_id", "service_instance_id", "stop_occurrence_id",
             "captured_at_utc", "static_scheduled_arrival_utc",
             "arrival_time_utc", "calculated_arrival_delay_seconds"])
conflicts = data.read("vehicle_observations", limit=10,
    filter=ds.field("trip_match_status") == "start_time_conflict",
    columns=["observation_id", "trip_id", "start_time", "match_id", "service_instance_id"])
```

`read()` returns an Arrow table; `.to_pandas()` supports familiar exploration.
`batches()` uses the same API for bounded-memory full-population aggregation.
`filter=` accepts Arrow expressions on original source fields; `route_id`, reported
`service_date`, inclusive `start` and exclusive `end` add source predicates. Start/end
must be timezone-aware. Service/occurrence parameters translate to exact source keys
for observation views. Use `filter=ds.field("service_instance_id")==sid` for physical
dimension tables. Do not blindly join candidate tables into observation histories.

## Introductory notebook

Open `notebooks/01_silver_data_walkthrough.ipynb` in VS Code's Jupyter extension,
select this project's Python 3.11 environment and run cells in order. The first
cell pins the verified local Silver directory. It teaches schemas, grains, one
deterministically selected pilot association, stopping pattern, prediction/revision
plots, vehicle ages/GPS reports, coverage, quality and simple reusable queries.

Pandas, NumPy and Altair already exist through Streamlit. Altair supplies plotting
without adding Matplotlib or another analytical engine. The notebook has no package
installation commands, credentials, API calls, private account details or committed
outputs. If VS Code needs `ipykernel`, install it separately through your approved
local environment workflow. No kernel/dependency installation is done here.

The offline replay command executes each code cell with the project interpreter,
validates charts, and saves a clearly labelled executed copy/report under ignored
local data. It is **not** a Jupyter-kernel or VS Code rendering test:

```powershell
uv run --offline --frozen python notebooks/run_walkthrough.py
```

## Leakage and future windows

Source reports were observable at capture, although a provider timestamp is not an
independent arrival outcome. Capture-local hour is a deterministic source-time
attribute. Static associations can be retrospective: neither archive equivalence
nor older local provenance verifies operational version identity or point-in-time
availability. Whole-window coverage, last prediction/position, counts, maximum delay
and future revisions are retrospective summaries and must not become earlier ML
features. All outputs remain `point_in_time_validated=false`.

Increment 23A should explore prediction dynamics, source quality and measurement
freshness, with explicit denominators and sensitivity to eligibility filters. Future
Gold work needs a validated as-of static policy, capture-only feature cutoffs,
chronological splits and independently justified targets. Actual station outcomes
remain unknown. Do not label the last prediction as actual arrival.

For a future approved multi-day input, first produce a verified historical/matching
dataset, then pass `--matching <directory> --output-root <root> build` before the
command verb. IDs include service date and complete evidence; cross-midnight
instances do not reset at partition boundaries. Overlapping windows can share
schedule/measurement identities while retaining separately scoped observation IDs.
Merging retrospective summaries requires recomputation from deduplicated original
observations; do not add counts or link unresolved instances by trip ID alone.
No seven-day retrieval or processing is part of this increment.

## Verified 24-hour build

The completed output is `silver_aeb7c35253401a1e69d5`, linked to the specified
22B dataset. It retains 526,046 trip, 4,431,711 stop and 339,632 vehicle observations
as logical views. The materialized tables contain 2,804 schedule associations,
50,111 full-pattern stop occurrences, 5,768 service links, 50,078 stop links,
209,811 vehicle payload measurements and 2,804 service-coverage rows. New Parquet
occupies 38,332,099 bytes; there is no additional observation-table copy.

The explicit delay filters include 3,905,309 arrivals and 4,112,803 departures.
Raw calculated availability is unchanged from 22B. Exclusions are 526,402 and
318,908 respectively out of all 4,431,711 stop observations; excluded rows remain
accessible without the filter. The additional exclusions beyond missing calculations
are 1,229 extreme arrival values and 789 extreme plus 164 discrepant departures.
No conflicting archived scheduled facts occurred in this real window; synthetic
22B tests cover those cases.

All 339,632 vehicle observations have an identifiable timestamp/payload key:
129,821 are repeat references to already represented payloads. There are 1,564
vehicle/timestamp groups with differing payloads (3,128 retained variants), commonly
different trip descriptors and sometimes different coordinates/bearings. This does
not itself prove faulty GPS; descriptor reassignment and changed source reporting
remain possible. There are 88,143 stale observations; 251,489 satisfy the vehicle
measurement filter. The 796 start conflicts and 7,699 unmatched observations remain
unassociated with a service and available for investigation.

Scheduled endpoints flag 74 associations as potentially left-censored and 129 as
potentially right-censored. These flags can overlap and do not measure completed
journeys. The completed 24-hour source collection had 2,866/2,880 paired-manifest slots and
5,730 successful decodes; this is a different denominator from schedule or GPS coverage.

Building took 247.203 seconds before final verification; measured Windows peak
working set was 1,838,366,720 bytes. The measurement catalog retains distinct payloads
in memory, so peak memory grows with distinct measurements, not just batch size.
Prefer separately verified daily windows for longer studies on a laptop. Future
large multi-day processing may need a disk-backed group aggregation; none is added
prematurely here. No new dependencies were installed. Actual Linux execution of
this increment and VS Code notebook rendering remain separate manual/CI checks.

The final focused regression run passed 411 tests on Windows (41 new Silver/notebook
cases plus 370 existing relevant cases). All nine notebook code cells passed sequential
offline Python replay in 256.141 seconds, producing three validated Vega-Lite chart
specifications. This was not a Jupyter-kernel execution. The authored notebook remains
output-free; executed evidence and plots are only in ignored local data.
