"""Consolidate existing matching results without rematching or calling services."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from data_collection.deployment.static import file_hash
from data_collection.historical import read_json, require, publish
from data_collection.schedule_matching import json_bytes


def percent(n,d):
    return f"{100*n/d:.2f}%" if d else "n/a"


def coverage_profiles(directory):
    """Project and aggregate saved rows; never reselect a matching candidate.

    Each dimension reconciles independently to the observation-table denominator.
    Hours refer to capture time in Melbourne, not scheduled service hours. Missing
    dates/relationships remain separate groups rather than becoming guessed values.
    """
    result={}
    for kind in ("trip", "stop", "vehicle"):
        name=kind+"_observations"
        status="stop_match_status" if kind=="stop" else "trip_match_status"
        dimensions=["route_id", "service_date", "matched_service_date", "trip_relationship"]
        if kind=="stop":
            dimensions.append("stop_relationship")
        counters={key:Counter() for key in dimensions+["melbourne_capture_hour"]}
        columns=["capture_id", "captured_at_utc", status, *dimensions]
        n=0
        for batch in pq.ParquetFile(Path(directory)/("matched_"+name+".parquet")).iter_batches(
                batch_size=32768, columns=columns):
            table=pa.Table.from_batches([batch]); n+=len(table)
            local=pc.cast(table["captured_at_utc"], pa.timestamp("us",tz="Australia/Melbourne"))
            table=table.append_column("melbourne_capture_hour", pc.strftime(local,format="%Y-%m-%dT%H:00%z"))
            for dimension, counter in counters.items():
                grouped=table.group_by([dimension,status]).aggregate([("capture_id","count")])
                for row in grouped.to_pylist():
                    value=row[dimension]
                    counter[(str(value) if value is not None else None,row[status])]+=row["capture_id_count"]
        groups={}
        for dimension,counter in counters.items():
            require(sum(counter.values())==n,"report_grouping_reconciliation_failed")
            groups[dimension]=[{"value":value,"status":outcome,"observations":count}
                for (value,outcome),count in sorted(counter.items(),key=lambda x:(str(x[0][0]),x[0][1]))]
        result[name]={"observations":n,"source_feed":"vehicle_positions" if kind=="vehicle" else "trip_updates",
                      "groups":groups}
    return result


def report(directory):
    directory=Path(directory)
    m=read_json(directory/"manifest.json")
    v=read_json(directory/"verification.json")
    require(v["manifest_sha256"]==file_hash(directory/"manifest.json"),"matching_manifest_changed")
    for item in m["tables"].values():
        require(file_hash(directory/item["file"])==item["sha256"],"matching_output_checksum_mismatch")
    summary=m["summary"];facts=summary["facts_and_delays"]
    now=datetime.now(timezone.utc)
    out=directory/"reports"/now.strftime("%Y%m%dT%H%M%S%fZ")
    out.mkdir(parents=True)
    profiles=coverage_profiles(directory)
    for name,profile in profiles.items():
        require(profile["observations"]==m["reconciliation"][name]["output_rows"],"report_row_count_mismatch")
    publish(out/"coverage.json",json_bytes(profiles))
    status_rows=[]
    for table,counts in summary["primary_outcomes"].items():
        denominator=m["reconciliation"][table]["selected_rows"]
        for status,n in sorted(counts.items()):
            status_rows.append(f"| {table} | {status} | {n:,} | {percent(n,denominator)} |")
    primary="\n".join(status_rows)
    instances="\n".join(f"| {k} | {n:,} |" for k,n in sorted(summary["trip_instance_primary_outcomes"].items()))
    trip_ids="\n".join(f"| {k} | {n:,} |" for k,n in sorted(summary["unique_trip_id_primary_outcomes"].items()))
    pilot_rows=[]
    for route,label in sorted(summary["pilot_routes"].items()):
        for table,byroute in summary["per_route"].items():
            counts=byroute.get(route,{})
            pilot_rows.append(f"| {label} | {table} | {sum(counts.values()):,} | "+", ".join(f"{k}: {n:,}" for k,n in sorted(counts.items()))+" |")
    pilot="\n".join(pilot_rows)
    counts="\n".join(f"| {table} | {r['input_rows']:,} | {r['output_rows']:,} | {r['unique_identities']:,} |" for table,r in m["reconciliation"].items())
    factrows=[]
    denominator=m["reconciliation"]["stop_observations"]["selected_rows"]
    for event in ("arrival","departure"):
        get=lambda k:facts.get(event+"_"+k,0)
        factrows.append(f"| {event} | {get('agreed_schedule'):,} | {get('conflicting_fact'):,} | {get('calculated_available'):,} | {get('derived_prediction'):,} | {get('both_delay_fields_comparable'):,} | {get('agreement'):,} | {get('disagreement'):,} |")
    candidatefile=out/"examples.json"
    publish(candidatefile,json_bytes({"examples":summary["examples"],"not_observed":summary["example_absences"]}))
    distributions="\n".join(f"| {k} | {d['n']:,} | {d['min']} | {d['max']} | {d['mean']} |" for k,d in sorted(summary["delay_distributions"].items()))
    tables="\n".join(f"| {k} | {i['rows']:,} | {i['bytes']:,} |" for k,i in m["tables"].items())
    availability="\n".join(f"| {k} | {v['stop_observations']:,} | {v.get('arrival_calculated_available',0):,} | {v.get('departure_calculated_available',0):,} |" for k,v in summary["delay_availability_by_version_count"].items())
    unmatched="\n".join(f"- `{v['trip_id']}`: {v['observations_by_type']} (separate observation grains)." for v in summary["most_common_unmatched_trip_ids"])
    versions="\n".join(f"- Outer `{x['archive_sha256']}`, metropolitan `{x['metro_sha256']}`; recorded provenance: `{x['provenance']}`." for x in m["versions"])
    text=f"""# Historical static schedule matching — Increment 22B

Generated {now.isoformat()}. Dataset `{m['dataset_id']}`; source `{m['source_dataset_id']}`.
Scope: {'full 24-hour dataset' if m['configuration']['sample_limit_per_observation_table'] is None else 'bounded stratified sample; not full coverage'}.
Algorithm `{m['algorithm']}`, schema {m['schema_version']}. Full inputs, settings, schemas,
checksums, counters, original-source lineage and decisions: `../../manifest.json`.
Methodology was recorded before full execution in `docs/historical_schedule_matching.md`.

## Reconciliation

| Observation type | Source rows | Output rows | Unique original identities |
| --- | ---: | ---: | ---: |
{counts}

Full outputs retain one row per original observation, including unsupported, unmatched and ambiguous cases.
Original columns are passed through without replacement. Candidate tables are normalized by evidence key;
no candidate cross-product is joined into the observation tables. SQLite's exact composite unique index
checks source identities, with an output identity digest checked after writing Parquet.

## Matching coverage

| Scope | Primary outcome | Count | Percentage of that observation type |
| --- | --- | ---: | ---: |
{primary}

Primary outcomes are mutually exclusive. Secondary reasons may overlap and are separately retained
under `summary.secondary_reasons_observation_weighted`. A compatible unique candidate is not an
independently verified historical timetable, nor proof of exhaustive archive coverage.
Unlisted primary categories have zero observations in this scope.

`coverage.json` provides primary counts by exact reported route, reported service
date, resolved service date, Melbourne capture hour and source schedule relationship,
separately for each observation table/feed. Each dimension reconciles to its table's
denominator; these overlapping views must not be added together. Stop relationships
are also grouped independently. Missing values remain null groups. Capture-hour
profiles do not claim to represent scheduled-departure-hour or unique-service counts.
Full per-route counts are also available in the matching manifest.

Unique reported trip IDs: **{summary['unique_trip_ids']:,}**. Evidence-specific trip-instance keys:
**{summary['trip_instance_keys']:,}**. Stop-resolution keys: **{summary['stop_resolution_keys']:,}**.
An ID with different primary outcomes across its instances/relationships is labelled mixed_outcomes;
individual member statuses remain in `trip_id_summary.parquet` and are not double-counted here.

| Unique trip-ID primary category | Count |
| --- | ---: |
{trip_ids}

| Evidence-specific trip-instance primary category | Count |
| --- | ---: |
{instances}

## Pilot corridors

Pilot route labels come from actual static route metadata, not an identifier conversion or name-based match.
Full processing still includes every reported route.

| Pilot | Observation type | Denominator | Primary outcomes |
| --- | --- | ---: | --- |
{pilot}

## Fact equivalence and predicted delay availability

Denominator for scheduled-event availability: {denominator:,} stop-update observations, including unsupported cases.
Arrival and departure are evaluated independently; a conflicting departure does not invalidate an agreed
arrival. Missing values in remaining candidates cannot be treated as complete agreement. Exact stop
evidence can narrow candidates, but rejected stop/version evidence and prior trip ambiguity remain.
Full trip equivalence covers route/direction and the ordered stop/time/pickup/drop-off pattern; per-stop
and per-event decisions expose their narrower fact scope. Version-specific service IDs and route labels
remain candidate metadata, not assumed invariant facts.

| Event | Agreed scheduled time | Conflicting/missing candidate facts | Calculated predicted delta | Derived prediction from explicit delay | Comparable absolute+reported delay | Equal | Different |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(factrows)}

Only comparable independently reported absolute-time and delay pairs enter the agreement denominator.
Deriving an event from its explicit delay does not manufacture independent agreement. Absolute time
takes precedence; discrepancies preserve both source values. No version is selected by closer agreement.
SKIPPED/NO_DATA/UNSCHEDULED stops, entity deletions and non-SCHEDULED trip relationships cannot produce
calculated event delays. Their source timing/status fields are retained. A missing explicit delay is not zero.

| Distribution, seconds | N | Minimum | Maximum | Mean |
| --- | ---: | ---: | ---: | ---: |
{distributions}

| Eligible-version grouping | Stop observations | Arrival delta available | Departure delta available |
| --- | ---: | ---: | ---: |
{availability}

Most common exactly unmatched trip identifiers, without transformations:

{unmatched or 'None observed in this scope.'}

Detailed fixed-bin distributions are in the manifest: bins have successive open lower/inclusive upper
bounds, with explicit negative, zero, positive and extreme ranges. Values beyond ±7,200 seconds are
flagged for review, not discarded. These are differences against compatible archived scheduled facts,
not verified actual delays or observed station events. See examples for exact stop/date/start/version
evidence. Large differences do not by themselves prove a provider defect; archived-version identity,
service semantics and source timing remain relevant. No circular delay-based matching is performed.
Where stored candidates agree on the baseline, a discrepancy cannot be resolved by choosing between
those stored versions. An unarchived historical version or different provider semantics remains possible;
neither cause is asserted without evidence.

## Timetable provenance and temporal eligibility

{versions}

Provider publication times remain unknown. Archive ingestion, source retrieval and earlier checksum-linked
local provenance are distinct. Candidate availability is checked against each capture even when the
matching key is reused. Future retrieval is not a reason to discard a compatible historical schedule;
it is explicit retrospective information. The configured collector static reference is not provider-version proof.
All rows remain `historical_version_verified=false` and `point_in_time_validated=false`.
Future ML features need a separately validated as-of availability policy and source-only history.

## Real lineage examples

`examples.json` contains original observation identity/times/fields, matching decisions, all examined
trip candidates and relevant stop candidate facts. Available categories: {', '.join(sorted(summary['examples'])) or 'none'}.
Requested examples not observed in this scope: {', '.join(summary['example_absences']) or 'none'}.
An absent real example is not replaced with a fictional historical record; synthetic regression tests
cover those edge cases. Every example can be followed through capture_index to the original manifest
and content-addressed raw payload, and through candidate archive checksums to static rows.

## Output tables and measured resource use

| Typed Parquet table | Rows | Bytes |
| --- | ---: | ---: |
{tables}

Total Parquet bytes: **{m['total_parquet_bytes']:,}**. Exact identity-validation SQLite proof:
{m['identity_validation']['bytes']:,} bytes. Matching/serialization elapsed time before independent
post-write verification: **{m['elapsed_seconds']:.2f} seconds**. Process peak memory: `{m['peak_process_memory']}`.
Runtime environment: `{m['configuration']['runtime']}`. This is actual local execution, not a Linux
or cloud performance claim. Input schemas/data were reused; no full protobuf normalization was repeated.
No new dependencies: PyArrow, SQLite and the existing timezone/GTFS helpers suffice.

## Next analytical increment

22C can build scheduled-service summaries, reported prediction trajectories and data-quality views.
Use agreed scheduled facts per event, retaining candidate IDs/statuses and original reports. Require
review of special relationships, stale GPS reports, out-of-range bearings and extreme discrepancies;
do not permanently drop these records from the intermediate layer. Static route/direction/station
attributes must stay distinguished from reported source fields. Direction absent from realtime can
only be a qualified, agreed static attribute, not a source observation.

Do not combine vehicles and Trip Updates by nearby capture timestamps. Future combined histories need
exact trip/service-date/start-time/route keys, vehicle reassignment handling and as-of status evidence.
No GPS map matching, speed estimation, occupancy inference, actual arrival label, training target,
model training or complete Silver/Gold pipeline is implemented. Bronze, decoded Parquet, static
archives, private learning materials, passenger app and active AWS collection remain unchanged.
"""
    publish(out/"REPORT.md",text.encode())
    headline="\n".join(f"- {table}: {r['output_rows']:,} rows, identities reconciled." for table,r in m["reconciliation"].items())
    short=f"""Increment 22B completed {'full offline 24-hour matching' if m['configuration']['sample_limit_per_observation_table'] is None else 'a bounded offline sample'}.
{headline}
Compared both archived timetables using exact identifiers, calendars, GTFS service dates/start times and stop occurrences.
Preserved unknown/ambiguous/special cases; independent arrival/departure agreement allows fact-level baselines.
Primary outcomes: {summary['primary_outcomes']}.
Calculated predicted deltas do not establish actual train delays. Historical version identity and point-in-time ML safety remain unverified.
No AWS/live requests, original-data changes, passenger changes, staging, commits or pushes occurred.
"""
    publish(out/"SHAREABLE_SUMMARY.md",short.encode())
    publish(out/"report.json",json_bytes({"matching_manifest_sha256":file_hash(directory/"manifest.json"),
        "verification":v,"summary":summary,"coverage":profiles,"generated_utc":now}))
    publish(out/"CHECKSUMS.json",json_bytes({p.name:file_hash(p) for p in out.iterdir() if p.is_file()}))
    return {"report":str(out/"REPORT.md"),"summary":str(out/"SHAREABLE_SUMMARY.md"),"examples":str(candidatefile)}
