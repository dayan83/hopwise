"""Offline, presence-aware Bronze intermediates in SQLite, without static joins.

Payload facts are stored once. Observation views associate them with every
capture, retaining repeated source observations instead of erasing their history.
"""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import time

from data_collection.decode import decode_message, enum_name, present, timestamp
from data_collection.deployment.static import file_hash
from data_collection.historical import (HistoricalError, encoded, instant, iso, publish,
    raw_payload, read_json, require, safe_path, verify)

SCHEMA_VERSION = "1.0"
TRIP = "trip_id TEXT,route_id TEXT,direction_id INTEGER,start_date TEXT,service_date TEXT,start_time TEXT,trip_relationship TEXT,trip_relationship_code INTEGER"
TRIP_NAMES = [p.split()[0] for p in TRIP.split(",")]
VEHICLE = (TRIP + ",vehicle_id TEXT,vehicle_label TEXT,vehicle_timestamp INTEGER,vehicle_timestamp_utc TEXT,"
    "latitude REAL,longitude REAL,bearing REAL,speed REAL,odometer REAL,current_stop_sequence INTEGER,stop_id TEXT,"
    "current_status TEXT,current_status_code INTEGER,congestion_level TEXT,congestion_level_code INTEGER,"
    "occupancy_status TEXT,occupancy_status_code INTEGER,occupancy_percentage INTEGER,"
    "trip_present INTEGER,vehicle_descriptor_present INTEGER,position_present INTEGER,presence_mask INTEGER,quality_flags TEXT")
TRIP_UPDATE = (TRIP + ",trip_timestamp INTEGER,trip_timestamp_utc TEXT,trip_delay INTEGER,vehicle_id TEXT,vehicle_label TEXT,"
               "trip_present INTEGER,vehicle_descriptor_present INTEGER,presence_mask INTEGER,quality_flags TEXT")
STOP = ("stop_id TEXT,stop_sequence INTEGER,stop_relationship TEXT,stop_relationship_code INTEGER,arrival_present INTEGER,departure_present INTEGER,"
        "arrival_time INTEGER,arrival_time_utc TEXT,arrival_delay INTEGER,arrival_uncertainty INTEGER,arrival_scheduled_time INTEGER,"
        "departure_time INTEGER,departure_time_utc TEXT,departure_delay INTEGER,departure_uncertainty INTEGER,departure_scheduled_time INTEGER,"
        "presence_mask INTEGER,quality_flags TEXT,event_evidence TEXT")
VEHICLE_NAMES = [p.split()[0] for p in VEHICLE.split(",")]
TRIP_UPDATE_NAMES = [p.split()[0] for p in TRIP_UPDATE.split(",")]
STOP_NAMES = [p.split()[0] for p in STOP.split(",")]


def utc_timestamp(value, flags):
    if value is None:
        return None
    try:
        return iso(timestamp(value))
    except (ValueError, OverflowError, OSError):
        flags.append("invalid_timestamp")
        return None


def descriptor(trip, flags):
    start_date = present(trip, "start_date")
    date = None
    if start_date is not None:
        try:
            require(len(start_date) == 8, "invalid_service_date")
            date = datetime.strptime(start_date, "%Y%m%d").date().isoformat()
        except ValueError:
            flags.append("invalid_service_date")
    return [present(trip, "trip_id"), present(trip, "route_id"), present(trip, "direction_id"),
            start_date, date, present(trip, "start_time"), enum_name(trip, "schedule_relationship"),
            present(trip, "schedule_relationship")]


def mask(values):
    return sum(1 << i for i, value in enumerate(values) if value is not None)


def finite(value, flags):
    if isinstance(value, float) and not math.isfinite(value):
        flags.append("nonfinite_numeric_source_value")
        return None
    return value


def setup(conn):
    conn.executescript(f"""
    PRAGMA foreign_keys=ON;
    CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    CREATE TABLE slots(slot_utc TEXT PRIMARY KEY,slot INTEGER UNIQUE NOT NULL,worker_status TEXT,
      accepted_claim INTEGER,http_attempts INTEGER,durable_manifests INTEGER,accounting_json TEXT);
    CREATE TABLE payloads(raw_key TEXT PRIMARY KEY,payload_sha256 TEXT NOT NULL,compressed_sha256 TEXT NOT NULL,
      feed_name TEXT NOT NULL,payload_bytes INTEGER,compressed_bytes INTEGER,source_schema_version TEXT,
      incrementality TEXT,feed_timestamp INTEGER,feed_timestamp_utc TEXT,entity_count INTEGER,quality_flags TEXT);
    CREATE TABLE captures(capture_id TEXT PRIMARY KEY,slot_utc TEXT NOT NULL REFERENCES slots(slot_utc),
      feed_name TEXT NOT NULL,source_run_id TEXT NOT NULL,http_attempts INTEGER,http_status INTEGER,
      fetch_outcome TEXT,decode_outcome TEXT,status TEXT,error_category TEXT,started_at_utc TEXT,
      captured_at_utc TEXT,captured_epoch REAL,feed_timestamp_utc TEXT,feed_age_seconds REAL,
      entity_count INTEGER,quality_flags TEXT,raw_key TEXT REFERENCES payloads(raw_key),
      manifest_key TEXT NOT NULL,manifest_sha256 TEXT NOT NULL,static_reference TEXT,UNIQUE(slot_utc,feed_name));
    CREATE TABLE entities(entity_pk INTEGER PRIMARY KEY,raw_key TEXT NOT NULL REFERENCES payloads(raw_key),
      entity_index INTEGER NOT NULL,entity_id TEXT,is_deleted INTEGER,entity_kinds TEXT,UNIQUE(raw_key,entity_index));
    CREATE TABLE trip_updates(entity_pk INTEGER PRIMARY KEY REFERENCES entities(entity_pk),{TRIP_UPDATE});
    CREATE TABLE stop_time_updates(entity_pk INTEGER NOT NULL REFERENCES trip_updates(entity_pk),
      stop_index INTEGER NOT NULL,{STOP},PRIMARY KEY(entity_pk,stop_index));
    CREATE TABLE vehicle_positions(entity_pk INTEGER PRIMARY KEY REFERENCES entities(entity_pk),{VEHICLE});
    CREATE INDEX capture_time_feed ON captures(captured_at_utc,feed_name);
    CREATE INDEX capture_payload ON captures(raw_key);
    CREATE INDEX entity_payload ON entities(raw_key);
    CREATE INDEX trip_identity ON trip_updates(route_id,trip_id,start_date,start_time);
    CREATE INDEX vehicle_identity ON vehicle_positions(route_id,trip_id,start_date,start_time);
    CREATE VIEW trip_observations AS SELECT c.capture_id,c.captured_at_utc,c.slot_utc,c.source_run_id,
      c.feed_timestamp_utc,c.feed_age_seconds,e.entity_id,e.entity_index,e.is_deleted,e.raw_key,t.*
      FROM captures c JOIN entities e ON e.raw_key=c.raw_key JOIN trip_updates t USING(entity_pk);
    CREATE VIEW stop_observations AS SELECT c.capture_id,c.captured_at_utc,c.slot_utc,c.source_run_id,
      c.feed_timestamp_utc,c.feed_age_seconds,e.entity_id,e.raw_key,t.trip_id,t.route_id,t.start_date,
      t.service_date,t.start_time,t.direction_id,t.trip_relationship,s.*
      FROM captures c JOIN entities e ON e.raw_key=c.raw_key JOIN trip_updates t USING(entity_pk)
      JOIN stop_time_updates s USING(entity_pk);
    CREATE VIEW vehicle_observations AS SELECT c.capture_id,c.captured_at_utc,c.slot_utc,c.source_run_id,
      c.feed_timestamp_utc,c.feed_age_seconds,e.entity_id,e.entity_index,e.is_deleted,e.raw_key,
      CASE WHEN v.vehicle_timestamp_utc IS NOT NULL THEN c.captured_epoch-v.vehicle_timestamp END AS measurement_age_seconds,
      CASE WHEN v.vehicle_timestamp_utc IS NOT NULL THEN c.captured_epoch-v.vehicle_timestamp>90 END AS stale_measurement,
      v.* FROM captures c JOIN entities e ON e.raw_key=c.raw_key JOIN vehicle_positions v USING(entity_pk);
    """)


def insert_values(conn, table, prefix, values):
    conn.execute(f"INSERT INTO {table} VALUES({','.join('?' for _ in (*prefix,*values))})", (*prefix, *values))


def decode_payload(conn, key, message, feed):
    for index, entity in enumerate(message.entity):
        kinds = [f.name for f, _ in entity.ListFields() if f.message_type is not None]
        cur = conn.execute("INSERT INTO entities(raw_key,entity_index,entity_id,is_deleted,entity_kinds) VALUES(?,?,?,?,?)",
            (key,index,present(entity,"id"),present(entity,"is_deleted"),json.dumps(kinds)))
        pk = cur.lastrowid
        # Deleted entities are retained. Their explicit deletion is not inferred cancellation.
        if entity.HasField("trip_update"):
            u, flags = entity.trip_update, []
            trip = descriptor(u.trip, flags)
            measured = present(u,"timestamp")
            values = trip + [measured,utc_timestamp(measured,flags),present(u,"delay"),present(u.vehicle,"id"),
                             present(u.vehicle,"label"),int(u.HasField("trip")),int(u.HasField("vehicle"))]
            insert_values(conn,"trip_updates",(pk,),values+[mask(values),json.dumps(flags)])
            for ordinal, stop in enumerate(u.stop_time_update):
                flags = []
                values = [present(stop,"stop_id"),present(stop,"stop_sequence"),enum_name(stop,"schedule_relationship"),
                          present(stop,"schedule_relationship"),int(stop.HasField("arrival")),int(stop.HasField("departure"))]
                for name in ("arrival","departure"):
                    event = getattr(stop,name)
                    measured = present(event,"time")
                    values += [measured,utc_timestamp(measured,flags),present(event,"delay"),present(event,"uncertainty"),present(event,"scheduled_time")]
                if values[2] == "SKIPPED" and any(values[4:6]):
                    flags.append("skipped_timing_present")
                if values[2] == "NO_DATA" and any(values[4:6]):
                    flags.append("no_data_timing_present")
                if any(v is not None and v < 0 for v in (values[9],values[14])):
                    flags.append("negative_uncertainty")
                insert_values(conn,"stop_time_updates",(pk,ordinal),values+[mask(values),json.dumps(flags),"prediction_or_status_only"])
        if entity.HasField("vehicle"):
            u, flags = entity.vehicle, []
            values = descriptor(u.trip,flags)
            measured = present(u,"timestamp")
            values += [present(u.vehicle,"id"),present(u.vehicle,"label"),measured,utc_timestamp(measured,flags)]
            position = [present(u.position,k) for k in ("latitude","longitude","bearing","speed","odometer")]
            if position[2] is not None and not 0 <= position[2] < 360:
                flags.append("bearing_out_of_range")
            for value, bounds in zip(position,((-90,90),(-180,180),(None,None),(0,None),(0,None))):
                lo,hi = bounds
                if value is not None and (lo is not None and value < lo or hi is not None and value > hi):
                    flags.append("position_value_out_of_range")
            values += position + [present(u,"current_stop_sequence"),present(u,"stop_id"),enum_name(u,"current_status"),
                present(u,"current_status"),enum_name(u,"congestion_level"),present(u,"congestion_level"),
                enum_name(u,"occupancy_status"),present(u,"occupancy_status"),present(u,"occupancy_percentage"),
                int(u.HasField("trip")),int(u.HasField("vehicle")),int(u.HasField("position"))]
            presence = mask(values)
            values = [finite(v,flags) for v in values]
            insert_values(conn,"vehicle_positions",(pk,),values+[presence,json.dumps(sorted(set(flags)))])


def reconcile(conn, expected):
    n = lambda sql: conn.execute(sql).fetchone()[0]
    actual = {"slots": n("SELECT COUNT(*) FROM slots"),"manifests": n("SELECT COUNT(*) FROM captures"),
              "http_attempts": n("SELECT SUM(http_attempts) FROM captures"),
              "decodes": n("SELECT COUNT(*) FROM captures WHERE decode_outcome='success'"),
              "raw_objects": n("SELECT COUNT(*) FROM payloads"),
              "raw_references": n("SELECT COUNT(*) FROM captures WHERE raw_key IS NOT NULL"),
              "rate_gate_rejections": n("SELECT COUNT(*) FROM slots WHERE worker_status='busy_or_rate_limited'"),
              "raw_bytes": n("SELECT SUM(compressed_bytes) FROM payloads")}
    for k,v in actual.items():
        require(expected[k] == v, "decoded_reconciliation_" + k)
    for feed, gold in expected["per_feed"].items():
        for field, target in (("status",gold["capture_status"]),("decode_outcome",gold["decode_outcome"]),("http_status",gold["http_status"])):
            got = {str(k):v for k,v in conn.execute(f"SELECT {field},COUNT(*) FROM captures WHERE feed_name=? GROUP BY {field}",(feed,))}
            require(got == target, "decoded_reconciliation_" + feed + "_" + field)
    for feed, view in (("trip_updates","trip_observations"),("vehicle_positions","vehicle_observations")):
        require(n(f"SELECT COUNT(*) FROM {view}") == expected["per_feed"][feed]["quality_field_totals"]["expected_entities"],
                "decoded_entity_reconciliation")
    require(not conn.execute("PRAGMA foreign_key_check").fetchall(), "decoded_foreign_keys")
    require(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "decoded_database_integrity")
    return actual


def decode(dataset):
    dataset = Path(dataset)
    integrity = verify(dataset)
    p, inventory = read_json(dataset/"plan.json"),read_json(dataset/"inventory.json")
    # Implementation/content identity isolates future decoder versions without overwriting prior outputs.
    code = sha256((file_hash(__file__)+file_hash(Path(__file__).with_name("decode.py"))).encode()).hexdigest()
    output = dataset/"decoded"/("v1_"+code[:12])
    output.mkdir(parents=True,exist_ok=True)
    database = output/"observations.sqlite3"
    if database.exists():
        meta = read_json(output/"decode.json")
        require(meta["inventory_sha256"] == file_hash(dataset/"inventory.json")
                and meta["database_sha256"] == file_hash(database), "decoded_output_changed")
        return {**meta,"reused":True,"database":str(database)}
    import os
    try:
        descriptor_fd = os.open(output/".decode.lock",os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError:
        raise HistoricalError("decode_busy_or_interrupted_lock") from None
    os.close(descriptor_fd)
    started = time.monotonic()
    staging = output/("partial_"+str(time.time_ns())+".sqlite3")
    conn = sqlite3.connect(staging)
    try:
        setup(conn)
        conn.execute("INSERT INTO metadata VALUES('schema_version',?)",(SCHEMA_VERSION,))
        with (dataset/"evidence/slot-reconciliation.csv").open(encoding="utf-8-sig",newline="") as stream:
            for row in csv.DictReader(stream):
                conn.execute("INSERT INTO slots VALUES(?,?,?,?,?,?,?)",(iso(instant(row["slot_utc"])),int(row["slot"]),row["worker_status"],
                  {"True":1,"False":0}.get(row["accepted_claim"]),int(row["http_attempts"]),int(row["durable_manifests"]),json.dumps(row)))
        objects = {r["key"]:r for r in inventory["objects"]}
        for index,item in enumerate(p["objects"]):
            if item["kind"] != "raw":
                continue
            body = safe_path(dataset/"bronze",item["key"]).read_bytes()
            message = decode_message(raw_payload(body,item))
            flags=[]
            source_time = present(message.header,"timestamp")
            feed_time = utc_timestamp(source_time,flags)
            conn.execute("INSERT INTO payloads VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(item["key"],item["payload_sha256"],
              objects[item["key"]]["compressed_sha256"],item["feed"],item["payload_bytes"],item["bytes"],
              present(message.header,"gtfs_realtime_version"),enum_name(message.header,"incrementality"),source_time,feed_time,len(message.entity),json.dumps(flags)))
            decode_payload(conn,item["key"],message,item["feed"])
            if index % 250 == 0:
                conn.commit()
        for item in p["objects"]:
            if item["kind"] != "manifest":
                continue
            m=read_json(safe_path(dataset/"bronze",item["key"]))
            if m["raw_key"] is not None:
                row=conn.execute("SELECT entity_count,feed_timestamp_utc FROM payloads WHERE raw_key=?",(m["raw_key"],)).fetchone()
                require(row[0] == m["quality"]["entity_count"],"source_entity_count_mismatch")
                require(row[1] == (iso(instant(m["feed_timestamp_utc"])) if m.get("feed_timestamp_utc") else None),"source_feed_timestamp_mismatch")
            values=(m["capture_id"],iso(instant(m["slot_utc"])),m["feed_name"],p["source_run_id"],m["http_attempts"],m["http_status"],
              m["fetch_outcome"],m["decode_outcome"],m["status"],m["error_category"],m["started_at_utc"],m["captured_at_utc"],
              instant(m["captured_at_utc"]).timestamp() if m["captured_at_utc"] else None,m.get("feed_timestamp_utc"),m.get("feed_age_seconds"),
              (m.get("quality") or {}).get("entity_count"),json.dumps(m["quality_flags"]),m["raw_key"],item["key"],
              objects[item["key"]]["compressed_sha256"],json.dumps(m["static_reference"]))
            conn.execute("INSERT INTO captures VALUES("+','.join('?' for _ in values)+")",values)
        reconciliation=reconcile(conn,p["expected"])
        conn.execute("INSERT INTO metadata VALUES('dataset_id',?)",(p["dataset_id"],))
        conn.commit()
        counts={name:conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in (
            "slots","captures","payloads","entities","trip_updates","stop_time_updates","vehicle_positions",
            "trip_observations","stop_observations","vehicle_observations")}
        conn.close()
        require(not database.exists(),"concurrent_decode")
        staging.replace(database)
        result={"schema_version":SCHEMA_VERSION,"dataset_id":p["dataset_id"],"inventory_sha256":file_hash(dataset/"inventory.json"),
                "decoder_sha256":code,"database_sha256":file_hash(database),"database_bytes":database.stat().st_size,
                "completed_utc":iso(datetime.now(timezone.utc)),"elapsed_seconds":time.monotonic()-started,
                "reconciliation":reconciliation,"counts":counts,"bronze_integrity":integrity,"reused":False}
        publish(output/"decode.json",encoded(result))
        return {**result,"database":str(database)}
    finally:
        conn.close()
        (output/".decode.lock").unlink()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset",type=Path)
    args=parser.parse_args(argv)
    try:
        print(json.dumps(decode(args.dataset),indent=2))
    except (HistoricalError,OSError,ValueError,sqlite3.Error):
        parser.exit(1,"Historical decoding stopped; preserve partial output and inspect offline integrity/reconciliation.\n")


if __name__ == "__main__":
    main()
