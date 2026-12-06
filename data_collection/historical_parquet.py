"""Batched, typed Parquet export of decoded Bronze observation tables, offline."""
import argparse
from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from data_collection.deployment.static import file_hash
from data_collection.historical import encoded, instant, publish, read_json, require

TABLES=("slots","captures","payloads","entities","trip_observations","stop_observations","vehicle_observations")


def export(database, *, batch_size=10000):
    require(type(batch_size) is int and 1 <= batch_size <= 50000,"parquet_batch_limit")
    database=Path(database).resolve()
    decoded=read_json(database.parent/"decode.json")
    require(file_hash(database)==decoded["database_sha256"],"decoded_output_changed")
    output=database.parent/"parquet"/("v1_"+file_hash(__file__)[:12])
    if output.exists():
        meta=read_json(output/"manifest.json")
        require(meta["database_sha256"]==decoded["database_sha256"],"parquet_input_changed")
        for item in meta["tables"].values():
            require(file_hash(output/item["file"])==item["sha256"],"parquet_content_changed")
        return {"directory":str(output),"reused":True,"tables":meta["tables"]}
    output.parent.mkdir(parents=True,exist_ok=True)
    partial=output.with_name("partial_"+uuid4().hex)
    partial.mkdir()
    started=time.monotonic()
    tables={}
    with sqlite3.connect(database.as_uri()+"?mode=ro",uri=True) as conn:
        for name in TABLES:
            columns=list(conn.execute(f"PRAGMA table_info({name})"))
            fields=[]
            for _,field,kind,*_ in columns:
                if field.endswith("_utc"):
                    dtype=pa.timestamp("us",tz="UTC")
                elif field=="service_date":
                    dtype=pa.date32()
                elif kind=="INTEGER" or field=="stale_measurement":
                    dtype=pa.int64()
                elif kind=="REAL" or field=="measurement_age_seconds":
                    dtype=pa.float64()
                else:
                    dtype=pa.string()
                fields.append(pa.field(field,dtype,nullable=True))
            schema=pa.schema(fields,metadata={b"dataset_id":decoded["dataset_id"].encode(),
                b"layer":b"decoded_bronze_intermediate",b"schema_version":b"1.0",
                b"source_database_sha256":decoded["database_sha256"].encode()})
            path=partial/(name+".parquet")
            cursor=conn.execute(f"SELECT * FROM {name}")
            count=0
            with pq.ParquetWriter(path,schema,compression="zstd") as writer:
                while rows:=cursor.fetchmany(batch_size):
                    arrays=[]
                    for i,field in enumerate(fields):
                        values=[r[i] for r in rows]
                        if pa.types.is_timestamp(field.type):
                            values=[instant(v) if v is not None else None for v in values]
                        elif pa.types.is_date32(field.type):
                            values=[date.fromisoformat(v) if v is not None else None for v in values]
                        arrays.append(pa.array(values,type=field.type))
                    writer.write_table(pa.Table.from_arrays(arrays,schema=schema))
                    count+=len(rows)
            require(count==decoded["counts"][name],"parquet_row_reconciliation")
            require(pq.ParquetFile(path).metadata.num_rows==count,"parquet_footer_reconciliation")
            tables[name]={"file":path.name,"rows":count,"bytes":path.stat().st_size,"sha256":file_hash(path),
                          "schema":[{"name":f.name,"type":str(f.type),"nullable":f.nullable} for f in fields]}
    meta={"schema_version":"1.0","dataset_id":decoded["dataset_id"],"database_sha256":decoded["database_sha256"],
          "decoder_inventory_sha256":decoded["inventory_sha256"],"exporter_sha256":file_hash(__file__),
          "pyarrow_version":pa.__version__,"tables":tables,"elapsed_seconds":time.monotonic()-started,
          "completed_utc":datetime.now(timezone.utc).isoformat(),"total_bytes":sum(v["bytes"] for v in tables.values())}
    publish(partial/"manifest.json",encoded(meta))
    require(not output.exists(),"concurrent_parquet_export")
    partial.rename(output)
    return {"directory":str(output),"reused":False,"elapsed_seconds":meta["elapsed_seconds"],
            "total_bytes":meta["total_bytes"],"tables":tables}


def main(argv=None):
    import json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    args=parser.parse_args(argv)
    result=export(args.database)
    print(json.dumps({**result,"tables":{k:{f:v for f,v in row.items() if f!="schema"} for k,row in result["tables"].items()}},indent=2))


if __name__=="__main__":
    main()
