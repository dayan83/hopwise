"""Bounded historical Bronze plans and immutable local copies; offline by default.

Only the optional explicit S3 reader uses AWS CLI read APIs. No live feed client,
environment secrets, runtime control or collection activation is imported here.
"""
import argparse
import base64
from collections import Counter
import csv
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
import zlib

from data_collection.cloud.bronze import FEEDS, iso
from data_collection.deployment.static import file_hash

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = ROOT / "data_collection/local_data/historical_bronze"
MAX_PAYLOAD = 5 * 1024 * 1024
MAX_OBJECTS = 12000
MAX_BYTES = 80 * 1024 * 1024
EVIDENCE = ("bound-window.json", "capture-audit.json", "slot-reconciliation.csv",
            "dynamodb-items.json", "missing-slot-reconciliation.json", "source-quality.json")
PLAN_INPUTS = (*EVIDENCE, "all-manifests.json", "capture-listing.json", "raw-listing.json")


class HistoricalError(ValueError):
    """Fixed categories only: never export AWS stderr or credential details."""


def require(condition, code):
    if not condition:
        raise HistoricalError(code)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def instant(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(result.utcoffset() is not None, "aware_timestamp_required")
    return result.astimezone(timezone.utc)


def safe_path(root, key):
    require(isinstance(key, str) and key and "\\" not in key and ":" not in key,
            "unsafe_object_key")
    require(not PurePosixPath(key).is_absolute() and all(p not in {"", ".", ".."} for p in key.split("/")),
            "unsafe_object_key")
    result = Path(root).joinpath(*key.split("/"))
    require(result.resolve().is_relative_to(Path(root).resolve()), "unsafe_object_key")
    return result


def publish(path, body):
    """Publish new bytes atomically; an existing different object is an error."""
    path = Path(path)
    if path.exists():
        require(path.read_bytes() == body, "existing_content_conflict")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".historical-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        # One writer holds the dataset lock. Never replace verified data.
        require(not path.exists(), "concurrent_writer")
        Path(name).replace(path)
    finally:
        Path(name).unlink(missing_ok=True)
    return True


def raw_payload(body, item):
    require(len(body) == item["bytes"], "compressed_size_mismatch")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
            payload = stream.read(MAX_PAYLOAD + 1)
    except (OSError, EOFError, zlib.error):
        raise HistoricalError("corrupt_gzip") from None
    require(len(payload) <= MAX_PAYLOAD and len(payload) == item["payload_bytes"], "payload_size_mismatch")
    require(sha256(payload).hexdigest() == item["payload_sha256"], "payload_checksum_mismatch")
    return payload


def validate_manifest(key, m, window):
    require(m.get("manifest_schema_version") == "2.0" and m.get("feed_name") in FEEDS, "unsupported_manifest")
    slot = int(instant(m["slot_utc"]).timestamp())
    start, end, grace = (instant(window[k]) for k in ("start_utc", "end_utc", "grace_utc"))
    require(slot % 30 == 0 and start.timestamp() <= slot <= end.timestamp(), "out_of_window_slot")
    identity = sha256(f"{slot}:{m['feed_name']}".encode()).hexdigest()
    expected = f"bronze/captures/{datetime.fromtimestamp(slot, timezone.utc).strftime('year=%Y/month=%m/day=%d/hour=%H')}/{identity}.json"
    require(key == expected and m.get("manifest_key") == key and m.get("capture_id") == identity,
            "capture_identity_mismatch")
    started = instant(m["started_at_utc"])
    require(start <= started <= grace and started.timestamp() >= slot, "out_of_window_capture")
    if m.get("captured_at_utc") is not None:
        require(started <= instant(m["captured_at_utc"]) <= grace, "out_of_window_capture")
    require(type(m.get("http_attempts")) is int and m["http_attempts"] in {0, 1}, "invalid_attempt_count")
    require(m.get("status") in {"success", "partial", "failed"}, "invalid_capture_status")
    if m.get("raw_key") is None:
        require(m["status"] == "failed" and m.get("decode_outcome") == "not_attempted"
                and all(m.get(k) is None for k in ("payload_sha256", "payload_bytes", "compressed_bytes")),
                "inconsistent_failed_capture")
    else:
        digest = m.get("payload_sha256")
        require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest), "invalid_payload_hash")
        require(m["raw_key"] == f"bronze/raw/{m['feed_name']}/sha256={digest[:2]}/{digest}.pb.gz"
                and m.get("compression") == "gzip" and m.get("http_status") == 200
                and m.get("fetch_outcome") == "success", "inconsistent_raw_reference")
        require(type(m["payload_bytes"]) is int and 0 <= m["payload_bytes"] <= MAX_PAYLOAD
                and type(m["compressed_bytes"]) is int and 0 < m["compressed_bytes"] <= MAX_PAYLOAD,
                "invalid_payload_size")
    return slot


def plan(audit_dir):
    """Adapt the existing protected receipt audit into a finite exact-key plan."""
    source = Path(audit_dir)
    protected = read_json(source / "EVIDENCE_SHA256.json")
    for name in PLAN_INPUTS:
        require(name in protected and file_hash(source / name) == protected[name], "audit_integrity_mismatch")
    bounds = read_json(source / "bound-window.json")["plan"]
    window = {"start_utc": iso(instant(bounds["start_utc"])), "end_utc": iso(instant(bounds["end_utc"])),
              "grace_utc": iso(instant(bounds["last_possible_fresh_delivery_utc"]))}
    start, end = (int(instant(window[k]).timestamp()) for k in ("start_utc", "end_utc"))
    require(start % 30 == 0 and end >= start and end - start < 86400, "window_limit")
    slots = list(range(start, end + 1, 30))
    require(len(slots) == bounds["max_unique_slots"] <= 2880, "slot_limit")
    audit = read_json(source / "capture-audit.json")
    require(audit["unresolved_reads"] == 0 and not audit["uncertain_receipts"]
            and not audit["receipt_manifest_mismatches"] and not audit["boundary_findings"]
            and not audit["missing_raw_keys"], "unreconciled_source_audit")
    all_manifests = read_json(source / "all-manifests.json")
    listing = {r["Key"]: r for r in read_json(source / "capture-listing.json")}
    raw_listing = {r["Key"]: r for r in read_json(source / "raw-listing.json")}
    selected, objects, excluded = {}, {}, 0
    for key, m in all_manifests.items():
        if not start <= instant(m["slot_utc"]).timestamp() <= end:
            excluded += 1
            continue
        validate_manifest(key, m, window)
        require(key in listing, "missing_manifest_listing")
        info = listing[key]
        item = {"key": key, "kind": "manifest", "bytes": info["Size"], "etag": info.get("ETag"),
                "version_id": info.get("VersionId"), "semantic_sha256": sha256(encoded(m)).hexdigest(),
                "source_path": f"manifests/{m['capture_id']}.json"}
        selected[key] = m
        objects[key] = item
        if m["raw_key"] is not None:
            raw = m["raw_key"]
            require(raw in raw_listing and raw_listing[raw]["Size"] == m["compressed_bytes"], "raw_listing_mismatch")
            item = {"key": raw, "kind": "raw", "feed": m["feed_name"], "bytes": m["compressed_bytes"],
                    "payload_bytes": m["payload_bytes"], "payload_sha256": m["payload_sha256"],
                    "etag": raw_listing[raw].get("ETag"), "version_id": raw_listing[raw].get("VersionId"),
                    "source_path": f"raw/{m['feed_name']}/{m['payload_sha256']}.pb.gz"}
            require(raw not in objects or objects[raw] == item, "conflicting_raw_references")
            objects[raw] = item
    require(len(selected) == audit["durable_manifests"] and len(selected) > 0, "manifest_count_mismatch")
    raws = [v for v in objects.values() if v["kind"] == "raw"]
    require(len(raws) == audit["distinct_referenced_raw_snapshots"], "raw_count_mismatch")
    require(sum(v["bytes"] for v in raws) == audit["compressed_raw_bytes_unique"]
            and sum(v["bytes"] for v in objects.values() if v["kind"] == "manifest") == audit["manifest_storage_bytes"],
            "audit_byte_mismatch")
    require(len(objects) <= MAX_OBJECTS and sum(v["bytes"] for v in objects.values()) <= MAX_BYTES, "retrieval_bounds")
    attempts = sum(m["http_attempts"] for m in selected.values())
    require(attempts == audit["exact_http_attempts"] == audit["known_http_attempts"], "attempt_count_mismatch")
    receipts = read_json(source / "dynamodb-items.json")
    with (source / "slot-reconciliation.csv").open(encoding="utf-8-sig", newline="") as stream:
        slot_rows = list(csv.DictReader(stream))
    require([int(r["slot"]) for r in slot_rows] == slots, "slot_reconciliation_mismatch")
    counts = Counter(int(instant(m["slot_utc"]).timestamp()) for m in selected.values())
    by_pair = {(int(instant(m["slot_utc"]).timestamp()), m["feed_name"]): m for m in selected.values()}
    require(len(by_pair) == len(selected), "duplicate_slot_feed")
    missing = {r["slot"] for r in read_json(source / "missing-slot-reconciliation.json")
               if r["status"] == "busy_or_rate_limited" and r["attempted_feeds"] == 0
               and r["rate_predicate_not_yet_satisfied"]}
    for row in slot_rows:
        slot = int(row["slot"])
        require(int(row["durable_manifests"]) == counts[slot] and counts[slot] in {0, 2}, "slot_capture_mismatch")
        if counts[slot] == 0:
            require(slot in missing and row["worker_status"] == "busy_or_rate_limited"
                    and int(row["http_attempts"]) == 0, "unexplained_missing_slot")
        for feed in FEEDS:
            m = by_pair.get((slot, feed))
            receipt = receipts.get(f"slot#{slot}#{feed}")
            if m is not None:
                require(receipt is not None and json.loads(receipt["receipt"]["S"]) == m, "receipt_mismatch")
            else:
                require(receipt is None, "unexpected_receipt")
    require(audit["expected_slots"] == len(slots) and len(missing) == len(slots) - audit["paired_slots"], "slot_count_mismatch")
    expected = {"slots": len(slots), "manifests": len(selected), "http_attempts": attempts,
                "decodes": sum(m["decode_outcome"] == "success" for m in selected.values()),
                "raw_objects": len(raws), "raw_references": sum(m["raw_key"] is not None for m in selected.values()),
                "rate_gate_rejections": len(missing), "raw_bytes": sum(v["bytes"] for v in raws),
                "manifest_bytes": audit["manifest_storage_bytes"], "per_feed": audit["per_feed"]}
    result = {"schema_version": "1.0", "window": window, "source_run_id": source.parent.name,
              "source_audit": str(source.resolve()), "source_protected_sha256": file_hash(source / "EVIDENCE_SHA256.json"),
              "evidence_hashes": {name: protected[name] for name in EVIDENCE}, "expected": expected,
              "excluded_manifests": excluded, "objects": sorted(objects.values(), key=lambda v: v["key"])}
    result["dataset_id"] = "bronze_" + sha256(encoded(result)).hexdigest()[:20]
    return result


def check_object(body, item):
    require(len(body) == item["bytes"], "object_size_mismatch")
    if item["kind"] == "raw":
        raw_payload(body, item)
    else:
        require(sha256(encoded(json.loads(body))).hexdigest() == item["semantic_sha256"], "manifest_content_mismatch")


class S3Reader:
    """Explicit exact-object AWS CLI reads. No listing, writes, retries or SDK dependency."""
    def __init__(self, profile, bucket):
        require(profile and bucket and re.fullmatch(r"[a-z0-9.-]{3,63}", bucket), "s3_configuration")
        self.profile, self.bucket = profile, bucket
        identity = self._run("sts", "get-caller-identity")
        require(not identity.get("Arn", "").endswith(":root") and identity.get("Arn"), "non_root_identity_required")

    def _run(self, *args):
        env = dict(os.environ, AWS_MAX_ATTEMPTS="1", AWS_PAGER="")
        result = subprocess.run(["aws", *args, "--profile", self.profile, "--region", "ap-southeast-2",
                                 "--output", "json", "--no-cli-pager"], capture_output=True, env=env, timeout=120)
        if result.returncode:
            # Do not echo raw provider diagnostics. Preserve only a bounded known category.
            denied = b"AccessDenied" in result.stderr
            raise HistoricalError("s3_read_access_denied" if denied else "aws_read_failed")
        return json.loads(result.stdout or b"{}")

    def get(self, item):
        args = ["--bucket", self.bucket, "--key", item["key"]]
        if item.get("version_id"):
            args += ["--version-id", item["version_id"]]
        if item.get("etag"):
            args += ["--if-match", item["etag"]]
        head = self._run("s3api", "head-object", *args)
        require(head["ContentLength"] == item["bytes"], "remote_size_mismatch")
        # Pin version/ETag after HEAD, so later provider changes fail rather than replace history.
        if not item.get("version_id") and head.get("VersionId"):
            args += ["--version-id", head["VersionId"]]
        if not item.get("etag") and head.get("ETag"):
            args += ["--if-match", head["ETag"]]
        with tempfile.TemporaryDirectory(prefix="hopwise-read-") as temp:
            path = Path(temp) / "object"
            metadata = self._run("s3api", "get-object", *args, str(path))
            body = path.read_bytes()
        if metadata.get("ChecksumSHA256") and metadata.get("ChecksumType", "FULL_OBJECT") == "FULL_OBJECT":
            require(base64.b64encode(sha256(body).digest()).decode() == metadata["ChecksumSHA256"], "remote_checksum_mismatch")
        return body, {"version_id": metadata.get("VersionId"), "etag": metadata.get("ETag")}


def retrieve(p, root=DEFAULT_ROOT, *, reader=None):
    """Resume verified local reuse, reading only missing exact keys if explicitly enabled."""
    started = time.monotonic()
    dataset = safe_path(root, p["dataset_id"])
    dataset.mkdir(parents=True, exist_ok=True)
    lock = dataset / ".retrieve.lock"
    try:
        handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise HistoricalError("dataset_busy_or_interrupted_lock") from None
    os.close(handle)
    try:
        expected_keys = {item["key"] for item in p["objects"]}
        existing_keys = {f.relative_to(dataset / "bronze").as_posix()
                         for f in (dataset / "bronze").rglob("*") if f.is_file()}
        require(existing_keys <= expected_keys, "unexpected_local_bronze_objects")
        publish(dataset / "plan.json", encoded(p))
        old = read_json(dataset / "inventory.json") if (dataset / "inventory.json").exists() else None
        previous = {r["key"]: r for r in old["objects"]} if old else {}
        records, copied, downloaded, reused, network_bytes = [], 0, 0, 0, 0
        for item in p["objects"]:
            target = safe_path(dataset / "bronze", item["key"])
            source = safe_path(p["source_audit"], item["source_path"])
            metadata = {"version_id": item.get("version_id"), "etag": item.get("etag")}
            if target.exists():
                body = target.read_bytes()
                if item["key"] in previous:
                    require(sha256(body).hexdigest() == previous[item["key"]]["compressed_sha256"], "local_checksum_mismatch")
                reused += 1
            elif source.exists():
                body = source.read_bytes()
                copied += 1
            elif reader is not None:
                body, metadata = reader.get(item)
                downloaded += 1
                network_bytes += len(body)
            else:
                raise HistoricalError("local_object_missing_explicit_s3_read_required")
            check_object(body, item)
            publish(target, body)
            prior = previous.get(item["key"])
            records.append(prior or {"key": item["key"], "bytes": len(body), "compressed_sha256": sha256(body).hexdigest(),
                "retrieved_or_reused_at_utc": iso(datetime.now(timezone.utc)),
                "source": "existing_local_audit" if source.exists() else "s3", **metadata})
        for name, checksum in p["evidence_hashes"].items():
            source = safe_path(p["source_audit"], name)
            require(file_hash(source) == checksum, "audit_integrity_mismatch")
            publish(dataset / "evidence" / name, source.read_bytes())
        inventory = {"schema_version": "1.0", "dataset_id": p["dataset_id"], "plan_sha256": sha256(encoded(p)).hexdigest(),
                     "objects": records, "complete": True}
        publish(dataset / "inventory.json", encoded(inventory))
        result = {"dataset": str(dataset), "copied": copied, "reused": reused, "downloaded": downloaded,
                  "network_bytes": network_bytes, "elapsed_seconds": time.monotonic() - started}
        publish(dataset / "retrievals" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json"), encoded(result))
        return result
    finally:
        lock.unlink()


def verify(dataset):
    dataset = Path(dataset)
    p, inventory = read_json(dataset / "plan.json"), read_json(dataset / "inventory.json")
    require(inventory["complete"] and inventory["plan_sha256"] == sha256(encoded(p)).hexdigest(), "inventory_plan_mismatch")
    indexed = {r["key"]: r for r in inventory["objects"]}
    require(len(indexed) == len(inventory["objects"]) == len(p["objects"]), "inventory_object_mismatch")
    existing_keys = {f.relative_to(dataset / "bronze").as_posix()
                     for f in (dataset / "bronze").rglob("*") if f.is_file()}
    require(existing_keys == {item["key"] for item in p["objects"]}, "unexpected_or_missing_local_bronze_objects")
    for item in p["objects"]:
        body = safe_path(dataset / "bronze", item["key"]).read_bytes()
        require(item["key"] in indexed and sha256(body).hexdigest() == indexed[item["key"]]["compressed_sha256"], "local_checksum_mismatch")
        check_object(body, item)
    for name, checksum in p["evidence_hashes"].items():
        require(file_hash(dataset / "evidence" / name) == checksum, "audit_integrity_mismatch")
    return {"dataset_id": p["dataset_id"], "integrity": "verified", **{k:v for k,v in p["expected"].items() if k != "per_feed"}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    planning = sub.add_parser("plan")
    planning.add_argument("--audit-dir", required=True, type=Path)
    planning.add_argument("--output", required=True, type=Path)
    retrieval = sub.add_parser("retrieve")
    retrieval.add_argument("--plan", required=True, type=Path)
    retrieval.add_argument("--allow-s3-read", action="store_true")
    retrieval.add_argument("--profile")
    retrieval.add_argument("--bucket")
    checking = sub.add_parser("verify")
    checking.add_argument("dataset", type=Path)
    sub.add_parser("list")
    args = parser.parse_args(argv)
    require(args.root.resolve().is_relative_to(ROOT / "data_collection/local_data"), "ignored_root_required")
    try:
        if args.command == "plan":
            require(args.output.resolve().is_relative_to(ROOT / "data_collection/local_data"), "ignored_output_required")
            result = plan(args.audit_dir)
            publish(args.output, encoded(result))
            result = {k:v for k,v in result.items() if k != "objects"}
        elif args.command == "retrieve":
            p = read_json(args.plan)
            # Recompute from protected evidence before permitting even an exact-key read.
            require(p == plan(p["source_audit"]), "plan_changed_or_untrusted")
            require(args.allow_s3_read or not (args.profile or args.bucket), "explicit_s3_read_required")
            reader = S3Reader(args.profile, args.bucket) if args.allow_s3_read else None
            result = retrieve(p, args.root, reader=reader)
        elif args.command == "verify":
            result = verify(args.dataset)
        else:
            result = [{"dataset": str(p.parent), "complete": read_json(p)["complete"]}
                      for p in sorted(args.root.glob("*/inventory.json"))]
    except (HistoricalError, OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, "Historical operation stopped: " + (str(error) if isinstance(error, HistoricalError) else "invalid_or_unavailable_local_evidence") + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
