"""Prepare a reviewed static upload plan locally. This module cannot upload."""

import argparse
import base64
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from data_collection.corridor import CorridorMapping


ROOT = Path(__file__).resolve().parents[2]


def file_hash(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare(*, mapping, provenance, archive, metro, output):
    """Verify existing approval and source hashes; never promote review status."""
    mapping, provenance, archive, metro, output = map(Path, (mapping, provenance, archive, metro, output))
    reviewed = json.loads(provenance.read_text(encoding="utf-8-sig"))
    value = CorridorMapping.from_file(mapping)
    if (reviewed.get("review_status") != "reviewed"
            or reviewed.get("approval_method") != "explicit_owner_message"
            or reviewed.get("approved_routes") != value.routes
            or reviewed.get("mapping_fingerprint") != value.fingerprint):
        raise ValueError("Existing explicit reviewed mapping approval is required")
    archive_sha, metro_sha = file_hash(archive), file_hash(metro)
    source = reviewed["source"]
    if (archive_sha != source["archive_sha256"] or metro_sha != source["nested_sha256"]
            or value.static_feed_id != "sha256:" + metro_sha):
        raise ValueError("Static source checksums/identity do not match reviewed provenance")
    periods = list(reviewed["per_line"].values())
    start = min(date.fromisoformat(line["calendar_envelope_start"]) for line in periods)
    end = max(date.fromisoformat(line["calendar_envelope_end"]) for line in periods)
    if end < start:
        raise ValueError("Invalid calendar envelope")
    registry = {"schema_version": "1.0", "review_status": "reviewed",
        "static_feed_id": value.static_feed_id, "mapping_sha256": value.fingerprint,
        "schedule_sha256": archive_sha, "metro_sha256": metro_sha,
        "reviewed_mapping_file_sha256": file_hash(mapping),
        "original_provenance_sha256": file_hash(provenance),
        "approved_routes": value.routes, "replacement_bus_exclusion": reviewed.get("replacement_bus_exclusion"),
        "valid_from": start.isoformat(), "valid_to": end.isoformat(),
        "downloaded_at_utc": source.get("downloaded_at_utc"), "feed_version": value.gtfs_feed_version,
        "source_catalogue": "https://opendata.transport.vic.gov.au/dataset/gtfs-schedule",
        "source_attribution": "Victoria Department of Transport and Planning; GTFS Schedule; CC BY 4.0",
        "approval_recorded_at_utc": reviewed.get("approval_recorded_at_utc")}
    output.mkdir(parents=True, exist_ok=False)
    registry_path = output / "registry.json"
    registry_path.write_text(json.dumps(registry, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    entries = []
    for path, kind in ((archive, "schedule"), (metro, "schedule"), (mapping, "mapping"),
                       (provenance, "provenance"), (registry_path, "provenance")):
        checksum = file_hash(path)
        entries.append({"local_path": path.resolve().as_posix(), "kind": kind,
            "key": f"bronze/static/sha256={checksum}/{kind}", "bytes": path.stat().st_size,
            "sha256": checksum, "checksum_base64": base64.b64encode(bytes.fromhex(checksum)).decode()})
    registry_sha = file_hash(registry_path)
    plan = {"schema_version": "1.0", "mode": "local-plan-only", "uploaded": False,
        "objects": entries, "parameters": {"StaticFeedId": value.static_feed_id,
        "MappingSha256": value.fingerprint, "StaticManifestSha256": registry_sha}}
    (output / "upload-plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("mapping", "provenance", "archive", "metro", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    paths = vars(args)
    if any(not path.resolve().is_relative_to(ROOT) for path in paths.values()):
        parser.error("Use repository-local source data and output paths")
    if not args.output.resolve().is_relative_to(ROOT / "data_collection/local_data"):
        parser.error("Static preparation output must stay in ignored data_collection/local_data")
    try:
        result = prepare(**paths)
    except (ValueError, KeyError, OSError):
        parser.exit(1, "Unable to prepare static plan: verify reviewed provenance, source hashes and a new output directory.\n")
    print(json.dumps({"uploaded": False, "objects": len(result["objects"]), "parameters": result["parameters"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
