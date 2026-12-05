"""Local, versioned static GTFS preservation. No AWS or realtime-feed operations.

Only `check --download` can use the network, for the fixed official public static
source. Imports/list/verify are offline and never load .env or credentials.
"""

import argparse
import csv
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import tempfile
import time
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4
import zipfile
import zlib

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from data_collection.deployment.static import file_hash
from data_collection.static_schedule import StaticValidationError, inspect_archive, members


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = ROOT / "data_collection/local_data/static_gtfs"
CATALOGUE = "https://opendata.transport.vic.gov.au/dataset/gtfs-schedule"
OFFICIAL_SOURCE = ("https://opendata.transport.vic.gov.au/dataset/3f4e292e-7f8a-4ffe-831f-1953be0fe448/"
                   "resource/8af7737c-5c9e-4022-aa98-911aa04370a7/download/gtfs.zip")
PUBLIC_HOSTS = {"opendata.transport.vic.gov.au", "data.ptv.vic.gov.au"}
MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
ATTRIBUTION = "Victoria Department of Transport and Planning; GTFS Schedule; CC BY 4.0"


class ArchiveError(ValueError):
    """Fixed category; no raw errors, authentication, payloads or private paths."""


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    schema_version: Literal["1.0"] = "1.0"
    archive_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    archive_bytes: int = Field(ge=0)
    first_observed_utc: AwareDatetime
    last_observed_utc: AwareDatetime
    source_url: str | None
    original_filename: str
    source_retrieved_at_utc: AwareDatetime | None = None
    provider_published_at_utc: AwareDatetime | None = None
    etag: str | None = None
    last_modified: str | None = None
    metro_member: str | None = None
    metro_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    metro_bytes: int | None = None
    gtfs: dict | None = None
    usable: bool
    validation_errors: list[str] = Field(default_factory=list)
    source_attribution: str = ATTRIBUTION
    source_catalogue_url: str = CATALOGUE

    @model_validator(mode="after")
    def consistent(self):
        if self.last_observed_utc < self.first_observed_utc:
            raise ValueError("Last observation precedes first observation")
        if self.usable and (self.metro_sha256 is None or self.gtfs is None or self.validation_errors):
            raise ValueError("Usable versions require validated metropolitan metadata")
        return self


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    schema_version: Literal["1.0"] = "1.0"
    observation_id: str
    observed_at_utc: AwareDatetime
    mode: Literal["local_import", "download", "conditional_check"]
    outcome: Literal["usable", "invalid", "not_modified", "unavailable"]
    archive_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    source_url: str | None
    source_retrieved_at_utc: AwareDatetime | None = None
    etag: str | None = None
    last_modified: str | None = None
    http_status: int | None = None
    http_requests: int = 0
    received_bytes: int = 0
    error_category: str | None = None
    evidence_sha256: list[str] = Field(default_factory=list)
    registry_relationship: dict | None = None


def safe_url(value):
    """Retain public origin/path, never userinfo, query parameters or fragments."""
    if value is None:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or any(ord(c) < 32 or ord(c) == 127 for c in value):
            return None
        host = parts.hostname + (f":{parts.port}" if parts.port else "")
        return urlunsplit(("https", host, parts.path, "", ""))
    except (TypeError, ValueError):
        return None


def _header(value):
    return value if isinstance(value, str) and len(value) <= 512 and all(32 <= ord(c) < 127 for c in value) else None


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)  # Only the new private staging file.


class StaticArchive:
    """Single-writer local store with immutable bytes and append-only observations.

    The per-version manifest is an atomic latest metadata index. Observation files
    preserve earlier retrieval metadata. An interrupted lock is not auto-cleared.
    """

    def __init__(self, root=DEFAULT_ROOT, *, clock=None):
        self.root = Path(root)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self):
        value = self.clock()
        if value.utcoffset() is None:
            raise ArchiveError("aware_clock_required")
        return value.astimezone(timezone.utc)

    @contextmanager
    def _writer(self):
        self.root.mkdir(parents=True, exist_ok=True)
        lock = self.root / ".archive.lock"
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ArchiveError("archive_busy_or_interrupted_lock") from None
        try:
            os.close(handle)
            yield
        finally:
            lock.unlink()

    def object_path(self, digest, *, evidence=False):
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ArchiveError("invalid_content_identity")
        return self.root / ("evidence" if evidence else "objects") / digest[:2] / (digest + (".json" if evidence else ".zip"))

    def _manifest_path(self, digest):
        self.object_path(digest)  # Validate before constructing any path.
        return self.root / "versions" / digest / "manifest.json"

    def manifest(self, digest):
        result = Manifest.model_validate(_json(self._manifest_path(digest)))
        if result.archive_sha256 != digest:
            raise ArchiveError("manifest_identity_mismatch")
        return result

    def _publish_bytes(self, source, *, evidence=False):
        staging = self.root / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(dir=staging, suffix=".tmp")
        temporary = Path(name)
        try:
            with os.fdopen(handle, "wb") as target:
                size, digest = 0, sha256()
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    size += len(chunk)
                    if size > MAX_ARCHIVE_BYTES:
                        raise ArchiveError("archive_size_limit")
                    target.write(chunk)
                    digest.update(chunk)
                target.flush()
                os.fsync(target.fileno())
            identity = digest.hexdigest()
            destination = self.object_path(identity, evidence=evidence)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                if file_hash(destination) != identity or destination.stat().st_size != size:
                    raise ArchiveError("existing_object_integrity_failure")
            else:
                temporary.replace(destination)
            return identity, size
        finally:
            temporary.unlink(missing_ok=True)

    def _record(self, observation):
        path = self.root / "observations" / (observation.observed_at_utc.strftime("%Y%m%dT%H%M%S%fZ_")
                                               + observation.observation_id + ".json")
        if path.exists():
            raise ArchiveError("observation_collision")
        _atomic_json(path, observation.model_dump(mode="json"))

    def observations(self):
        return [Observation.model_validate(_json(p)) for p in sorted((self.root / "observations").glob("*.json"))]

    def _ingest(self, path, *, source_url=None, retrieved_at=None, etag=None, last_modified=None,
                mode="local_import", http_requests=0, http_status=None, provenance=None, registry=None,
                metro_member=None, original_filename=None, revalidate=False):
        observed = self._now()
        with Path(path).open("rb") as stream:
            identity, size = self._publish_bytes(stream)
        destination = self.object_path(identity)
        cached = self._manifest_path(identity).exists()
        previous = None
        if cached:
            self.verify(identity)
            previous = manifest = self.manifest(identity)
        if not cached or revalidate:
            metadata, member, nested_identity, nested_size, errors = None, None, None, None, []
            try:
                member, index = inspect_archive(destination, metro_member=metro_member)
                metadata = index.summary
                if member is None:
                    nested_identity, nested_size = identity, size
                else:
                    with zipfile.ZipFile(destination) as outer, outer.open(member) as stream:
                        nested_identity, nested_size = self._publish_bytes(stream)
            except StaticValidationError as error:
                errors = [str(error)]
            except (ValueError, KeyError, OSError, UnicodeError, zipfile.BadZipFile, RuntimeError, csv.Error, zlib.error):
                errors = ["invalid_zip_or_gtfs"]
            manifest = Manifest(archive_sha256=identity, archive_bytes=size,
                first_observed_utc=previous.first_observed_utc if previous else observed, last_observed_utc=observed,
                source_url=safe_url(source_url), original_filename=(original_filename or Path(path).name)[:256],
                source_retrieved_at_utc=retrieved_at, etag=_header(etag), last_modified=_header(last_modified),
                metro_member=member, metro_sha256=nested_identity, metro_bytes=nested_size,
                gtfs=metadata, usable=not errors, validation_errors=errors)
        evidence = []
        if previous is not None and revalidate:
            # Preserve the exact earlier metadata/failed validation before
            # replacing its latest index; original observations remain untouched.
            with self._manifest_path(identity).open("rb") as stream:
                digest, _ = self._publish_bytes(stream, evidence=True)
                evidence.append(digest)
        for source in (provenance, registry):
            if source is not None:
                # Explicit local provenance only; never discover/read credentials.
                _json(source)
                with Path(source).open("rb") as stream:
                    digest, _ = self._publish_bytes(stream, evidence=True)
                    evidence.append(digest)
        relation = None
        if registry is not None:
            r = _json(registry)
            relation = {"registry_sha256": file_hash(registry),
                        "archive_hash_matches": r.get("schedule_sha256") == identity,
                        "metro_hash_matches": r.get("metro_sha256") == manifest.metro_sha256,
                        "static_feed_id_matches": r.get("static_feed_id") == "sha256:" + (manifest.metro_sha256 or ""),
                        "mapping_sha256": r.get("mapping_sha256"),
                        "qualification": "Local registry comparison, not a deployment change or independent AWS read."}
        observation = Observation(observation_id=uuid4().hex, observed_at_utc=observed, mode=mode,
            outcome="usable" if manifest.usable else "invalid", archive_sha256=identity,
            source_url=safe_url(source_url), source_retrieved_at_utc=retrieved_at, etag=_header(etag),
            last_modified=_header(last_modified), http_status=http_status, http_requests=http_requests,
            received_bytes=size if mode == "download" else 0, evidence_sha256=evidence, registry_relationship=relation)
        if not manifest.usable:
            observation.error_category = manifest.validation_errors[0]
        # Full original evidence is durable before the replaceable metadata index.
        self._record(observation)
        manifest = manifest.model_copy(update={"last_observed_utc": max(observed, manifest.last_observed_utc)})
        _atomic_json(self._manifest_path(identity), manifest.model_dump(mode="json"))
        return {"outcome": observation.outcome, "archive_sha256": identity, "usable": manifest.usable,
                "archive_bytes": size, "metro_sha256": manifest.metro_sha256, "new_version": not cached,
                "observation_id": observation.observation_id}

    def preserve(self, path, **kwargs):
        with self._writer():
            return self._ingest(path, **kwargs)

    def versions(self):
        result = []
        observations = self.observations()
        for path in sorted((self.root / "versions").glob("*/manifest.json")):
            item = self.manifest(path.parent.name).model_dump(mode="json")
            seen = [o for o in observations if o.archive_sha256 == item["archive_sha256"]]
            item["observation_count"] = len(seen)
            if seen:
                item["first_observed_utc"] = min(o.observed_at_utc for o in seen).isoformat()
                item["last_observed_utc"] = max(o.observed_at_utc for o in seen).isoformat()
            result.append(item)
        return sorted(result, key=lambda x: x["first_observed_utc"])

    def verify(self, digest):
        m = self.manifest(digest)
        for identity, size in ((digest, m.archive_bytes), (m.metro_sha256, m.metro_bytes)):
            if identity is None:
                continue
            path = self.object_path(identity)
            if not path.exists() or path.stat().st_size != size or file_hash(path) != identity:
                raise ArchiveError("archive_checksum_mismatch")
        if m.usable:
            with zipfile.ZipFile(self.object_path(digest)) as outer:
                members(outer)
                if outer.testzip() is not None:
                    raise ArchiveError("zip_crc_failed")
                if m.metro_member is not None:
                    with outer.open(m.metro_member) as stream:
                        digest_from_member = sha256()
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            digest_from_member.update(chunk)
                    if digest_from_member.hexdigest() != m.metro_sha256:
                        raise ArchiveError("nested_checksum_mismatch")
            with zipfile.ZipFile(self.object_path(m.metro_sha256)) as inner:
                members(inner)
                if inner.testzip() is not None:
                    raise ArchiveError("zip_crc_failed")
        evidence = {identity for item in self.observations() if item.archive_sha256 == digest
                    for identity in item.evidence_sha256}
        for identity in evidence:
            path = self.object_path(identity, evidence=True)
            if not path.exists() or file_hash(path) != identity:
                raise ArchiveError("provenance_checksum_mismatch")
        return {"archive_sha256": digest, "integrity": "verified", "usable": m.usable}

    def check(self, *, download=False, client=None, monotonic=time.monotonic):
        if download is not True:
            raise ArchiveError("explicit_download_opt_in_required")
        with self._writer():
            return self._check(client=client, monotonic=monotonic)

    def _check(self, *, client, monotonic):
        previous = [o for o in self.observations() if o.source_url == OFFICIAL_SOURCE
                    and o.outcome in {"usable", "not_modified"} and self.manifest(o.archive_sha256).usable]
        latest = max(previous, key=lambda x: x.observed_at_utc) if previous else None
        headers = {"Accept": "application/zip", "Accept-Encoding": "identity"}
        if latest:
            self.verify(latest.archive_sha256)
            if latest.etag:
                headers["If-None-Match"] = latest.etag
            elif latest.last_modified:
                headers["If-Modified-Since"] = latest.last_modified
        requests, status, received = 0, None, 0
        started = monotonic()
        own = httpx.Client(verify=ssl.create_default_context(), trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(30.0, connect=10.0)) if client is None else client
        try:
            with own if client is None else nullcontext(own):
                url = OFFICIAL_SOURCE
                for _ in range(3):  # At most three HTTP requests, no retries.
                    if safe_url(url) != url or urlsplit(url).hostname not in PUBLIC_HOSTS:
                        raise ArchiveError("unexpected_static_redirect")
                    requests += 1
                    with own.stream("GET", url, headers=headers) as response:
                        status = response.status_code
                        etag, modified = _header(response.headers.get("ETag")), _header(response.headers.get("Last-Modified"))
                        if status in {301, 302, 303, 307, 308}:
                            url = str(response.url.join(response.headers.get("Location", "")))
                            continue
                        if status == 304:
                            if latest is None:
                                raise ArchiveError("unexpected_not_modified")
                            observation = Observation(observation_id=uuid4().hex, observed_at_utc=self._now(),
                                mode="conditional_check", outcome="not_modified", archive_sha256=latest.archive_sha256,
                                source_url=OFFICIAL_SOURCE, etag=etag or latest.etag,
                                last_modified=modified or latest.last_modified, http_status=304, http_requests=requests)
                            self._record(observation)
                            m = self.manifest(latest.archive_sha256)
                            m = m.model_copy(update={"last_observed_utc": max(m.last_observed_utc, observation.observed_at_utc)})
                            _atomic_json(self._manifest_path(m.archive_sha256), m.model_dump(mode="json"))
                            return {"outcome": "not_modified", "archive_sha256": latest.archive_sha256,
                                    "http_status": 304, "http_requests": requests, "received_bytes": 0}
                        if status != 200:
                            raise ArchiveError("static_source_http_error")
                        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                            raise ArchiveError("unexpected_content_encoding")
                        staging = self.root / "staging"
                        staging.mkdir(exist_ok=True)
                        handle, name = tempfile.mkstemp(dir=staging, suffix=".tmp")
                        path = Path(name)
                        try:
                            with os.fdopen(handle, "wb") as stream:
                                for chunk in response.iter_bytes(chunk_size=1024 * 1024):
                                    received += len(chunk)
                                    if received > MAX_ARCHIVE_BYTES or monotonic() - started > 300:
                                        raise ArchiveError("download_size_or_time_limit")
                                    stream.write(chunk)
                            result = self._ingest(path, source_url=OFFICIAL_SOURCE, retrieved_at=self._now(),
                                mode="download", etag=etag, last_modified=modified, http_status=200,
                                http_requests=requests, original_filename="gtfs.zip")
                            return {**result, "http_status": status, "http_requests": requests,
                                    "received_bytes": received, "elapsed_seconds": monotonic() - started}
                        finally:
                            path.unlink(missing_ok=True)
                raise ArchiveError("static_redirect_limit")
        except (ArchiveError, httpx.HTTPError) as error:
            category = str(error) if isinstance(error, ArchiveError) else "static_source_network_error"
            observation = Observation(observation_id=uuid4().hex, observed_at_utc=self._now(), mode="conditional_check",
                outcome="unavailable", source_url=OFFICIAL_SOURCE, http_status=status,
                http_requests=requests, received_bytes=received, error_category=category)
            self._record(observation)
            return {"outcome": "unavailable", "http_status": status, "http_requests": requests, "error_category": category}


def compare(previous, current):
    def counts(m):
        return {k: v["rows"] if v else None for k, v in (m.gtfs or {}).get("tables", {}).items()}
    return {"archive_changed": previous.archive_sha256 != current.archive_sha256,
            "metro_changed": previous.metro_sha256 != current.metro_sha256,
            "previous_counts": counts(previous), "current_counts": counts(current),
            "previous_pilot": (previous.gtfs or {}).get("pilot"), "current_pilot": (current.gtfs or {}).get("pilot"),
            "version_in_use_established": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    imported = commands.add_parser("import", help="Preserve an existing local ZIP, fully offline")
    imported.add_argument("path", type=Path)
    imported.add_argument("--source-url")
    imported.add_argument("--retrieved-at", type=datetime.fromisoformat)
    imported.add_argument("--provenance", type=Path)
    imported.add_argument("--registry", type=Path)
    imported.add_argument("--metro-member")
    imported.add_argument("--revalidate", action="store_true", help="Recheck existing bytes, preserving the previous manifest as evidence")
    check = commands.add_parser("check", help="One bounded official static-source check; no automatic retry")
    check.add_argument("--download", action="store_true")
    listing = commands.add_parser("list")
    listing.add_argument("--details", action="store_true", help="Include full validated table/calendar metadata")
    verification = commands.add_parser("verify")
    verification.add_argument("--sha256")
    comparison = commands.add_parser("compare")
    comparison.add_argument("previous")
    comparison.add_argument("current")
    args = parser.parse_args(argv)
    if not any(args.root.resolve().is_relative_to(base) for base in [ROOT / "data_collection/local_data", ROOT / "local_data"]):
        parser.error("Use an ignored repository-local data directory for archival output")
    if args.command == "check" and not args.download:
        parser.error("Network disabled: checking the source requires explicit --download")
    if args.command == "import" and args.retrieved_at is not None and args.retrieved_at.utcoffset() is None:
        parser.error("--retrieved-at requires an explicit UTC offset; do not invent historical download times")
    store = StaticArchive(args.root)
    try:
        if args.command == "import":
            result = store.preserve(args.path, source_url=args.source_url, retrieved_at=args.retrieved_at,
                provenance=args.provenance, registry=args.registry, metro_member=args.metro_member, revalidate=args.revalidate)
        elif args.command == "check":
            result = store.check(download=args.download)
        elif args.command == "verify":
            result = [store.verify(row["archive_sha256"]) for row in store.versions()
                      if args.sha256 is None or row["archive_sha256"] == args.sha256]
            if args.sha256 is not None and not result:
                raise ArchiveError("unknown_archive_version")
        elif args.command == "compare":
            result = compare(store.manifest(args.previous), store.manifest(args.current))
        else:
            result = store.versions()
            if not args.details:
                result = [{**{key: row[key] for key in ("archive_sha256", "archive_bytes", "metro_sha256", "metro_bytes",
                           "first_observed_utc", "last_observed_utc", "source_retrieved_at_utc", "usable", "observation_count")},
                           "service_period": {key: (row.get("gtfs") or {}).get("coverage", {}).get(key)
                                              for key in ("first_service_date", "last_service_date")},
                           "validation_errors": row["validation_errors"]} for row in result]
    except (ValueError, OSError, KeyError, zipfile.BadZipFile):
        parser.exit(1, "Static archival operation failed; inspect input integrity, local permissions and any retained lock. No provider details exported.\n")
    print(json.dumps(result, indent=2, default=str))
    return 1 if isinstance(result, dict) and (result.get("outcome") in {"invalid", "unavailable"}) else 0


if __name__ == "__main__":
    raise SystemExit(main())
