"""End-to-end tiny synthetic Parquet/ZIP matching; never contact AWS or providers."""
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import socket
import zipfile

import pyarrow.parquet as pq
import pytest

from data_collection.historical import HistoricalError, S3Reader
from data_collection.historical_decode import decode
from data_collection.historical_parquet import export
from data_collection.schedule_matching import annotate_trip, run, validate_inputs, verify
from data_collection.schedule_match import Matcher
from data_collection.static_archive import StaticArchive
from test_historical_bronze import make_audit, local_dataset
from test_schedule_match import version, key


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args,**kwargs):pytest.fail("Historical matching must not contact AWS or live providers")
    monkeypatch.setattr(socket,"create_connection",forbidden)
    monkeypatch.setattr(S3Reader,"_run",forbidden)


def timetable(tag):
    files={
        "agency.txt":"agency_name,agency_timezone\nSynthetic,Australia/Melbourne\n",
        "routes.txt":"route_id,route_short_name,route_type\nsynthetic-belgrave,Belgrave,400\nsynthetic-lilydale,Lilydale,400\n",
        "trips.txt":"route_id,service_id,trip_id,direction_id\nsynthetic-belgrave,service,synthetic-trip-1,0\n",
        "stops.txt":"stop_id,stop_name\nboard,Board\nsynthetic-stop-1,Destination\nskip,Skip\n",
        "stop_times.txt":"trip_id,arrival_time,departure_time,stop_id,stop_sequence\nsynthetic-trip-1,25:00:00,25:00:00,board,1\nsynthetic-trip-1,25:02:00,25:02:00,synthetic-stop-1,4\nsynthetic-trip-1,25:05:00,25:05:00,skip,9\n",
        "calendar.txt":"service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nservice,1,1,1,1,1,1,1,20261130,20261210\n",
        "feed_info.txt":f"feed_publisher_name,feed_version\nSynthetic,{tag}\n"}
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as z:
        for name,body in files.items():z.writestr(name,body)
    return stream.getvalue()


@pytest.fixture
def inputs(tmp_path):
    source=make_audit(tmp_path/"audit")
    _,bronze=local_dataset(source,tmp_path)
    decoded=decode(bronze)
    parquet=Path(export(decoded["database"])["directory"])
    static=tmp_path/"static"
    store=StaticArchive(static,clock=lambda:datetime(2026,12,5,tzinfo=timezone.utc))
    for tag in ("a","b"):
        path=tmp_path/(tag+".zip");path.write_bytes(timetable(tag));assert store.preserve(path)["usable"]
    return bronze,static,parquet,tmp_path/"matching"


def test_full_matching_preserves_every_observation_and_original_column(inputs):
    bronze,static,source,root=inputs
    r=run(bronze,static,source,root,batch_size=2)
    out=Path(r["directory"])
    assert r["rows"]=={"trip_observations":3,"stop_observations":6,"vehicle_observations":2}
    for name in r["rows"]:
        original=pq.read_table(source/(name+".parquet"))
        matched=pq.read_table(out/("matched_"+name+".parquet"))
        assert original.equals(matched.select(original.schema.names),check_metadata=False)
    stops=pq.read_table(out/"matched_stop_observations.parquet").to_pylist()
    skipped=[r for r in stops if r["stop_id"]=="skip"]
    assert len(skipped)==3 and all(r["departure_time"]==0 and r["departure_delay"]==0 for r in skipped)
    assert all(r["calculated_departure_delay_seconds"] is None and r["stop_match_status"]=="unsupported_schedule_relationship" for r in skipped)
    ordinary=[r for r in stops if r["stop_id"]=="synthetic-stop-1"]
    assert all(r["stop_match_status"]=="multiple_equivalent_matches" for r in ordinary)
    assert all(r["calculated_arrival_delay_seconds"]==0 and r["arrival_prediction_origin"]=="derived_from_explicit_delay" for r in ordinary)
    assert all(r["agreed_static_direction_id"]==0 and r["direction_id"] is None for r in stops)
    m=json.loads((out/"manifest.json").read_text())
    assert m["tables"]["stop_candidates"]["rows"]<m["tables"]["matched_stop_observations"]["rows"]*2
    assert verify(out)["integrity"]=="verified"


def test_repeated_processing_reuses_validated_output(inputs):
    a,b,c,d=inputs
    first=run(a,b,c,d,batch_size=2)
    second=run(a,b,c,d,batch_size=2)
    assert second["reused"] and first["directory"]==second["directory"]


def test_bounded_sample_has_separate_identity_and_preserves_limits(inputs):
    a,b,c,d=inputs
    result=run(a,b,c,d,sample_limit=1,batch_size=2)
    assert all(n<=1 for n in result["rows"].values())
    assert json.loads((Path(result["directory"])/"manifest.json").read_text())["configuration"]["sample_limit_per_observation_table"]==1


def test_tampered_parquet_is_not_redecoded_or_silently_replaced(inputs):
    a,b,c,d=inputs
    target=c/"trip_observations.parquet";target.write_bytes(b"corrupt")
    with pytest.raises(HistoricalError,match="input_parquet_checksum"):validate_inputs(a,b,c)
    assert target.read_bytes()==b"corrupt" and not d.exists()


def test_changed_static_bytes_fail_before_matching(inputs):
    a,b,c,d=inputs
    target=next((b/"objects").glob("*/*.zip"));target.write_bytes(b"corrupt")
    with pytest.raises(Exception):validate_inputs(a,b,c)
    assert not d.exists()


def test_output_corruption_is_detected_without_overwriting(inputs):
    a,b,c,d=inputs
    result=run(a,b,c,d,batch_size=2)
    target=Path(result["directory"])/"matched_stop_observations.parquet";target.write_bytes(b"corrupt")
    with pytest.raises(HistoricalError,match="matching_output_checksum"):verify(result["directory"])
    with pytest.raises(HistoricalError,match="matching_output_checksum"):run(a,b,c,d,batch_size=2)
    assert target.read_bytes()==b"corrupt"


def test_duplicate_original_identity_is_rejected_not_join_multiplied(inputs):
    from data_collection.schedule_matching import observation_identity
    row={"capture_id":"a","entity_pk":1,"stop_index":2}
    captures={"a":{"_ordinal":0}}
    assert observation_identity(row,captures)==observation_identity(dict(row),captures)
    import sqlite3
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE seen(kind,entity,stop,capture,PRIMARY KEY(kind,entity,stop,capture))")
        values=(1,*observation_identity(row,captures)[1])
        db.execute("INSERT INTO seen VALUES(?,?,?,?)",values)
        with pytest.raises(sqlite3.IntegrityError):db.execute("INSERT INTO seen VALUES(?,?,?,?)",values)


def test_asof_annotations_vary_by_observation_even_when_candidates_are_cached():
    matcher=Matcher([version("a"),version("b")]);trip=matcher.resolve_trip(key())
    earlier=annotate_trip(trip,datetime(2026,12,3,tzinfo=timezone.utc))
    later=annotate_trip(trip,datetime(2026,12,6,tzinfo=timezone.utc))
    assert earlier["retrospective_candidate_present"] and not later["retrospective_candidate_present"]
    assert earlier["match_id"]==later["match_id"] and not earlier["point_in_time_validated"]


def test_missing_source_optionals_are_not_filled_from_static(inputs):
    a,b,c,d=inputs;r=run(a,b,c,d,batch_size=2)
    rows=pq.read_table(Path(r["directory"])/"matched_vehicle_observations.parquet").to_pylist()
    assert all(r["speed"] is None and r["current_stop_sequence"] is None and r["direction_id"] is None for r in rows)
    assert all(r["agreed_static_direction_id"]==0 for r in rows)


def test_full_pipeline_rejects_duplicate_source_rows_even_with_consistent_local_metadata(inputs):
    import pyarrow as pa
    import sqlite3
    from data_collection.deployment.static import file_hash
    a,b,c,d=inputs
    path=c/"trip_observations.parquet";data=pq.read_table(path)
    pq.write_table(pa.concat_tables([data.slice(0,1),data.slice(0,1),data.slice(2,1)]),path)
    manifest=json.loads((c/"manifest.json").read_text());manifest["tables"]["trip_observations"]["sha256"]=file_hash(path)
    manifest["tables"]["trip_observations"]["bytes"]=path.stat().st_size
    (c/"manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(sqlite3.IntegrityError):run(a,b,c,d,batch_size=2)
    assert not list(d.glob("match_*/manifest.json"))


def test_consensus_guard_rejects_a_single_schedule_value_not_supported_by_candidates(inputs):
    from data_collection.deployment.static import file_hash
    a,b,c,d=inputs;r=run(a,b,c,d,batch_size=2);out=Path(r["directory"])
    path=out/"stop_resolutions.parquet";data=pq.read_table(path);rows=data.to_pylist()
    from datetime import timedelta
    rows[0]["scheduled_arrival_utc"]+=timedelta(seconds=1)
    import pyarrow as pa
    pq.write_table(pa.Table.from_pylist(rows,schema=data.schema),path)
    m=json.loads((out/"manifest.json").read_text());m["tables"]["stop_resolutions"]["sha256"]=file_hash(path)
    m["tables"]["stop_resolutions"]["bytes"]=path.stat().st_size
    (out/"manifest.json").write_text(json.dumps(m))
    with pytest.raises(HistoricalError,match="unsupported_scheduled_fact_consensus"):verify(out)


def test_report_uses_real_examples_and_records_absent_categories(inputs):
    from data_collection.schedule_matching_report import report
    a,b,c,d=inputs;r=run(a,b,c,d,batch_size=2);result=report(r["directory"])
    assert Path(result["report"]).exists() and Path(result["summary"]).exists()
    examples=json.loads(Path(result["examples"]).read_text())
    assert "conflicting_scheduled_facts" in examples["not_observed"]
    assert "multiple_equivalent_matches" in examples["examples"]
    coverage=json.loads((Path(result["report"]).parent/"coverage.json").read_text())
    for name,profile in coverage.items():
        assert profile["observations"]==r["rows"][name]
        for grouped in profile["groups"].values():
            assert sum(row["observations"] for row in grouped)==r["rows"][name]
    assert coverage["vehicle_observations"]["source_feed"]=="vehicle_positions"
    assert coverage["stop_observations"]["source_feed"]=="trip_updates"


def test_report_grouping_keeps_nulls_and_uses_melbourne_capture_hour(tmp_path):
    import pyarrow as pa
    from data_collection.schedule_matching_report import coverage_profiles
    instant=datetime(2026,12,3,23,30,tzinfo=timezone.utc)
    for kind in ("trip","stop","vehicle"):
        status="stop_match_status" if kind=="stop" else "trip_match_status"
        row={"capture_id":"a","captured_at_utc":instant,"route_id":"synthetic",
             "service_date":None,"matched_service_date":None,"trip_relationship":None,
             status:"insufficient_identifiers"}
        if kind=="stop":row["stop_relationship"]=None
        pq.write_table(pa.Table.from_pylist([row]),tmp_path/("matched_"+kind+"_observations.parquet"))
    profiles=coverage_profiles(tmp_path)
    for profile in profiles.values():
        groups=profile["groups"]
        assert groups["service_date"][0]["value"] is None
        assert groups["trip_relationship"][0]["value"] is None
        assert groups["melbourne_capture_hour"][0]["value"]=="2026-12-04T10:00+1100"
