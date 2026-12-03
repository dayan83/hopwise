"""Lossless full-feed objects and one manifest per attempt, suitable for later S3 keys.

Retention is a stop-on-limit policy, never an automatic deletion policy.
"""

from dataclasses import dataclass
from datetime import timedelta
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

from data_collection.config import CollectionError


@dataclass(frozen=True)
class RetentionPolicy:
    compression: str = "gzip"
    max_bytes: int = 1024 * 1024 * 1024
    max_captures: int = 10000
    max_age_days: int = 7
    max_payload_bytes: int = 8 * 1024 * 1024

    def __post_init__(self):
        if (self.compression not in {"gzip", "none"}
                or any(type(value) is not int or value < 1 for value in (
                    self.max_bytes, self.max_captures, self.max_age_days, self.max_payload_bytes))
                or self.max_payload_bytes > 32 * 1024 * 1024):
            raise CollectionError("configuration")


class RawSnapshotStore:
    def __init__(self, root, policy=None):
        self.root = Path(root)
        self.policy = policy or RetentionPolicy()

    def _atomic(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".capture-", delete=False) as stream:
                name = stream.name
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, path)
        finally:
            if name is not None and Path(name).exists():
                Path(name).unlink()  # Uncommitted temporary file only, never a previous capture.

    def save(self, metadata, payload=None):
        """Only successfully decoded protobufs get bodies; failures get metadata only."""
        try:
            if (not re.fullmatch(r"[a-f0-9]{32}", metadata.collection_id)
                    or not re.fullmatch(r"[a-f0-9]{32}", metadata.capture_id or "")):
                raise CollectionError("configuration")
            now = metadata.collection_started_utc
            manifest_key = Path("captures") / now.strftime("%Y/%m/%d") / (metadata.capture_id + "_" + metadata.feed_name + ".json")
            raw_key, body, body_path = None, b"", None
            if payload is not None:
                if (metadata.fetch_outcome != "success" or metadata.decode_outcome != "success"
                        or len(payload) > self.policy.max_payload_bytes
                        or sha256(payload).hexdigest() != metadata.payload_sha256):
                    raise CollectionError("storage")
                suffix = ".pb.gz" if self.policy.compression == "gzip" else ".pb"
                raw_key = Path("raw") / metadata.feed_name / metadata.payload_sha256[:2] / (metadata.payload_sha256 + suffix)
                body_path = self.root / raw_key
                body = gzip.compress(payload, mtime=0) if self.policy.compression == "gzip" else payload
                if len(body) > self.policy.max_payload_bytes + 65536:
                    raise CollectionError("payload_too_large")
                if body_path.exists():
                    if body_path.stat().st_size > self.policy.max_payload_bytes + 65536:
                        raise CollectionError("storage")
                    # Bounded decompression also protects later local replay from corrupt objects.
                    if self.read(raw_key.as_posix()) != payload:
                        raise CollectionError("storage")
                    body = b""
            manifest = metadata.model_dump(mode="json", exclude={"raw_snapshot_path", "capture_manifest_path",
                "records_retained", "duplicate_observations"})
            # These counters are calculated during the later SQLite transaction.
            # Omit them here rather than presenting an uncomputed zero as a fact.
            for name in ("pilot_measurements_seen_before", "pilot_measurements_checked"):
                manifest["quality"].pop(name, None)
            manifest.update(manifest_schema_version="1.0",
                normalized_storage_status="consult_sqlite_collection_record",
                raw_snapshot_path=raw_key.as_posix() if raw_key else None,
                compression=self.policy.compression if raw_key else None,
                source_attribution="Victoria Department of Transport and Planning; GTFS Realtime; CC BY 4.0",
                retention_policy={"max_bytes": self.policy.max_bytes, "max_captures": self.policy.max_captures,
                                  "max_age_days": self.policy.max_age_days, "on_limit": "stop_without_deletion"})
            manifest_bytes = json.dumps(manifest, sort_keys=True, indent=2).encode()
            files = list(self.root.rglob("*")) if self.root.exists() else []
            files = [path for path in files if path.is_file()]
            captures = [path for path in files if path.suffix == ".json" and "captures" in path.relative_to(self.root).parts]
            if len(captures) >= self.policy.max_captures or sum(path.stat().st_size for path in files) + len(body) + len(manifest_bytes) > self.policy.max_bytes:
                raise CollectionError("retention_limit")
            for path in captures:
                previous = json.loads(path.read_text(encoding="utf-8"))
                from datetime import datetime
                captured = datetime.fromisoformat(previous["collection_started_utc"].replace("Z", "+00:00"))
                if now - captured > timedelta(days=self.policy.max_age_days):
                    raise CollectionError("retention_limit")
            if (self.root / manifest_key).exists():
                raise CollectionError("storage")  # Never overwrite another attempt's manifest.
            if body and body_path is not None:
                self._atomic(body_path, body)
            self._atomic(self.root / manifest_key, manifest_bytes)
            return raw_key.as_posix() if raw_key else None, manifest_key.as_posix()
        except CollectionError:
            raise
        except Exception:
            raise CollectionError("storage") from None

    def read(self, key):
        """Verify lossless payloads at replay; callers compare SHA-256 with the manifest."""
        try:
            path = (self.root / key).resolve()
            if not path.is_relative_to(self.root.resolve()):
                raise ValueError
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rb") as stream:
                payload = stream.read(self.policy.max_payload_bytes + 1)
            if len(payload) > self.policy.max_payload_bytes:
                raise ValueError
            expected = path.name.split(".")[0]
            if not re.fullmatch(r"[a-f0-9]{64}", expected) or sha256(payload).hexdigest() != expected:
                raise ValueError
            return payload
        except Exception:
            raise CollectionError("storage") from None
