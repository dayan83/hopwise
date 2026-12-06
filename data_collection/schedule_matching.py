"""Versioned offline Parquet schedule matching; no AWS or live-feed entry points."""
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from importlib.metadata import version as distribution_version, PackageNotFoundError
from pathlib import Path
import sqlite3
import struct
import sys
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from data_collection.deployment.static import file_hash
from data_collection.historical import publish, read_json, require, verify as verify_bronze
from data_collection.schedule_match import Matcher, StaticVersion, TripKey, identity, event_difference
from data_collection.static_archive import DEFAULT_ROOT as STATIC_ROOT, StaticArchive

ROOT=Path(__file__).resolve().parents[1]
OUTPUT_ROOT=ROOT/"data_collection/local_data/schedule_matching"
BRONZE_ROOT=ROOT/"data_collection/local_data/historical_bronze/bronze_a9761fd412a6d959851c"
ALGORITHM="exact_candidates_fact_consensus_v1"
KINDS={"trip_observations":0,"stop_observations":1,"vehicle_observations":2}
KEY_FIELDS=["trip_id","route_id","start_date","service_date","start_time","direction_id","trip_relationship"]
TYPES={"s":pa.string(),"i":pa.int64(),"b":pa.bool_(),"t":pa.timestamp("us",tz="UTC"),
       "d":pa.date32(),"ls":pa.list_(pa.string()),"ld":pa.list_(pa.date32())}


def schema(spec):
    return pa.schema([pa.field(k,TYPES[v],nullable=True) for k,v in spec.items()])


TRIP_SCHEMA=schema({**{k:"s" for k in ("match_id","trip_id","route_id","start_date","reported_service_date","start_time",
    "reported_relationship","provenance_hash","status","service_date_basis","agreed_static_route_id")},
    "reported_direction_id":"i","entity_deleted":"b","reference_day":"d","resolved_service_date":"d",
    "candidate_service_dates":"ld","reasons":"ls","candidate_count":"i","unresolved_candidate_count":"i",
    "version_count":"i","agreed_static_direction_id":"i","route_fact_conflict":"b","direction_fact_conflict":"b",
    "historical_version_verified":"b","point_in_time_validated":"b"})
CANDIDATE_SCHEMA=schema({**{k:"s" for k in ("candidate_id","match_id","archive_sha256","metro_sha256","eligibility",
    "static_trip_id","static_route_id","static_service_id","static_route_name","static_route_long_name","static_trip_headsign","pattern_sha256")},"service_date":"d","reasons":"ls",
    "static_direction_id":"i","static_start_seconds":"i","template_offset_seconds":"i","local_available_utc":"t","first_archived_utc":"t",
    "source_retrieved_utc":"t","earlier_local_provenance_utc":"t","provider_published_utc":"t","historical_version_verified":"b"})
STOP_SCHEMA=schema({**{k:"s" for k in ("stop_match_id","match_id","reported_stop_id","reported_stop_relationship","status","static_stop_id")},
    "reported_stop_sequence":"i","static_stop_sequence":"i","reasons":"ls","candidate_count":"i","version_count":"i",
    "prior_trip_version_count":"i","scheduled_arrival_utc":"t","scheduled_departure_utc":"t","arrival_fact_conflict":"b",
    "departure_fact_conflict":"b","stop_identity_conflict":"b","stopping_policy_conflict":"b","can_calculate_delay":"b","historical_version_verified":"b"})
STOP_CANDIDATE_SCHEMA=schema({**{k:"s" for k in ("stop_match_id","candidate_id","archive_sha256","reason","static_stop_id",
    "arrival_gtfs","departure_gtfs","pickup_type","drop_off_type","static_stop_name","static_parent_station","static_platform_code")},"eligible_stop":"b","static_stop_sequence":"i",
    "scheduled_arrival_utc":"t","scheduled_departure_utc":"t"})
TRIP_ANNOTATIONS=schema({"match_id":"s","trip_match_status":"s","match_reasons":"ls","match_candidate_count":"i",
    "match_version_count":"i","matched_service_date":"d","agreed_static_route_id":"s","agreed_static_direction_id":"i",
    "all_candidates_locally_available_asof":"b","any_candidate_locally_available_asof":"b",
    "retrospective_candidate_present":"b","historical_version_verified":"b","point_in_time_validated":"b"})
STOP_ANNOTATIONS=schema({**{f.name:next(k for k,v in TYPES.items() if v==f.type) for f in TRIP_ANNOTATIONS},
    "stop_match_id":"s","stop_match_status":"s","stop_match_reasons":"ls","stop_candidate_count":"i","stop_version_count":"i",
    "agreed_static_stop_id":"s","agreed_static_stop_sequence":"i","static_scheduled_arrival_utc":"t","static_scheduled_departure_utc":"t",
    "arrival_fact_conflict":"b","departure_fact_conflict":"b","stop_identity_conflict":"b","match_can_calculate_delay":"b",
    **{event+suffix:kind for event in ("arrival","departure") for suffix,kind in (
        ("_effective_prediction_utc","t"),("_prediction_origin","s"),("_delay_difference_seconds","i"),("_delay_discrepancy","b"))},
    "calculated_arrival_delay_seconds":"i","calculated_departure_delay_seconds":"i"})


def plain(value):
    return json.loads(json.dumps(value,default=lambda v:v.isoformat() if isinstance(v,(date,datetime)) else str(v)))


def json_bytes(value):
    return json.dumps(plain(value),sort_keys=True,indent=2,allow_nan=False).encode()+b"\n"


def reference(path):
    path=Path(path).resolve()
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)


def referenced(value):
    p=Path(value)
    return p if p.is_absolute() else ROOT/p


def validate_inputs(bronze=BRONZE_ROOT,static_root=STATIC_ROOT,parquet=None):
    bronze=Path(bronze).resolve();store=StaticArchive(static_root)
    integrity=verify_bronze(bronze)
    choices=[Path(parquet)/"manifest.json"] if parquet else list((bronze/"decoded").glob("v1_*/parquet/v1_*/manifest.json"))
    require(len(choices)==1,"specify_unambiguous_source_parquet")
    path=choices[0];manifest=read_json(path);decoded=read_json(path.parents[2]/"decode.json")
    require(manifest["dataset_id"]==integrity["dataset_id"]==decoded["dataset_id"],"source_dataset_identity_mismatch")
    require(manifest["decoder_inventory_sha256"]==decoded["inventory_sha256"]==file_hash(bronze/"inventory.json"),"source_inventory_mismatch")
    require(manifest["database_sha256"]==decoded["database_sha256"],"decoded_lineage_mismatch")
    files={reference(p):file_hash(p) for p in (bronze/"plan.json",bronze/"inventory.json",path,path.parents[2]/"decode.json")}
    for name,item in manifest["tables"].items():
        p=path.parent/item["file"]
        require(p.name==item["file"] and file_hash(p)==item["sha256"] and p.stat().st_size==item["bytes"],"input_parquet_checksum_mismatch")
        require(pq.ParquetFile(p).metadata.num_rows==item["rows"]==decoded["counts"][name],"source_parquet_row_count")
        files[reference(p)]=item["sha256"]
    versions=[store.manifest(v["archive_sha256"]) for v in store.versions() if v["usable"]]
    require(len(versions)==2,"this_run_requires_two_reviewed_static_versions")
    for m in versions:
        store.verify(m.archive_sha256)
        for h in (m.archive_sha256,m.metro_sha256):files[reference(store.object_path(h))]=h
        p=store.root/"versions"/m.archive_sha256/"manifest.json";files[reference(p)]=file_hash(p)
    for p in (store.root/"observations").glob("*.json"):files[reference(p)]=file_hash(p)
    for o in store.observations():
        for h in o.evidence_sha256:files[reference(store.object_path(h,evidence=True))]=h
    info={"dataset_id":manifest["dataset_id"],"parquet_manifest":reference(path),"bronze":reference(bronze),
        "files":files,"counts":{k:manifest["tables"][k]["rows"] for k in KINDS},
        "static_archives":[m.archive_sha256 for m in versions],"static_metro_hashes":[m.metro_sha256 for m in versions],
        "source_window":read_json(bronze/"plan.json")["window"],"source_integrity":integrity}
    return info,store,versions,path.parent


def make_key(row,captures,deleted):
    capture=captures[row["capture_id"]]
    reported=row.get("start_date")
    at=row.get("captured_at_utc")
    local=at.astimezone(ZoneInfo("Australia/Melbourne")).date() if reported is None and at is not None else None
    d=row.get("service_date")
    is_deleted=row.get("is_deleted") if "is_deleted" in row else deleted.get(row["entity_pk"])
    return TripKey(row.get("trip_id"),row.get("route_id"),reported,d.isoformat() if d else None,
        row.get("start_time"),row.get("direction_id"),row.get("trip_relationship"),
        None if is_deleted is None else bool(is_deleted),capture["_provenance_hash"],local)


def contexts(source):
    raw=pq.read_table(source/"captures.parquet").to_pylist()
    captures={r["capture_id"]:r for r in raw}
    require(len(captures)==len(raw),"duplicate_source_capture_identity")
    for i,cid in enumerate(sorted(captures)):
        c=captures[cid];c["_ordinal"]=i
        c["_provenance_hash"]=identity(json.loads(c["static_reference"]))
    deleted={};keys=set()
    for table in ("trip_observations","vehicle_observations"):
        columns=KEY_FIELDS+["capture_id","captured_at_utc","entity_pk","is_deleted"]
        for batch in pq.ParquetFile(source/(table+".parquet")).iter_batches(batch_size=10000,columns=columns):
            for row in batch.to_pylist():
                if row["is_deleted"] is not None:deleted[row["entity_pk"]]=bool(row["is_deleted"])
                keys.add(make_key(row,captures,deleted))
    return captures,deleted,keys


def annotate_trip(trip,at):
    eligible=[c for c in trip["_candidates"] if c["eligibility"]=="eligible"]
    availability=[c["local_available_utc"]<=at if c["local_available_utc"] is not None and at is not None else None for c in eligible]
    all_known=all(availability) if availability and all(v is not None for v in availability) else None
    any_known=any(availability) if availability and any(v is not None for v in availability) else None
    return {"match_id":trip["match_id"],"trip_match_status":trip["status"],"match_reasons":trip["reasons"],
        "match_candidate_count":trip["candidate_count"],"match_version_count":trip["version_count"],
        "matched_service_date":trip["resolved_service_date"],"agreed_static_route_id":trip["agreed_static_route_id"],
        "agreed_static_direction_id":trip["agreed_static_direction_id"],"all_candidates_locally_available_asof":all_known,
        "any_candidate_locally_available_asof":any_known,"retrospective_candidate_present":None if all_known is None else not all_known,
        "historical_version_verified":False,"point_in_time_validated":False}


def annotate_stop(trip,stop,row):
    return {**annotate_trip(trip,row.get("captured_at_utc")),"stop_match_id":stop["stop_match_id"],
        "stop_match_status":stop["status"],"stop_match_reasons":stop["reasons"],"stop_candidate_count":stop["candidate_count"],
        "stop_version_count":stop["version_count"],"agreed_static_stop_id":stop["static_stop_id"],
        "agreed_static_stop_sequence":stop["static_stop_sequence"],"static_scheduled_arrival_utc":stop["scheduled_arrival_utc"],
        "static_scheduled_departure_utc":stop["scheduled_departure_utc"],"arrival_fact_conflict":stop["arrival_fact_conflict"],
        "departure_fact_conflict":stop["departure_fact_conflict"],"stop_identity_conflict":stop["stop_identity_conflict"],
        "match_can_calculate_delay":stop["can_calculate_delay"],**event_difference(row,"arrival",stop),**event_difference(row,"departure",stop)}


def peak_memory():
    try:
        if sys.platform=="win32":
            import ctypes
            from ctypes import wintypes
            class Counters(ctypes.Structure):
                _fields_=[("cb",wintypes.DWORD),("PageFaultCount",wintypes.DWORD)]+[(k,ctypes.c_size_t) for k in (
                    "PeakWorkingSetSize","WorkingSetSize","QuotaPeakPagedPoolUsage","QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage","QuotaNonPagedPoolUsage","PagefileUsage","PeakPagefileUsage")]
            info=Counters();info.cb=ctypes.sizeof(info)
            kernel=ctypes.WinDLL("kernel32",use_last_error=True);kernel.GetCurrentProcess.restype=wintypes.HANDLE
            psapi=ctypes.WinDLL("psapi",use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes=[wintypes.HANDLE,ctypes.POINTER(Counters),wintypes.DWORD]
            if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(),ctypes.byref(info),info.cb):return None
            return {"bytes":info.PeakWorkingSetSize,"method":"Windows process PeakWorkingSetSize"}
        import resource
        return {"bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*(1 if sys.platform=="darwin" else 1024),"method":"process ru_maxrss"}
    except (OSError,ImportError,AttributeError):
        return None


class NumericProfile:
    def __init__(self):
        self.count=0;self.total=0;self.low=None;self.high=None;self.bins=Counter()
    def add(self,value):
        if value is None:return
        self.count+=1;self.total+=value
        self.low=value if self.low is None else min(self.low,value);self.high=value if self.high is None else max(self.high,value)
        boundary=next((b for b in (-7200,-3600,-300,-60,-1,0,1,60,300,3600,7200) if value<=b),None)
        self.bins[str(boundary) if boundary is not None else ">7200"]+=1
    def result(self):
        return {"n":self.count,"min":self.low,"max":self.high,"mean":self.total/self.count if self.count else None,
                "upper_bound_bins":dict(self.bins),"unit":"seconds"}


def observation_identity(row,captures):
    entity=row["entity_pk"];ordinal=row.get("stop_index",-1);capture=captures[row["capture_id"]]["_ordinal"]
    require(type(entity) is int and 0<=entity<2**63 and type(ordinal) is int and -1<=ordinal<2**31,"invalid_source_observation_identity")
    return struct.pack(">Iqi",capture,entity,ordinal),(entity,ordinal,capture)


def write_rows(path,rows_data,schema_value):
    data=pa.Table.from_pylist([{name:r.get(name) for name in schema_value.names} for r in rows_data],schema=schema_value)
    pq.write_table(data,path,compression="zstd",row_group_size=10000)
    return len(data)


def run(bronze=BRONZE_ROOT,static_root=STATIC_ROOT,parquet=None,root=OUTPUT_ROOT,*,sample_limit=None,batch_size=10000):
    require(type(batch_size) is int and 1<=batch_size<=20000,"matching_batch_limit")
    require(sample_limit is None or type(sample_limit) is int and 1<=sample_limit<=10000,"matching_sample_limit")
    started=time.monotonic()
    inputs,store,manifests,source=validate_inputs(bronze,static_root,parquet)
    algorithm_files=[Path(__file__),*[Path(__file__).with_name(n) for n in (
        "schedule_match.py","service_time.py","static_schedule.py","static_archive.py","historical.py")]]
    fingerprint={reference(p):file_hash(p) for p in algorithm_files}
    config={"algorithm":ALGORITHM,"schema_version":"1.0","sample_limit_per_observation_table":sample_limit,
            "batch_size":batch_size,"service_timezone":"Australia/Melbourne","extreme_delta_review_seconds":7200,
            "delay_unit":"seconds","absolute_time_precedes_delay":True,"missing_date_search":"previous/current/next local dates plus prior days for static >24h"}
    try:tzdata_version=distribution_version("tzdata")
    except PackageNotFoundError:tzdata_version=None
    config["runtime"]={"python":sys.version.split()[0],"platform":sys.platform,"pyarrow":pa.__version__,"tzdata_package":tzdata_version}
    dataset_id="match_"+identity((inputs["files"],fingerprint,config))[:20]
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    output=root/dataset_id
    if output.exists():
        checked=verify(output)
        return {"directory":str(output),"reused":True,**checked}
    partial=root/("partial_"+dataset_id+"_"+uuid4().hex)
    partial.mkdir()
    captures,deleted,keys=contexts(source)
    wanted={k.trip_id for k in keys if k.trip_id}
    versions=[StaticVersion.load(store,m,wanted) for m in manifests]
    matcher=Matcher(versions)
    for key in sorted(keys,key=lambda k:k.id):matcher.resolve_trip(key)
    pilot={r["route_id"]:r.get("route_short_name") for v in versions for r in v.routes.values()
           if r.get("route_short_name","").casefold() in {"belgrave","lilydale"}}
    proof_path=partial/"identity_validation.sqlite3"
    proof=sqlite3.connect(proof_path)
    proof.execute("PRAGMA cache_size=-32768")
    proof.execute("CREATE TABLE seen(kind INTEGER,entity INTEGER,stop INTEGER,capture INTEGER,PRIMARY KEY(kind,entity,stop,capture)) WITHOUT ROWID")
    tables={};reconciliation={};outcomes={};per_route={};secondary={};used_trips=set();used_stops=set()
    facts=Counter();deltas={event+"_"+kind:NumericProfile() for event in ("arrival","departure") for kind in ("calculated","reported","difference")}
    examples={};ids=defaultdict(lambda:{"keys":set(),"statuses":set(),"observations":Counter()})
    unmatched_ids=defaultdict(Counter);delay_by_trip=defaultdict(Counter);delay_by_versions=defaultdict(Counter)
    try:
        for name,kind in KINDS.items():
            original=pq.ParquetFile(source/(name+".parquet"))
            annotations_schema=STOP_ANNOTATIONS if name=="stop_observations" else TRIP_ANNOTATIONS
            require(not set(original.schema_arrow.names)&set(annotations_schema.names),"annotation_column_collision")
            output_schema=pa.schema(list(original.schema_arrow)+list(annotations_schema),metadata={
                b"layer":b"historical_static_matching_intermediate",b"source_dataset_id":inputs["dataset_id"].encode(),
                b"matching_dataset_id":dataset_id.encode(),b"algorithm":ALGORITHM.encode(),b"schema_version":b"1.0"})
            path=partial/("matched_"+name+".parquet")
            count=0;scanned=0;digest=sha256();primary=Counter();routes=defaultdict(Counter);reasons=Counter();strata=Counter()
            with pq.ParquetWriter(path,output_schema,compression="zstd") as writer:
                for batch in original.iter_batches(batch_size=batch_size):
                    rows_data=batch.to_pylist();selected=[];annotations=[];identities=[]
                    for i,row in enumerate(rows_data):
                        scanned+=1
                        k=make_key(row,captures,deleted)
                        trip=matcher.resolve_trip(k)
                        overnight=bool(row.get("service_date") and row.get("captured_at_utc") and
                            row["captured_at_utc"].astimezone(ZoneInfo("Australia/Melbourne")).date()>row["service_date"])
                        stratum=(row.get("route_id"),row.get("trip_relationship"),trip["status"],
                                 row.get("stop_relationship"),overnight)
                        if sample_limit is not None and (count+len(selected)>=sample_limit or strata[stratum]>=5):continue
                        strata[stratum]+=1;selected.append(i)
                        used_trips.add(trip["match_id"])
                        stop=None
                        if name=="stop_observations":
                            stop=matcher.resolve_stop(trip,row.get("stop_id"),row.get("stop_sequence"),row.get("stop_relationship"))
                            used_stops.add(stop["stop_match_id"])
                            annotation=annotate_stop(trip,stop,row);status=stop["status"]
                            reasons.update(set(trip["reasons"]+stop["reasons"]))
                            group="no_eligible_version" if trip["version_count"]==0 else "one_eligible_version" if trip["version_count"]==1 else "multiple_eligible_versions"
                            delay_by_trip[trip["status"]]["stop_observations"]+=1
                            delay_by_versions[group]["stop_observations"]+=1
                            for event in ("arrival","departure"):
                                calc=annotation["calculated_"+event+"_delay_seconds"]
                                difference=annotation[event+"_delay_difference_seconds"]
                                facts[event+"_agreed_schedule"]+=annotation["static_scheduled_"+event+"_utc"] is not None
                                facts[event+"_conflicting_fact"]+=annotation[event+"_fact_conflict"]
                                facts[event+"_calculated_available"]+=calc is not None
                                facts[event+"_derived_prediction"]+=annotation[event+"_prediction_origin"]=="derived_from_explicit_delay"
                                facts[event+"_both_delay_fields_comparable"]+=difference is not None
                                facts[event+"_agreement"]+=difference==0 if difference is not None else False
                                facts[event+"_disagreement"]+=difference!=0 if difference is not None else False
                                facts[event+"_extreme_calculated_delta"]+=abs(calc)>7200 if calc is not None else False
                                delay_by_trip[trip["status"]][event+"_calculated_available"]+=calc is not None
                                delay_by_versions[group][event+"_calculated_available"]+=calc is not None
                                deltas[event+"_calculated"].add(calc)
                                deltas[event+"_reported"].add(row.get(event+"_delay"))
                                deltas[event+"_difference"].add(difference)
                        else:
                            annotation=annotate_trip(trip,row.get("captured_at_utc"));status=trip["status"]
                            reasons.update(trip["reasons"])
                        annotations.append(annotation)
                        primary[status]+=1;routes[row.get("route_id") or "<absent>"][status]+=1
                        encoded_id,components=observation_identity(row,captures)
                        digest.update(encoded_id);identities.append((kind,*components))
                        if row.get("trip_id"):
                            v=ids[row["trip_id"]];v["keys"].add(trip["match_id"]);v["statuses"].add(trip["status"]);v["observations"][name]+=1
                            if trip["status"]=="unmatched_trip":unmatched_ids[row["trip_id"]][name]+=1
                        choices=[]
                        if trip["status"]=="unique_eligible_match":choices.append("unique_eligible_match")
                        if stop and stop["status"]=="multiple_equivalent_matches":choices.append("multiple_equivalent_matches")
                        if stop and (stop["arrival_fact_conflict"] or stop["departure_fact_conflict"]):choices.append("conflicting_scheduled_facts")
                        if status in {"unmatched_trip","unmatched_stop","route_conflict","start_time_conflict","service_date_mismatch"}:choices.append("unresolved")
                        if overnight:choices.append("after_midnight")
                        if stop and (annotation["arrival_delay_discrepancy"] or annotation["departure_delay_discrepancy"]):choices.append("delay_discrepancy")
                        for choice in choices:
                            if choice not in examples:
                                examples[choice]=plain({"table":name,"source":row,"annotations":annotation,
                                    "trip_resolution":{a:b for a,b in trip.items() if not a.startswith("_")},
                                    "trip_candidates":trip["_candidates"],"stop_candidates":stop["_details"] if stop else []})
                    if selected:
                        proof.executemany("INSERT INTO seen VALUES(?,?,?,?)",identities)
                        original_table=pa.Table.from_batches([batch])
                        if len(selected)!=len(batch):original_table=original_table.take(pa.array(selected,type=pa.int32()))
                        extra=pa.Table.from_pylist(annotations,schema=annotations_schema)
                        for field in annotations_schema:original_table=original_table.append_column(field,extra[field.name])
                        original_table=original_table.replace_schema_metadata(output_schema.metadata)
                        writer.write_table(original_table,row_group_size=batch_size)
                        count+=len(selected)
            proof.commit()
            require(scanned==inputs["counts"][name],"input_observation_count_mismatch")
            require(sample_limit is not None or count==scanned,"observation_omission_or_multiplication")
            require(sum(primary.values())==count,"primary_outcome_denominator")
            unique=proof.execute("SELECT COUNT(*) FROM seen WHERE kind=?",(kind,)).fetchone()[0]
            require(unique==count,"observation_identity_reconciliation")
            reconciliation[name]={"input_rows":scanned,"selected_rows":count,"output_rows":count,"unique_identities":unique,"input_identity_sha256":digest.hexdigest()}
            tables["matched_"+name]={"file":path.name,"rows":count}
            outcomes[name]=dict(primary);per_route[name]={r:dict(v) for r,v in routes.items()};secondary[name]=dict(reasons)
        require(proof.execute("PRAGMA quick_check").fetchone()[0]=="ok","identity_index_integrity")
    finally:
        proof.close()
    trip_rows=[r for r in matcher.trips.values() if r["match_id"] in used_trips]
    stop_rows=[r for r in matcher.stops.values() if r["stop_match_id"] in used_stops]
    normalized=(
        ("trip_instances",trip_rows,TRIP_SCHEMA),
        ("trip_candidates",[c for r in trip_rows for c in r["_candidates"]],CANDIDATE_SCHEMA),
        ("stop_resolutions",stop_rows,STOP_SCHEMA),
        ("stop_candidates",[c for r in stop_rows for c in r["_details"]],STOP_CANDIDATE_SCHEMA))
    for name,data,spec in normalized:
        path=partial/(name+".parquet");n=write_rows(path,data,spec);tables[name]={"file":path.name,"rows":n}
    capture_data=pq.read_table(source/"captures.parquet")
    capture_data=capture_data.append_column("capture_ordinal",pa.array([captures[cid]["_ordinal"] for cid in capture_data["capture_id"].to_pylist()],type=pa.int64()))
    pq.write_table(capture_data,partial/"capture_index.parquet",compression="zstd")
    tables["capture_index"]={"file":"capture_index.parquet","rows":len(capture_data)}
    id_rows=[{"trip_id":k,"primary_status":next(iter(v["statuses"])) if len(v["statuses"])==1 else "mixed_outcomes",
              "statuses":sorted(v["statuses"]),"matching_keys":len(v["keys"]),"trip_observations":v["observations"]["trip_observations"],
              "stop_observations":v["observations"]["stop_observations"],"vehicle_observations":v["observations"]["vehicle_observations"]} for k,v in sorted(ids.items())]
    spec=schema({"trip_id":"s","primary_status":"s","statuses":"ls","matching_keys":"i",
                 "trip_observations":"i","stop_observations":"i","vehicle_observations":"i"})
    write_rows(partial/"trip_id_summary.parquet",id_rows,spec)
    tables["trip_id_summary"]={"file":"trip_id_summary.parquet","rows":len(id_rows)}
    for name,item in tables.items():
        p=partial/item["file"]
        require(pq.ParquetFile(p).metadata.num_rows==item["rows"],"parquet_footer_count")
        item.update(sha256=file_hash(p),bytes=p.stat().st_size,
                    schema=[{"name":f.name,"type":str(f.type),"nullable":f.nullable} for f in pq.read_schema(p)])
    summary={"primary_outcomes":outcomes,"per_route":per_route,"pilot_routes":pilot,
        "secondary_reasons_observation_weighted":secondary,"unique_trip_id_primary_outcomes":dict(Counter(r["primary_status"] for r in id_rows)),
        "trip_instance_primary_outcomes":dict(Counter(r["status"] for r in trip_rows)),
        "unique_trip_ids":len(id_rows),"trip_instance_keys":len(trip_rows),"stop_resolution_keys":len(stop_rows),
        "trip_candidate_rejection_reasons":dict(Counter(reason for r in trip_rows for c in r["_candidates"] for reason in c["reasons"])),
        "facts_and_delays":dict(facts),"delay_distributions":{k:v.result() for k,v in deltas.items()},
        "delay_availability_by_trip_status":{k:dict(v) for k,v in delay_by_trip.items()},
        "delay_availability_by_version_count":{k:dict(v) for k,v in delay_by_versions.items()},
        "most_common_unmatched_trip_ids":[{"trip_id":k,"observations_by_type":dict(v)} for k,v in sorted(unmatched_ids.items(),key=lambda kv:-sum(kv[1].values()))[:20]],
        "cache_hits":{"trip":matcher.trip_cache_hits,"stop":matcher.stop_cache_hits},
        "candidate_rows":tables["trip_candidates"]["rows"],"stop_candidate_rows":tables["stop_candidates"]["rows"],
        "examples":examples,"example_absences":[k for k in ("unique_eligible_match","multiple_equivalent_matches","conflicting_scheduled_facts","unresolved","after_midnight","delay_discrepancy") if k not in examples]}
    manifest={"schema_version":"1.0","algorithm":ALGORITHM,"dataset_id":dataset_id,"source_dataset_id":inputs["dataset_id"],
        "inputs":inputs,"algorithm_files":fingerprint,"configuration":config,"tables":tables,
        "identity_validation":{"file":proof_path.name,"sha256":file_hash(proof_path),"bytes":proof_path.stat().st_size},
        "reconciliation":reconciliation,"summary":summary,"versions":[{"archive_sha256":v.archive_sha256,"metro_sha256":v.metro_sha256,
            "zone":v.zone,"provenance":v.provenance,"availability_basis":"recorded local evidence, not provider attestation"} for v in versions],
        "completed_utc":datetime.now(timezone.utc),"elapsed_seconds":time.monotonic()-started,"peak_process_memory":peak_memory(),
        "total_parquet_bytes":sum(i["bytes"] for i in tables.values()),"source_data_modified":False,"historical_version_verified":False}
    publish(partial/"manifest.json",json_bytes(manifest))
    checked=verify(partial)
    publish(partial/"verification.json",json_bytes({**checked,"verified_utc":datetime.now(timezone.utc)}))
    require(not output.exists(),"concurrent_matching_output")
    partial.rename(output)
    return {"directory":str(output),"reused":False,"dataset_id":dataset_id,"rows":{k:v["output_rows"] for k,v in reconciliation.items()},
            "elapsed_seconds":manifest["elapsed_seconds"],"parquet_bytes":manifest["total_parquet_bytes"],"primary_outcomes":outcomes}


def verify(output):
    output=Path(output);m=read_json(output/"manifest.json")
    require(m["schema_version"]=="1.0" and m["algorithm"]==ALGORITHM,"unsupported_matching_manifest")
    for name,digest in m["inputs"]["files"].items():require(file_hash(referenced(name))==digest,"matching_input_provenance_changed")
    for name,item in m["tables"].items():
        require(Path(item["file"]).name==item["file"],"unsafe_matching_output_path")
        p=output/item["file"]
        require(file_hash(p)==item["sha256"] and p.stat().st_size==item["bytes"],"matching_output_checksum_mismatch")
        require(pq.ParquetFile(p).metadata.num_rows==item["rows"],"matching_output_row_mismatch")
        require([{"name":f.name,"type":str(f.type),"nullable":f.nullable} for f in pq.read_schema(p)]==item["schema"],"matching_output_schema_mismatch")
    proof=m["identity_validation"];require(file_hash(output/proof["file"])==proof["sha256"],"identity_proof_changed")
    caprows=pq.read_table(output/"capture_index.parquet",columns=["capture_id","capture_ordinal"]).to_pylist()
    caps={r["capture_id"]:{"_ordinal":r["capture_ordinal"]} for r in caprows}
    trip_ids=set(pq.read_table(output/"trip_instances.parquet",columns=["match_id"])["match_id"].to_pylist())
    stop_ids=set(pq.read_table(output/"stop_resolutions.parquet",columns=["stop_match_id"])["stop_match_id"].to_pylist())
    require(len(trip_ids)==m["tables"]["trip_instances"]["rows"] and len(stop_ids)==m["tables"]["stop_resolutions"]["rows"],"duplicate_resolution_keys")
    evidence=defaultdict(list)
    for row in pq.read_table(output/"stop_candidates.parquet").to_pylist():
        require(row["stop_match_id"] in stop_ids,"dangling_stop_candidate_reference")
        if row["eligible_stop"]:evidence[row["stop_match_id"]].append(row)
    for row in pq.read_table(output/"stop_resolutions.parquet").to_pylist():
        require(row["match_id"] in trip_ids,"dangling_stop_parent_reference")
        candidates=evidence[row["stop_match_id"]]
        require(len(candidates)==row["candidate_count"],"stop_candidate_count_mismatch")
        for event in ("arrival","departure"):
            value=row["scheduled_"+event+"_utc"]
            if value is not None:
                require(bool(candidates) and all(c["scheduled_"+event+"_utc"]==value for c in candidates),"unsupported_scheduled_fact_consensus")
    for name in KINDS:
        digest=sha256();count=0
        cols=["capture_id","entity_pk","match_id"]+(["stop_index","stop_match_id","arrival_fact_conflict","departure_fact_conflict",
            "static_scheduled_arrival_utc","static_scheduled_departure_utc","match_can_calculate_delay",
            "calculated_arrival_delay_seconds","calculated_departure_delay_seconds"] if name=="stop_observations" else [])
        for batch in pq.ParquetFile(output/("matched_"+name+".parquet")).iter_batches(batch_size=10000,columns=cols):
            require(pc.all(pc.is_in(batch.column("match_id"),value_set=pa.array(sorted(trip_ids),type=pa.string()))).as_py(),"dangling_trip_match_reference")
            for row in batch.to_pylist():
                digest.update(observation_identity(row,caps)[0]);count+=1
                if name=="stop_observations":
                    require(row["stop_match_id"] in stop_ids,"dangling_stop_match_reference")
                    for event in ("arrival","departure"):
                        base=row["static_scheduled_"+event+"_utc"]
                        require(not(row[event+"_fact_conflict"] and base is not None),"conflicting_fact_assigned_single_value")
                        require(row["calculated_"+event+"_delay_seconds"] is None or row["match_can_calculate_delay"] and base is not None,"unsupported_predicted_delay")
        r=m["reconciliation"][name]
        require(count==r["output_rows"]==r["selected_rows"]==r["unique_identities"] and digest.hexdigest()==r["input_identity_sha256"],"matching_observation_identity_mismatch")
        require(sum(m["summary"]["primary_outcomes"][name].values())==count,"primary_outcome_reconciliation")
        require(m["configuration"]["sample_limit_per_observation_table"] is not None or count==r["input_rows"],"full_observation_coverage")
    return {"dataset_id":m["dataset_id"],"manifest_sha256":file_hash(output/"manifest.json"),"integrity":"verified",
            "rows":{k:v["output_rows"] for k,v in m["reconciliation"].items()}}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bronze",type=Path,default=BRONZE_ROOT)
    parser.add_argument("--static-root",type=Path,default=STATIC_ROOT)
    parser.add_argument("--parquet",type=Path)
    parser.add_argument("--output-root",type=Path,default=OUTPUT_ROOT)
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("validate")
    sample=sub.add_parser("sample");sample.add_argument("--limit",type=int,default=1000)
    sub.add_parser("run")
    check=sub.add_parser("verify");check.add_argument("directory",type=Path)
    report=sub.add_parser("report");report.add_argument("directory",type=Path)
    args=parser.parse_args(argv)
    require(args.output_root.resolve().is_relative_to(ROOT/"data_collection/local_data"),"ignored_matching_root_required")
    if args.command=="validate":
        result=validate_inputs(args.bronze,args.static_root,args.parquet)[0]
        result={k:v for k,v in result.items() if k!="files"}
    elif args.command in {"sample","run"}:
        result=run(args.bronze,args.static_root,args.parquet,args.output_root,sample_limit=args.limit if args.command=="sample" else None)
    elif args.command=="verify":result=verify(args.directory)
    else:
        from data_collection.schedule_matching_report import report as make_report
        result=make_report(args.directory)
    print(json.dumps(plain(result),indent=2))


if __name__=="__main__":
    main()
