"""Small synthetic historical windows; no AWS, provider endpoints or secrets."""
import csv
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import socket
import sqlite3
from unittest.mock import Mock

import pytest
from google.transit import gtfs_realtime_pb2 as gtfs

from data_collection.cloud.bronze import S3BronzeStore, FEEDS, encoded, iso
from data_collection.decode import decode_message
from data_collection.deployment.static import file_hash
from data_collection.historical import (EVIDENCE, PLAN_INPUTS, HistoricalError, S3Reader,
    plan, raw_payload, read_json, retrieve, safe_path, validate_manifest, verify)
from data_collection.historical_decode import decode
from data_collection.historical_profile import profile
from data_collection.synthetic import REFERENCE_TIME, feed_bytes


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args,**kwargs):
        pytest.fail("Historical tests must not contact AWS or live feeds")
    monkeypatch.setattr(socket,"create_connection",forbidden)
    # Block the AWS boundary, not unrelated local platform probes used by Arrow.
    monkeypatch.setattr(S3Reader,"_run",forbidden)


def make_audit(root, *, change=None):
    root.mkdir()
    base=int(REFERENCE_TIME.timestamp())
    store=S3BronzeStore(Mock(),"synthetic-bucket")
    manifests={};listing=[];raw_listing={};receipts={};slot_rows=[];missing=[]
    for i in (-1,0,1,2,3):
        slot=base+i*30
        if i==2:
            missing.append({"slot":slot,"status":"busy_or_rate_limited","attempted_feeds":0,"rate_predicate_not_yet_satisfied":True})
            slot_rows.append({"slot":slot,"slot_utc":iso(REFERENCE_TIME+timedelta(seconds=i*30)),"worker_status":"busy_or_rate_limited",
                              "accepted_claim":"False","http_attempts":0,"durable_manifests":0})
            continue
        for feed in FEEDS:
            payload=feed_bytes(feed)
            if feed=="trip_updates":
                message=decode_message(payload)
                message.entity[0].trip_update.stop_time_update[0].arrival.delay=0
                skipped=message.entity[0].trip_update.stop_time_update.add(stop_id="skip",stop_sequence=9)
                skipped.schedule_relationship=gtfs.TripUpdate.StopTimeUpdate.SKIPPED
                skipped.departure.time=0
                skipped.departure.delay=0
                if change: change(message,feed,i)
                payload=message.SerializeToString()
            elif change:
                message=decode_message(payload);change(message,feed,i);payload=message.SerializeToString()
            started=REFERENCE_TIME+timedelta(seconds=i*30+(40 if i==3 else 1))
            failed=i==3 and feed=="vehicle_positions"
            m,body=store.prepare(slot=slot,feed=feed,started=started,captured=None if failed else started+timedelta(seconds=1),
                static_reference={"static_feed_id":"synthetic"},payload=None if failed else payload,
                error="provider_error" if failed else None,attempts=1,http_status=502 if failed else 200)
            key=m["manifest_key"];manifests[key]=m
            path=root/"manifests"/(m["capture_id"]+".json");path.parent.mkdir(exist_ok=True);path.write_bytes(encoded(m))
            listing.append({"Key":key,"Size":path.stat().st_size,"ETag":'"synthetic"'})
            if body is not None:
                path=root/"raw"/feed/(m["payload_sha256"]+".pb.gz");path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(body)
                raw_listing[m["raw_key"]]={"Key":m["raw_key"],"Size":len(body),"ETag":'"synthetic"'}
            if i>=0:
                receipts[f"slot#{slot}#{feed}"]={"receipt":{"S":json.dumps(m)}}
        if i>=0:
            slot_rows.append({"slot":slot,"slot_utc":iso(REFERENCE_TIME+timedelta(seconds=i*30)),"worker_status":"partial",
                              "accepted_claim":"True","http_attempts":2,"durable_manifests":2})
    selected=[m for m in manifests.values() if int(__import__('datetime').datetime.fromisoformat(m['slot_utc'].replace('Z','+00:00')).timestamp())>=base]
    keys={m["raw_key"] for m in selected if m["raw_key"]}
    from collections import Counter
    per_feed={}
    for feed in FEEDS:
        ms=[m for m in selected if m['feed_name']==feed]
        per_feed[feed]={"capture_status":dict(Counter(m['status'] for m in ms)),"decode_outcome":dict(Counter(m['decode_outcome'] for m in ms)),
                        "http_status":dict(Counter(str(m['http_status']) for m in ms)),
                        "quality_field_totals":{"expected_entities":sum((m.get('quality') or {}).get('expected_entities',0) for m in ms)}}
    audit={"expected_slots":4,"paired_slots":3,"durable_manifests":6,"exact_http_attempts":6,"known_http_attempts":6,
        "distinct_referenced_raw_snapshots":len(keys),"compressed_raw_bytes_unique":sum(raw_listing[k]['Size'] for k in keys),
        "manifest_storage_bytes":sum(len(encoded(m)) for m in selected),"unresolved_reads":0,
        "uncertain_receipts":[],"receipt_manifest_mismatches":[],"boundary_findings":[],"missing_raw_keys":[],"per_feed":per_feed}
    files={"bound-window.json":{"plan":{"start_utc":iso(REFERENCE_TIME),"end_utc":iso(REFERENCE_TIME+timedelta(seconds=119)),
        "last_possible_fresh_delivery_utc":iso(REFERENCE_TIME+timedelta(seconds=199)),"max_unique_slots":4}},
        "capture-audit.json":audit,"all-manifests.json":manifests,"capture-listing.json":listing,
        "raw-listing.json":list(raw_listing.values()),"dynamodb-items.json":receipts,
        "missing-slot-reconciliation.json":missing,"source-quality.json":{}}
    for name,value in files.items(): (root/name).write_bytes(encoded(value))
    with (root/'slot-reconciliation.csv').open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(slot_rows[0]));writer.writeheader();writer.writerows(slot_rows)
    (root/'EVIDENCE_SHA256.json').write_bytes(encoded({name:file_hash(root/name) for name in PLAN_INPUTS}))
    return root


@pytest.fixture
def source(tmp_path):
    return make_audit(tmp_path/'audit')


def local_dataset(source,tmp_path):
    p=plan(source)
    return p,Path(retrieve(p,tmp_path/'datasets')['dataset'])


def test_exact_slot_selection_includes_inflight_and_excludes_other_windows(source):
    p=plan(source)
    assert p['expected']['slots']==4 and p['expected']['manifests']==6
    assert p['excluded_manifests']==2
    assert p['expected']['rate_gate_rejections']==1
    assert p['expected']['raw_references']==5
    assert p['expected']['raw_objects']==2


@pytest.mark.parametrize('mutation',['slot','capture','identity','raw','attempts'])
def test_manifest_window_and_identity_guardrails(source,mutation):
    p=plan(source)
    item=next(x for x in p['objects'] if x['kind']=='manifest')
    m=read_json(source/item['source_path'])
    if mutation=='slot':m['slot_utc']='2026-12-02T00:00:00Z'
    if mutation=='capture':m['captured_at_utc']='2026-12-02T00:00:00Z'
    if mutation=='identity':m['capture_id']='a'*64
    if mutation=='raw':m['raw_key']='bronze/raw/../unsafe'
    if mutation=='attempts':m['http_attempts']=2
    with pytest.raises(HistoricalError): validate_manifest(item['key'],m,p['window'])


def test_changed_protected_audit_fails_closed(source):
    (source/'capture-audit.json').write_text('{}')
    with pytest.raises(HistoricalError,match='audit_integrity'):plan(source)


def test_local_reuse_is_byte_exact_idempotent_and_offline(source,tmp_path):
    p,d=local_dataset(source,tmp_path)
    original=(d/'inventory.json').read_bytes()
    first_hashes={x['key']:file_hash(d/'bronze'/x['key']) for x in p['objects']}
    result=retrieve(p,tmp_path/'datasets')
    assert result['downloaded']==0 and result['copied']==0 and result['reused']==8
    assert (d/'inventory.json').read_bytes()==original
    assert verify(d)['integrity']=='verified'
    assert all(file_hash(d/'bronze'/k)==v for k,v in first_hashes.items())


def test_missing_objects_use_only_bounded_mock_reader_and_deduplicate(source,tmp_path):
    p=plan(source);bodies={x['key']:(source/x['source_path']).read_bytes() for x in p['objects']}
    for x in p['objects']:(source/x['source_path']).unlink()
    reader=Mock();reader.get.side_effect=lambda item:(bodies[item['key']],{'version_id':'synthetic-version','etag':'synthetic'})
    r=retrieve(p,tmp_path/'datasets',reader=reader)
    assert reader.get.call_count==8 and r['downloaded']==8
    assert all(x['version_id']=='synthetic-version' for x in read_json(Path(r['dataset'])/'inventory.json')['objects'])


def test_missing_local_object_does_not_fall_back_to_aws(source,tmp_path):
    p=plan(source);(source/p['objects'][0]['source_path']).unlink()
    with pytest.raises(HistoricalError,match='explicit_s3'):retrieve(p,tmp_path/'datasets')


def test_interrupted_retrieval_can_resume_without_overwriting_verified_objects(source,tmp_path):
    p=plan(source);victim=source/p['objects'][-1]['source_path'];body=victim.read_bytes();victim.unlink()
    with pytest.raises(HistoricalError):retrieve(p,tmp_path/'datasets')
    victim.write_bytes(body)
    r=retrieve(p,tmp_path/'datasets')
    assert r['reused']>0 and verify(r['dataset'])['integrity']=='verified'


@pytest.mark.parametrize('kind',['raw','manifest','evidence'])
def test_corrupt_local_objects_are_detected_and_not_repaired(source,tmp_path,kind):
    p,d=local_dataset(source,tmp_path)
    target=d/'evidence/source-quality.json' if kind=='evidence' else d/'bronze'/next(x['key'] for x in p['objects'] if x['kind']==kind)
    target.write_bytes(b'corrupt')
    with pytest.raises((HistoricalError,ValueError)):verify(d)
    assert target.read_bytes()==b'corrupt'


@pytest.mark.parametrize('key',['../x','/absolute','C:/x','a\\b','a//b'])
def test_object_paths_are_portable_and_cannot_escape(tmp_path,key):
    with pytest.raises(HistoricalError):safe_path(tmp_path,key)


def test_offline_decoder_retains_statuses_presence_and_capture_observation_history(source,tmp_path):
    _,d=local_dataset(source,tmp_path)
    r=decode(d)
    assert r['counts']['slots']==4 and r['counts']['captures']==6
    assert r['counts']['payloads']==2
    assert r['counts']['trip_updates']==1 and r['counts']['trip_observations']==3
    assert r['counts']['stop_time_updates']==2 and r['counts']['stop_observations']==6
    assert r['counts']['vehicle_observations']==2
    with sqlite3.connect(r['database']) as c:
        assert c.execute("SELECT COUNT(*) FROM captures WHERE http_status=502 AND raw_key IS NULL").fetchone()[0]==1
        assert c.execute("SELECT COUNT(*) FROM captures WHERE status='partial'").fetchone()[0]==3
        assert c.execute("SELECT arrival_delay,departure_delay FROM stop_time_updates WHERE stop_id='synthetic-stop-1'").fetchone()==(0,30)
        assert c.execute("SELECT occupancy_status,occupancy_percentage,speed,current_status FROM vehicle_positions").fetchone()==(None,None,None,None)
        assert c.execute("SELECT stop_relationship,departure_time,departure_delay,event_evidence FROM stop_time_updates WHERE stop_id='skip'").fetchone()==('SKIPPED',0,0,'prediction_or_status_only')
        assert c.execute("SELECT COUNT(DISTINCT captured_at_utc) FROM trip_observations").fetchone()[0]==3
        assert c.execute("SELECT service_date,start_time FROM trip_updates").fetchone()==('2026-11-30','25:00:00')
        assert c.execute("SELECT http_attempts FROM slots WHERE worker_status='busy_or_rate_limited'").fetchone()[0]==0
    assert decode(d)['reused'] is True


def test_explicit_zero_and_enum_presence_do_not_collapse_into_absence(tmp_path):
    def change(m,feed,i):
        if feed=='vehicle_positions':
            v=m.entity[0].vehicle
            v.occupancy_status=0;v.occupancy_percentage=0;v.position.latitude=0;v.position.longitude=0;v.position.speed=0
            v.current_status=0;v.congestion_level=0
        else:
            m.entity[0].trip_update.trip.schedule_relationship=gtfs.TripDescriptor.CANCELED
    source=make_audit(tmp_path/'audit',change=change)
    _,d=local_dataset(source,tmp_path);r=decode(d)
    with sqlite3.connect(r['database']) as c:
        assert c.execute('SELECT speed,occupancy_percentage,occupancy_status,current_status,congestion_level FROM vehicle_positions').fetchone()==(0.0,0,'EMPTY','INCOMING_AT','UNKNOWN_CONGESTION_LEVEL')
        assert c.execute('SELECT trip_relationship FROM trip_updates').fetchone()[0]=='CANCELED'


def test_profile_is_readonly_and_counts_repeated_observations(source,tmp_path):
    _,d=local_dataset(source,tmp_path);r=decode(d)
    before=file_hash(r['database'])
    result=read_json(profile(r['database'])['profile'])
    assert file_hash(r['database'])==before
    assert result['feeds']['vehicle_positions']['http_status']=={'200':2,'502':1}
    assert result['vehicles']['repeated_identical_measurements']==1
    assert result['predictions']['identical_reobservations']==2
    assert result['predictions']['skipped_stop_updates_excluded_from_prediction_comparison']==3
    assert result['availability']['vehicle_observations']['present']['occupancy_status']==0


def test_original_missing_and_corrupt_payload_checksums_are_not_ignored(source):
    p=plan(source);r=next(i for i in p['objects'] if i['kind']=='raw')
    body=(source/r['source_path']).read_bytes()
    with pytest.raises(HistoricalError):raw_payload(body[:-1],r)
    with pytest.raises(HistoricalError,match='payload_checksum'):raw_payload(body,{**r,'payload_sha256':'0'*64})


def test_s3_reader_denies_root_and_never_uses_write_apis(monkeypatch):
    monkeypatch.setattr(S3Reader,'_run',lambda *args:{'Arn':'arn:aws:iam::000000000000:root'})
    with pytest.raises(HistoricalError,match='non_root'):S3Reader('synthetic','synthetic-bucket')


def test_s3_reader_pins_only_reviewed_key_version_and_etag(monkeypatch):
    calls=[]
    def command(self,*args):
        calls.append(args)
        if args[0]=='sts':return {'Arn':'arn:aws:iam::000000000000:user/synthetic'}
        if args[1]=='head-object':return {'ContentLength':3,'VersionId':'v1','ETag':'"etag"'}
        assert args[:2]==('s3api','get-object')
        Path(args[-1]).write_bytes(b'abc')
        return {'VersionId':'v1','ETag':'"etag"'}
    monkeypatch.setattr(S3Reader,'_run',command)
    r=S3Reader('synthetic','synthetic-bucket')
    body,metadata=r.get({'key':'bronze/raw/approved.pb.gz','bytes':3,'etag':'"etag"','version_id':None})
    assert body==b'abc' and metadata['version_id']=='v1'
    assert len(calls)==3 and '--version-id' in calls[-1] and 'v1' in calls[-1]
    assert calls[-1][calls[-1].index('--key')+1]=='bronze/raw/approved.pb.gz'


def test_empty_event_presence_differs_from_absent_fields(tmp_path):
    def change(m,feed,i):
        if feed=='trip_updates':
            stop=m.entity[0].trip_update.stop_time_update[0]
            stop.ClearField('arrival');stop.arrival.SetInParent();stop.ClearField('departure')
    source=make_audit(tmp_path/'audit',change=change)
    _,d=local_dataset(source,tmp_path);r=decode(d)
    with sqlite3.connect(r['database']) as c:
        assert c.execute("SELECT arrival_present,departure_present,arrival_delay,departure_delay FROM stop_time_updates WHERE stop_id='synthetic-stop-1'").fetchone()==(1,0,None,None)


def test_prediction_revisions_keep_capture_order_and_trip_identity(tmp_path):
    def change(m,feed,i):
        if feed=='trip_updates' and i==1:m.entity[0].trip_update.stop_time_update[0].departure.delay=120
    source=make_audit(tmp_path/'audit',change=change)
    _,d=local_dataset(source,tmp_path);r=decode(d)
    result=read_json(profile(r['database'])['profile'])
    assert result['predictions']['revised_stop_updates']==2
    assert result['predictions']['reported_delay_revision_seconds_histogram']=={'-90':1,'0':2,'90':1}


def test_reconciliation_discrepancy_never_publishes_completed_decoder(source,tmp_path):
    p,d=local_dataset(source,tmp_path)
    # Exercise the strict comparison directly; do not corrupt Bronze evidence.
    from data_collection.historical_decode import reconcile
    r=decode(d)
    with sqlite3.connect(r['database']) as c:
        with pytest.raises(HistoricalError,match='decoded_reconciliation_slots'):
            reconcile(c,{**p['expected'],'slots':99})


def test_cli_model_free_retrieval_requires_explicit_s3_flag(source,tmp_path,monkeypatch):
    import data_collection.historical as h
    p=plan(source);path=tmp_path/'plan.json';path.write_bytes(encoded(p))
    monkeypatch.setattr(h,'ROOT',tmp_path)
    with pytest.raises(SystemExit):
        h.main(['--root',str(tmp_path/'data_collection/local_data/history'),'retrieve','--plan',str(path),'--profile','synthetic'])


def test_parquet_preserves_timestamps_nullable_zero_and_observation_rows(source,tmp_path):
    import pyarrow.parquet as pq
    from data_collection.historical_parquet import export
    _,d=local_dataset(source,tmp_path);r=decode(d)
    result=export(r['database'],batch_size=2)
    path=Path(result['directory'])
    stops=pq.read_table(path/'stop_observations.parquet')
    assert stops.num_rows==6 and str(stops.schema.field('captured_at_utc').type)=='timestamp[us, tz=UTC]'
    assert stops.schema.field('arrival_delay').nullable
    rows=stops.to_pylist()
    assert [v['arrival_delay'] for v in rows if v['stop_id']=='synthetic-stop-1']==[0,0,0]
    vehicles=pq.read_table(path/'vehicle_observations.parquet').to_pylist()
    assert len(vehicles)==2 and all(v['speed'] is None and v['occupancy_status'] is None for v in vehicles)
    assert export(r['database'])['reused'] is True


def test_parquet_corruption_is_detected_without_overwrite(source,tmp_path):
    from data_collection.historical_parquet import export
    _,d=local_dataset(source,tmp_path);r=decode(d)
    result=export(r['database'])
    path=Path(result['directory'])/'captures.parquet';path.write_bytes(b'corrupt')
    with pytest.raises(HistoricalError,match='parquet_content_changed'):export(r['database'])
    assert path.read_bytes()==b'corrupt'


def test_unplanned_local_objects_stop_reuse_and_remain_preserved(source,tmp_path):
    p,d=local_dataset(source,tmp_path)
    extra=d/'bronze/bronze/raw/unrelated.pb.gz';extra.parent.mkdir(parents=True,exist_ok=True);extra.write_bytes(b'unrelated')
    with pytest.raises(HistoricalError,match='unexpected'):verify(d)
    with pytest.raises(HistoricalError,match='unexpected'):retrieve(p,tmp_path/'datasets')
    assert extra.read_bytes()==b'unrelated'
