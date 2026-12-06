"""Offline Silver tests: reuse 22A/22B fixtures; never operate AWS or live feeds."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from data_collection.deployment.static import file_hash
from data_collection.historical import HistoricalError, S3Reader
from data_collection.schedule_matching import run
from data_collection.silver import (SilverDataset, STOP, T, MEASUREMENT_FIELDS,
    measurement_identity, observation_id, prediction_revisions)
from data_collection.silver_build import build, verify, summarize, report
from test_schedule_matching_pipeline import inputs

NOW = datetime(2026,12,3,13,tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs): pytest.fail("Silver must not contact AWS or a network API")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(S3Reader, "_run", forbidden)


@pytest.fixture
def silver(inputs, tmp_path):
    a,b,c,d = inputs
    matching = Path(run(a,b,c,d,batch_size=2)["directory"])
    result = build(matching, tmp_path / "silver")
    return matching, Path(result["directory"]), SilverDataset(result["directory"])


def test_full_tiny_build_preserves_source_columns_and_logical_row_grains(silver):
    matching, out, data = silver
    mapping = {"trip_observations":"matched_trip_observations", "stop_prediction_history":"matched_stop_observations",
               "vehicle_observations":"matched_vehicle_observations"}
    for view, original in mapping.items():
        source = pq.read_table(matching/(original+".parquet"))
        actual = data.read(view, columns=source.schema.names, batch_size=2)
        assert source.equals(actual, check_metadata=False)
        ids = data.read(view, columns=["observation_id"])["observation_id"].to_pylist()
        assert len(ids) == len(set(ids)) == len(source)
    assert verify(out)["integrity"] == "verified"
    m = json.loads((out/"manifest.json").read_text())
    assert m["reconciliation"]["stop_prediction_history"]["arrival_calculated_available"] == 3
    assert m["reconciliation"]["stop_prediction_history"]["arrival_eligible"] == 3
    assert not m["historical_version_verified"] and not m["point_in_time_validated"]
    # No copied million-row observation/prediction tables.
    assert not any(x.name.startswith("matched_") for x in out.glob("*.parquet"))


def test_service_links_merge_only_agreed_instances_and_keep_stop_occurrences(silver):
    _, _, data = silver
    services = data.read("scheduled_services").to_pylist()
    assert len(services) == 1  # Explicit TU and default-SCHEDULED VP associate with identical schedule facts.
    service = services[0]
    stops = data.read("scheduled_stops").to_pylist()
    assert len(stops) == 3 and len({x["stop_occurrence_id"] for x in stops}) == 3
    assert service["timetable_version_ambiguous"] and len(service["candidate_archives"]) == 2
    assert service["scheduled_start_utc"] == service["scheduled_start_local"]
    assert service["scheduled_start_local"].utcoffset() == timedelta(hours=11)
    assert service["scheduled_start_local"].date() == service["service_date"] + timedelta(days=1)
    assert all(x["station_group_id"] == x["stop_id"] for x in stops) # No parent supplied; no invented station merge.
    rows = data.read("stop_prediction_history", columns=["arrival_time", "arrival_delay", "trip_update_timestamp_utc", "stop_occurrence_id"])
    assert rows["trip_update_timestamp_utc"].null_count == len(rows)
    assert 0 in rows["arrival_delay"].to_pylist() and None in rows["arrival_time"].to_pylist()


def test_filters_projection_censoring_and_original_measurement_age(silver):
    matching, _, data = silver
    services = data.read("scheduled_services").to_pylist(); sid = services[0]["service_instance_id"]
    selected = data.read("stop_prediction_history", service_instance_id=sid,
        eligibility="arrival_delay", columns=["service_instance_id","calculated_arrival_delay_seconds","capture_local_hour"])
    assert len(selected) == 3 and selected["calculated_arrival_delay_seconds"].to_pylist() == [0,0,0]
    assert len(data.read("trip_observations", service_instance_id="does-not-exist")) == 0
    assert len(data.read("stop_prediction_history", columns=["observation_id"], limit=1)) == 1
    assert data.read("stop_prediction_history", columns=["observation_id"], limit=0).schema.field(0).type == pa.string()
    original = pq.read_table(matching/"matched_vehicle_observations.parquet", columns=["measurement_age_seconds"])
    assert data.read("vehicle_observations", columns=["measurement_age_seconds"]).equals(original, check_metadata=False)
    coverage = data.read("service_coverage").to_pylist()[0]
    assert coverage["retrospective_summary"]
    assert coverage["potential_right_censored"] == services[0]["potential_right_censored"]
    assert all(x["retrospective_summary"] for x in data.read("vehicle_measurements").to_pylist())
    with pytest.raises(HistoricalError, match="aware_query"): data.read("trip_observations", start=datetime(2026,12,3))


def test_idempotence_reports_and_input_lineage(silver, tmp_path):
    matching, out, data = silver
    original_hash = file_hash(out/"manifest.json")
    again = build(matching, out.parent)
    assert again["reused"] and Path(again["directory"]) == out
    assert file_hash(out/"manifest.json") == original_hash
    results = report(out)
    assert "retrospective" in Path(results["report"]).read_text()
    target = matching/"trip_instances.parquet"
    target.write_bytes(b"corrupt")
    with pytest.raises(HistoricalError, match="matching_input_checksum"): verify(out)


def test_output_corruption_fails_without_overwrite(silver):
    _, out, _ = silver
    target = out/"service_links.parquet"; target.write_bytes(b"changed")
    with pytest.raises(HistoricalError, match="silver_output_checksum"): verify(out)
    assert target.read_bytes() == b"changed"


@pytest.mark.parametrize("changed", ["capture_id", "entity_pk", "stop_index"])
def test_observation_identity_is_scoped_and_preserves_original_key(changed):
    r = {"capture_id":"a", "entity_pk":0, "stop_index":0}
    original = observation_id("day1","stop_prediction_history",r)
    assert original == observation_id("day1","stop_prediction_history",dict(r))
    assert original != observation_id("day2","stop_prediction_history",r)
    other = dict(r); other[changed] = "b" if changed == "capture_id" else 1
    assert observation_id("day1","stop_prediction_history",other) != original


def prediction(i, value, **changes):
    return {"observation_id":str(i), "capture_id":str(i), "service_instance_id":"s", "stop_occurrence_id":"stop-1",
        "captured_at_utc":NOW+timedelta(seconds=i*30+1), "slot_utc":NOW+timedelta(seconds=i*30),
        "arrival_effective_prediction_utc":NOW+timedelta(seconds=value) if value is not None else None,
        "eligible_arrival_delay":True, **changes}


def test_prediction_revisions_preserve_repeats_changes_missing_and_reappearance():
    rows = [prediction(0,0),prediction(1,0),prediction(2,60),prediction(3,None),prediction(4,90),prediction(6,90)]
    result = prediction_revisions(rows)
    assert [r["revision_status"] for r in result] == ["first_observed_prediction","repeated_prediction","changed_prediction",
        "missing_prediction","prediction_reappeared_after_gap","prediction_reappeared_after_gap"]
    assert [r["revision_delta_seconds"] for r in result] == [None,0,60,None,None,None]
    assert result[-1]["reporting_gap_before"] and len(result) == len(rows)
    assert all(r["summary_scope"].startswith("observed_query") for r in result)


def test_unavailable_or_conflicting_prediction_does_not_bridge_a_revision():
    result = prediction_revisions([prediction(0,30),prediction(1,60,eligible_arrival_delay=False),prediction(2,90)])
    assert result[1]["revision_status"] == "ineligible_prediction" and result[2]["revision_delta_seconds"] is None
    a = prediction(1,60); b = prediction(1,90,observation_id="other")
    result = prediction_revisions([prediction(0,30),a,b,prediction(2,90)])
    assert result[1]["revision_status"] == result[2]["revision_status"] == "ambiguous_same_capture"
    assert result[-1]["revision_delta_seconds"] is None


@pytest.mark.parametrize("changes", [{"service_instance_id":None},{"stop_occurrence_id":None},{"stop_occurrence_id":"stop-2"}])
def test_revisions_do_not_merge_unknown_or_repeated_stop_visits(changes):
    with pytest.raises(HistoricalError, match="revision_requires_resolved_identity"):
        prediction_revisions([prediction(0,0), prediction(1,60,**changes)])


@pytest.mark.parametrize("change", [{"vehicle_id":None},{"vehicle_timestamp_utc":None}])
def test_missing_measurement_identity_does_not_deduplicate(change):
    row = {"vehicle_id":"v", "vehicle_timestamp_utc":NOW, "latitude":-37, "longitude":145, **change}
    assert measurement_identity(row) == (None,None)


def test_measurement_identity_preserves_payload_conflicts_and_not_just_coordinates():
    r = {"vehicle_id":"v", "vehicle_timestamp_utc":NOW, "latitude":-37., "longitude":145., "bearing":0.}
    original = measurement_identity(r)
    assert original == measurement_identity({**r,"captured_at_utc":NOW+timedelta(seconds=30),"measurement_age_seconds":30})
    other = measurement_identity({**r,"bearing":20.})
    assert original[0] == other[0] and original[1] != other[1]
    assert measurement_identity({**r,"vehicle_timestamp_utc":NOW+timedelta(seconds=1)}) != original
    assert measurement_identity({**r,"bearing":None}) != original # NULL is not explicit zero.


def test_measurement_summary_counts_repetitions_and_keeps_conflicts():
    row = {"vehicle_id":"v", "vehicle_timestamp_utc":NOW, "latitude":-37., "longitude":145.,
           "capture_id":"c1","captured_at_utc":NOW,"service_instance_id":None,"match_id":"unresolved",
           "measurement_age_seconds":0.,"stale_measurement":0,"eligible_vehicle_measurement":True}
    observations = [row,{**row,"capture_id":"c2","captured_at_utc":NOW+timedelta(seconds=30),"measurement_age_seconds":30.},
                    {**row,"capture_id":"c3","longitude":145.1}]
    class Views:
        extreme_seconds = 7200
        def batches(self, view, columns):
            if view == "vehicle_observations": yield pa.Table.from_pylist([{c:r.get(c) for c in columns} for r in observations])
    coverage, records, totals = summarize(Views(), [])
    assert not coverage and len(records) == 2
    assert sorted(r["observation_count"] for r in records) == [1,2]
    assert all(r["conflicting_payloads"] and r["service_instance_id"] is None for r in records)
    assert totals["vehicle_observations"]["repeated_measurement_observations"] == 1
    assert max(r["max_measurement_age_seconds"] for r in records) == 30.


@pytest.mark.parametrize("value,discrepancy,conflict,allowed,expected", [
    (0,None,False,True,True),(-30,False,False,True,True),(60,False,False,True,True),
    (None,False,False,True,False),(7200,False,False,True,True),(7201,False,False,True,False),
    (-7201,False,False,True,False),(120,True,False,True,False),(0,False,True,True,False),
    (0,False,False,False,False),
])
def test_delay_eligibility_is_explicit_without_changing_raw_values(value,discrepancy,conflict,allowed,expected):
    table = pa.Table.from_pylist([{"match_can_calculate_delay":allowed,"stop_identity_conflict":False,
        "arrival_fact_conflict":conflict,"calculated_arrival_delay_seconds":value,"arrival_delay_discrepancy":discrepancy}],
        schema=pa.schema([("match_can_calculate_delay",pa.bool_()),("stop_identity_conflict",pa.bool_()),
            ("arrival_fact_conflict",pa.bool_()),("calculated_arrival_delay_seconds",pa.int64()),("arrival_delay_discrepancy",pa.bool_())]))
    data = SilverDataset.__new__(SilverDataset); data.extreme_seconds = 7200
    data.schema = lambda view: pa.schema([*table.schema,pa.field("eligible_arrival_delay",pa.bool_())])
    result = data._enrich("stop_prediction_history",table,["eligible_arrival_delay","calculated_arrival_delay_seconds"])
    assert result["eligible_arrival_delay"].to_pylist() == [expected]
    assert result["calculated_arrival_delay_seconds"].to_pylist() == [value]


def test_midnight_does_not_reset_prediction_identity_or_revision_state():
    a = prediction(0,60,captured_at_utc=datetime(2026,12,3,12,59,59,tzinfo=timezone.utc))
    b = prediction(1,120,captured_at_utc=datetime(2026,12,3,13,0,29,tzinfo=timezone.utc))
    result = prediction_revisions([b,a])
    assert result[1]["revision_status"] == "changed_prediction" and result[1]["revision_delta_seconds"] == 60


def test_ambiguous_or_special_match_keys_never_get_a_fabricated_service(silver, monkeypatch):
    from data_collection.silver_build import dimensions
    matching, _, _ = silver
    metadata = json.loads((matching/"manifest.json").read_text())
    original = pq.read_table
    for status in ["ambiguous_version","ambiguous_service_date","ambiguous_trip_instance","unmatched_trip","unsupported_schedule_relationship"]:
        def read(path, *args, **kwargs):
            data = original(path,*args,**kwargs)
            if Path(path).name == "trip_instances.parquet":
                rows = data.to_pylist()
                for row in rows: row["status"] = status
                return pa.Table.from_pylist(rows,schema=data.schema)
            return data
        monkeypatch.setattr(pq,"read_table",read)
        services, stops, links, stop_links = dimensions(matching,metadata)
        assert not services and not stops
        assert all(r["service_instance_id"] is None for r in links)
        assert all(r["stop_occurrence_id"] is None for r in stop_links)


def test_repeated_static_stop_visits_keep_distinct_occurrence_ids(inputs, tmp_path):
    import io,zipfile
    from data_collection.static_archive import StaticArchive
    from test_schedule_matching_pipeline import timetable
    a,b,c,d = inputs
    static = tmp_path/"repeated-static"; store = StaticArchive(static)
    for tag in ["a","b"]:
        old = zipfile.ZipFile(io.BytesIO(timetable(tag)))
        path = tmp_path/("repeat-"+tag+".zip")
        with zipfile.ZipFile(path,"w") as z:
            for name in old.namelist():
                body = old.read(name)
                if name == "stop_times.txt":body = body.replace(b",board,1",b",synthetic-stop-1,1")
                z.writestr(name,body)
        store.preserve(path)
    matching = Path(run(a,static,c,d)["directory"])
    result = build(matching,tmp_path/"repeated-silver")
    data = SilverDataset(result["directory"])
    repeated = [r for r in data.read("scheduled_stops").to_pylist() if r["stop_id"] == "synthetic-stop-1"]
    assert {r["stop_sequence"] for r in repeated} == {1,4}
    assert len({r["stop_occurrence_id"] for r in repeated}) == 2


@pytest.mark.parametrize("age,stale,lat,vehicle,expected", [
    (0,0,-37.,"v",True),(90,0,-37.,"v",True),(91,1,-37.,"v",False),
    (-1,0,-37.,"v",False),(None,None,-37.,"v",False),(0,0,91.,"v",False),
    (0,0,None,"v",False),(0,0,-37.,None,False),
])
def test_vehicle_eligibility_preserves_upstream_age_and_stale_flag(age,stale,lat,vehicle,expected):
    row = {"vehicle_id":vehicle,"vehicle_timestamp_utc":NOW,"latitude":lat,"longitude":145.,
           "measurement_age_seconds":age,"stale_measurement":stale}
    table = pa.Table.from_pylist([row],schema=pa.schema([("vehicle_id",pa.string()),("vehicle_timestamp_utc",T),
        ("latitude",pa.float64()),("longitude",pa.float64()),("measurement_age_seconds",pa.float64()),("stale_measurement",pa.int64())]))
    data = SilverDataset.__new__(SilverDataset)
    data.schema = lambda view: pa.schema([*table.schema,pa.field("eligible_vehicle_measurement",pa.bool_())])
    result = data._enrich("vehicle_observations",table,["measurement_age_seconds","stale_measurement","eligible_vehicle_measurement"])
    assert result["eligible_vehicle_measurement"].to_pylist() == [expected]
    assert result["measurement_age_seconds"].to_pylist() == [age]
    assert result["stale_measurement"].to_pylist() == [stale]


def test_analytical_durations_and_local_capture_fields_are_derived_not_rewritten(silver):
    _,_,data = silver
    result = data.read("stop_prediction_history", columns=["captured_at_utc","capture_local","capture_local_date",
        "capture_local_hour","capture_local_weekday","static_scheduled_arrival_utc","until_arrival_scheduled_seconds",
        "arrival_effective_prediction_utc","until_arrival_prediction_seconds","arrival_scheduled_time_passed_at_capture"])
    for row in result.to_pylist():
        assert row["capture_local"] == row["captured_at_utc"]
        assert row["capture_local_date"] == row["capture_local"].date()
        assert row["capture_local_weekday"] == row["capture_local"].weekday()
        baseline = row["static_scheduled_arrival_utc"]
        expected = (baseline-row["captured_at_utc"]).total_seconds() if baseline else None
        assert row["until_arrival_scheduled_seconds"] == expected
        assert row["arrival_scheduled_time_passed_at_capture"] == (expected <= 0 if expected is not None else None)


def test_reference_integrity_detects_invalid_service_link_even_with_updated_file_hash(silver):
    _,out,_ = silver
    target = out/"service_links.parquet"; table = pq.read_table(target); rows = table.to_pylist()
    rows[0]["service_instance_id"] = "fabricated"
    pq.write_table(pa.Table.from_pylist(rows,schema=table.schema),target)
    m = json.loads((out/"manifest.json").read_text());m["tables"]["service_links"].update(sha256=file_hash(target),bytes=target.stat().st_size)
    (out/"manifest.json").write_text(json.dumps(m))
    with pytest.raises(HistoricalError,match="silver_service_reference"):verify(out)


def test_walkthrough_is_valid_output_free_offline_python_source():
    import ast
    notebook = json.loads((Path(__file__).resolve().parents[1]/"notebooks/01_silver_data_walkthrough.ipynb").read_text(encoding="utf-8"))
    assert notebook["nbformat"] == 4
    ids = [cell["id"] for cell in notebook["cells"]]
    assert len(ids) == len(set(ids))
    count = 0
    for cell in notebook["cells"]:
        if cell["cell_type"] != "code":continue
        count += 1
        assert cell["outputs"] == [] and cell["execution_count"] is None
        tree = ast.parse("".join(cell["source"]))
        imports = [node for node in ast.walk(tree) if isinstance(node,(ast.Import,ast.ImportFrom))]
        names = [alias.name for node in imports if isinstance(node,ast.Import) for alias in node.names]
        names += [node.module for node in imports if isinstance(node,ast.ImportFrom)]
        assert not any(n.split(".")[0] in {"boto3","requests","httpx","openai","subprocess"} for n in names)
    assert count >= 8
