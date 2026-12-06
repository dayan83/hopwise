"""Read-only first-pass profiling of offline Bronze intermediates; not outcomes."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import statistics
import time

from data_collection.deployment.static import file_hash
from data_collection.historical import encoded, publish, read_json, require


def distribution(values):
    values=sorted(v for v in values if v is not None)
    if not values:
        return {"n":0,"min":None,"median":None,"p90":None,"p95":None,"max":None}
    def percentile(p):
        x=(len(values)-1)*p
        a=int(x)
        return values[a]+(values[min(a+1,len(values)-1)]-values[a])*(x-a)
    return {"n":len(values),"min":values[0],"median":statistics.median(values),"p90":percentile(.9),"p95":percentile(.95),"max":values[-1]}


def profile(database):
    started=time.monotonic()
    database=Path(database).resolve()
    decode=read_json(database.parent/"decode.json")
    require(file_hash(database)==decode["database_sha256"],"decoded_output_changed")
    result={"schema_version":"1.0","dataset_id":decode["dataset_id"],"database_sha256":decode["database_sha256"],
            "counts":decode["counts"],"reconciliation":decode["reconciliation"],"feeds":{},"availability":{},"relationships":{}}
    with sqlite3.connect(database.as_uri()+"?mode=ro",uri=True) as conn:
        def groups(sql):
            return {str(k):v for k,v in conn.execute(sql)}
        for feed in ("trip_updates","vehicle_positions"):
            rows=conn.execute("SELECT http_status,decode_outcome,status,feed_age_seconds,quality_flags FROM captures WHERE feed_name=?",(feed,)).fetchall()
            result["feeds"][feed]={"captures":len(rows),"http_status":dict(Counter(str(r[0]) for r in rows)),
                "decode_outcome":dict(Counter(r[1] for r in rows)),"capture_status":dict(Counter(r[2] for r in rows)),
                "feed_age_seconds":distribution([r[3] for r in rows]),
                "quality_flags":dict(Counter(f for r in rows for f in json.loads(r[4])))}
        for view,fields in (("trip_observations",("trip_id","route_id","direction_id","start_date","start_time","vehicle_id","trip_timestamp","trip_delay")),
             ("stop_observations",("stop_id","stop_sequence","arrival_time","arrival_delay","arrival_uncertainty","departure_time","departure_delay","departure_uncertainty")),
             ("vehicle_observations",("trip_id","route_id","direction_id","start_date","start_time","vehicle_id","vehicle_timestamp","latitude","longitude","bearing","speed","odometer","current_stop_sequence","stop_id","current_status","congestion_level","occupancy_status","occupancy_percentage"))):
            sql="SELECT COUNT(*),"+','.join(f"SUM({f} IS NOT NULL)" for f in fields)+f" FROM {view}"
            row=conn.execute(sql).fetchone()
            result["availability"][view]={"rows":row[0],"present":dict(zip(fields,row[1:])),
                "missing_or_absent":{f:row[0]-(row[i+1] or 0) for i,f in enumerate(fields)}}
        for view in ("trip_observations","vehicle_observations"):
            result["relationships"][view]=groups(f"SELECT trip_relationship,COUNT(*) FROM {view} GROUP BY trip_relationship")
        result["relationships"]["stop_observations"]=groups("SELECT stop_relationship,COUNT(*) FROM stop_observations GROUP BY stop_relationship")
        identifiers={}
        for field in ("trip_id","route_id","vehicle_id"):
            identifiers[field]=conn.execute(f"SELECT COUNT(DISTINCT {field}) FROM (SELECT {field} FROM trip_updates UNION SELECT {field} FROM vehicle_positions) WHERE {field} IS NOT NULL AND {field}<>''").fetchone()[0]
        result["distinct_identifiers"]=identifiers
        result["observations_by_hour_and_feed"]=[dict(zip(("hour_utc","feed","entities"),row)) for row in conn.execute(
            "SELECT substr(c.captured_at_utc,1,13),c.feed_name,SUM(p.entity_count) FROM captures c JOIN payloads p USING(raw_key) GROUP BY 1,2 ORDER BY 1,2")]
        result["capture_completeness_by_hour"]=[dict(zip(("hour_utc","slots","attempted_slots","rate_gate_rejections"),row)) for row in conn.execute(
            "SELECT substr(slot_utc,1,13),COUNT(*),SUM(durable_manifests=2),SUM(worker_status='busy_or_rate_limited') FROM slots GROUP BY 1 ORDER BY 1")]
        result["capture_counts_by_hour_and_feed"]=[dict(zip(("hour_utc","feed","captures","successful_decodes"),row)) for row in conn.execute(
            "SELECT substr(slot_utc,1,13),feed_name,COUNT(*),SUM(decode_outcome='success') FROM captures GROUP BY 1,2 ORDER BY 1,2")]
        # Per-capture history, not just distinct payload facts. Identity includes trip instance.
        previous,seen={},set()
        repeated=compared=missing=stale=future=0
        ages=[]
        for r in conn.execute("SELECT trip_id,route_id,start_date,start_time,vehicle_id,vehicle_timestamp,latitude,longitude,bearing,speed,odometer,current_stop_sequence,stop_id,current_status,occupancy_status,occupancy_percentage,measurement_age_seconds FROM vehicle_observations ORDER BY captured_at_utc,capture_id,entity_index"):
            key=r[:5]
            if r[-1] is not None:
                ages.append(r[-1]);stale+=r[-1]>90;future+=r[-1]<-60
            if not (r[0] or r[4]) or r[5] is None:
                missing+=1
                continue
            facts=r[5:-1]
            repeated+=previous.get(key)==facts
            compared+=key in previous
            previous[key]=facts
            seen.add((key,facts))
        result["vehicles"]={"measurement_age_seconds":distribution(ages),"stale_over_90_seconds":stale,
            "future_over_60_seconds":future,"consecutive_comparable_observations":compared,
            "repeated_identical_measurements":repeated,"unique_measurement_signatures":len(seen),
            "missing_identity_or_timestamp_for_comparison":missing,
            "qualification":"Reported timestamp/position/status content; not actual station arrival or occupancy truth."}
        previous={}
        repeats=revisions=first=unidentified=skipped=0
        revisions_time=Counter();revisions_delay=Counter()
        for r in conn.execute("SELECT trip_id,route_id,start_date,start_time,stop_id,stop_sequence,stop_relationship,arrival_time,arrival_delay,arrival_uncertainty,departure_time,departure_delay,departure_uncertainty FROM stop_observations ORDER BY captured_at_utc,capture_id,entity_pk,stop_index"):
            if r[6]=="SKIPPED":
                skipped+=1
                continue
            if all(v is None for v in (r[7],r[8],r[10],r[11])):
                continue
            if not r[0] or r[2] is None or r[4] is None and r[5] is None:
                unidentified+=1
                continue
            key=r[:6];facts=r[6:]
            if key not in previous:
                first+=1
            elif previous[key]==facts:
                repeats+=1
            else:
                revisions+=1
                old=previous[key]
                for i in (1,4):
                    if facts[i] is not None and old[i] is not None:
                        revisions_time[facts[i]-old[i]]+=1
                for i in (2,5):
                    if facts[i] is not None and old[i] is not None:
                        revisions_delay[facts[i]-old[i]]+=1
            previous[key]=facts
        result["predictions"]={"first_observations":first,"identical_reobservations":repeats,"revised_stop_updates":revisions,
            "unidentified_for_comparison":unidentified,"skipped_stop_updates_excluded_from_prediction_comparison":skipped,
            "prediction_time_revision_seconds_histogram":dict(sorted(revisions_time.items())),
            "reported_delay_revision_seconds_histogram":dict(sorted(revisions_delay.items())),
            "qualification":"Consecutive same-trip-instance/stop reports. Revisions are not observed outcomes or static-derived delays."}
        result["record_quality_flags"]={}
        for table in ("trip_updates","stop_time_updates","vehicle_positions"):
            counts=Counter()
            for flags,n in conn.execute(f"SELECT quality_flags,COUNT(*) FROM {table} GROUP BY quality_flags"):
                for f in json.loads(flags): counts[f]+=n
            result["record_quality_flags"][table]={"distinct_payload_facts":dict(counts)}
    result["limitations"]=["Full-network counts, weighted by capture; pilot filtering can be done by actual route ID.",
        "Fields are reported predictions/status/measurements, not verified actual station events.",
        "Missing optional fields and implicit enum defaults remain NULL; no occupancy or cancellation inferred.",
        "Prediction/measurement comparison requires identifiers; no approximate identity matching.",
        "This is a decoded Bronze intermediate, not version-selected Silver or ML-ready Gold."]
    result["elapsed_seconds"]=time.monotonic()-started
    result["generated_utc"]=datetime.now(timezone.utc).isoformat()
    # An immutable timestamped report, so changed code never overwrites a previous profile.
    target=database.parent/"profiles"/(datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".json")
    publish(target,encoded(result))
    return {"profile":str(target),"elapsed_seconds":result["elapsed_seconds"],"counts":result["counts"]}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    args=parser.parse_args(argv)
    print(json.dumps(profile(args.database),indent=2))


if __name__ == "__main__":
    main()
