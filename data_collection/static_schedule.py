"""Offline inspection of original static GTFS ZIPs; no extraction or live calls.

Validation is intentionally scoped to a usable timetable/join foundation, not a
replacement for the full MobilityData GTFS validator. Absence is never zero delay.
"""

from collections import Counter, defaultdict
from contextlib import contextmanager
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import io
from pathlib import PurePosixPath
import re
import shutil
import stat
import tempfile
import zipfile

from data_collection.service_time import service_time_utc


MAX_MEMBER_BYTES = 512 * 1024 * 1024
MAX_EXPANDED_BYTES = 2 * 1024 * 1024 * 1024
TABLES = ("agency.txt", "routes.txt", "trips.txt", "stops.txt", "stop_times.txt",
          "calendar.txt", "calendar_dates.txt", "feed_info.txt", "shapes.txt")
REQUIRED = {
    "agency.txt": {"agency_name", "agency_timezone"},
    "routes.txt": {"route_id", "route_type"},
    "trips.txt": {"trip_id", "route_id", "service_id"},
    "stops.txt": {"stop_id"},
    "stop_times.txt": {"trip_id", "stop_id", "stop_sequence", "arrival_time", "departure_time"},
    "calendar.txt": {"service_id", "start_date", "end_date", "monday", "tuesday", "wednesday",
                     "thursday", "friday", "saturday", "sunday"},
    "calendar_dates.txt": {"service_id", "date", "exception_type"},
}


class StaticValidationError(ValueError):
    """Fixed reason code only; never echo untrusted filenames or records."""


def members(archive, *, check_sizes=True):
    """Reject traversal, Windows paths, symlinks, duplicates and oversized ZIPs."""
    rows = archive.infolist()
    if len(rows) > 2000 or check_sizes and sum(row.file_size for row in rows) > MAX_EXPANDED_BYTES:
        raise StaticValidationError("archive_expansion_limit")
    seen, result = set(), {}
    for row in rows:
        name = row.filename
        path = PurePosixPath(name)
        if (name != row.orig_filename or not name or "\\" in name or ":" in name or path.is_absolute()
                or any(part in {"", ".", ".."} for part in name.rstrip("/").split("/"))
                or any(ord(c) < 32 or ord(c) == 127 for c in name)
                or stat.S_ISLNK(row.external_attr >> 16) or row.flag_bits & 1
                or check_sizes and row.file_size > MAX_MEMBER_BYTES or name.casefold() in seen):
            raise StaticValidationError("unsafe_archive_member")
        seen.add(name.casefold())
        if not row.is_dir():
            result[name] = row
    return result


@contextmanager
def nested_zip(outer, member):
    """Seekable, bounded spool; member names never become filesystem paths."""
    with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as spool:
        with outer.open(member) as source:
            shutil.copyfileobj(source, spool, length=1024 * 1024)
        spool.seek(0)
        with zipfile.ZipFile(spool) as inner:
            yield inner


def rows(archive, name, *, required=()):
    with archive.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
        reader = csv.DictReader(text)
        if (not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames)
                or not set(required).issubset(reader.fieldnames)):
            raise StaticValidationError("missing_or_duplicate_columns")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise StaticValidationError("malformed_csv_row")
            yield row


def _pilot_routes(routes):
    # Actual source metadata, not hardcoded PTV/GTFS IDs or a folder number.
    return {line: [row for row in routes if row.get("route_short_name", "").strip().casefold() == line.casefold()
                  and row.get("route_type") in {"1", "2", "100", "400"}]
            for line in ("Belgrave", "Lilydale")}


def _is_metro(archive):
    # Unread bus/tram stop_times can legitimately be much larger. We inspect
    # only routes here; full size/CRC/table checks apply to the selected feed.
    names = members(archive, check_sizes=False)
    if "routes.txt" not in names:
        return False
    if names["routes.txt"].file_size > 8 * 1024 * 1024:
        raise StaticValidationError("route_metadata_size_limit")
    routes = list(rows(archive, "routes.txt", required=REQUIRED["routes.txt"]))
    return all(_pilot_routes(routes).values())


def metropolitan_member(outer, explicit=None):
    """Check all candidate members by metadata; ambiguity never selects folder 2."""
    names = members(outer)
    if explicit is not None:
        if explicit not in names or not explicit.lower().endswith(".zip"):
            raise StaticValidationError("invalid_metro_member")
        with nested_zip(outer, explicit) as inner:
            if not _is_metro(inner):
                raise StaticValidationError("metro_metadata_not_identified")
        return explicit
    if "routes.txt" in names:
        if not _is_metro(outer):
            raise StaticValidationError("metro_metadata_not_identified")
        return None  # A standalone metropolitan GTFS archive is also supported.
    candidates = []
    for name in names:
        if name.lower().endswith(".zip"):
            with nested_zip(outer, name) as inner:
                if _is_metro(inner):
                    candidates.append(name)
    if len(candidates) != 1:
        raise StaticValidationError("ambiguous_metro_members" if candidates else "metro_member_not_found")
    return candidates[0]


def gtfs_date(value):
    if not re.fullmatch(r"[0-9]{8}", value):
        raise StaticValidationError("invalid_service_date")
    return datetime.strptime(value, "%Y%m%d").date()


def service_dates(calendar, exceptions):
    """Inclusive weekdays plus explicit additions/removals; dates can have holes."""
    result = defaultdict(set)
    seen = set()
    for row in calendar:
        service = row["service_id"]
        if not service or service in seen:
            raise StaticValidationError("duplicate_or_missing_service_id")
        seen.add(service)
        start, end = gtfs_date(row["start_date"]), gtfs_date(row["end_date"])
        flags = [row[day] for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")]
        if end < start or (end - start).days > 3660 or any(x not in {"0", "1"} for x in flags):
            raise StaticValidationError("invalid_calendar")
        result[service]  # Retain defined services that have no operating dates.
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            if flags[day.weekday()] == "1":
                result[service].add(day)
    seen = set()
    for row in exceptions:
        service, day, kind = row["service_id"], gtfs_date(row["date"]), row["exception_type"]
        if not service or (service, day) in seen or kind not in {"1", "2"}:
            raise StaticValidationError("invalid_calendar_exception")
        seen.add((service, day))
        if kind == "1":
            result[service].add(day)
        else:
            result[service].discard(day)
    return dict(result)


def _unique(records, field):
    result = {}
    for row in records:
        key = row[field]
        if not key or key in result:
            raise StaticValidationError("duplicate_or_missing_identifier")
        result[key] = row
    return result


def _coverage(trips, services):
    counts = Counter()
    service_counts = Counter(row["service_id"] for row in trips)
    for service, count in service_counts.items():
        counts.update({day.isoformat(): count for day in services[service]})
    return {"first_service_date": min(counts, default=None), "last_service_date": max(counts, default=None),
            "active_trip_counts_by_date": dict(sorted(counts.items())),
            "qualification": "Calendar-compatible scheduled records, not complete operations or version-in-use evidence."}


@dataclass
class ScheduleIndex:
    summary: dict
    trips: dict
    services: dict

    def match(self, trip_id, *, route_id=None, service_date=None):
        """Exact identity/date compatibility only; never approximate or pick a version."""
        if service_date is not None and type(service_date) is not date:
            raise ValueError("service_date must be a date, not an inferred timestamp or string")
        row = self.trips.get(trip_id)
        if row is None:
            return {"status": "unmatched", "service_date_compatible": None}
        if route_id is not None and row["route_id"] != route_id:
            return {"status": "route_conflict", "service_date_compatible": None}
        active = service_date in self.services[row["service_id"]] if service_date is not None else None
        return {"status": "exact_trip_id", "service_id": row["service_id"],
                "route_id": row["route_id"], "direction_id": row.get("direction_id") or None,
                "service_date_compatible": active}


def inspect_feed(archive):
    names = members(archive)
    if any(name not in names for name in list(REQUIRED)[:5]) or not ({"calendar.txt", "calendar_dates.txt"} & names.keys()):
        raise StaticValidationError("missing_required_tables")
    if archive.testzip() is not None:
        raise StaticValidationError("zip_crc_failed")
    agencies = list(rows(archive, "agency.txt", required=REQUIRED["agency.txt"]))
    routes = _unique(rows(archive, "routes.txt", required=REQUIRED["routes.txt"]), "route_id")
    trips = _unique(rows(archive, "trips.txt", required=REQUIRED["trips.txt"]), "trip_id")
    stops = _unique(rows(archive, "stops.txt", required=REQUIRED["stops.txt"]), "stop_id")
    if not agencies or not routes or not trips or not stops:
        raise StaticValidationError("empty_required_table")
    timezones = sorted({row["agency_timezone"] for row in agencies})
    if len(timezones) != 1:
        raise StaticValidationError("ambiguous_agency_timezone")
    for zone in timezones:
        service_time_utc(gtfs_date("20261201"), "00:00:00", zone)
    calendar = list(rows(archive, "calendar.txt", required=REQUIRED["calendar.txt"])) if "calendar.txt" in names else []
    exceptions = list(rows(archive, "calendar_dates.txt", required=REQUIRED["calendar_dates.txt"])) if "calendar_dates.txt" in names else []
    services = service_dates(calendar, exceptions)
    if any(row["route_id"] not in routes or row["service_id"] not in services for row in trips.values()):
        raise StaticValidationError("trip_reference_missing")
    sequences = defaultdict(set)
    times_by_route = Counter()
    stop_times_count = after_midnight = 0
    for row in rows(archive, "stop_times.txt", required=REQUIRED["stop_times.txt"]):
        trip, sequence = row["trip_id"], row["stop_sequence"]
        if (trip not in trips or row["stop_id"] not in stops or not sequence.isascii() or not sequence.isdecimal()
                or int(sequence) in sequences[trip]):
            raise StaticValidationError("invalid_stop_time_reference_or_sequence")
        sequences[trip].add(int(sequence))
        for field in ("arrival_time", "departure_time"):
            if row[field]:
                # Reuse the project's elapsed-service-day/DST utility; no date is inferred.
                service_time_utc(gtfs_date("20261201"), row[field], timezones[0])
                after_midnight += int(row[field].split(":")[0]) >= 24
        stop_times_count += 1
        times_by_route[trips[trip]["route_id"]] += 1
    if set(sequences) != set(trips):
        raise StaticValidationError("trip_without_stop_times")
    counts = {"agency.txt": len(agencies), "routes.txt": len(routes), "trips.txt": len(trips),
              "stops.txt": len(stops), "stop_times.txt": stop_times_count,
              "calendar.txt": len(calendar) if "calendar.txt" in names else None,
              "calendar_dates.txt": len(exceptions) if "calendar_dates.txt" in names else None}
    info = list(rows(archive, "feed_info.txt")) if "feed_info.txt" in names else []
    counts["feed_info.txt"] = len(info) if "feed_info.txt" in names else None
    counts["shapes.txt"] = sum(1 for _ in rows(archive, "shapes.txt")) if "shapes.txt" in names else None
    tables = {}
    for name in TABLES:
        if name not in names:
            tables[name] = None
            continue
        digest = sha256()
        with archive.open(name) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        tables[name] = {"rows": counts[name], "bytes": names[name].file_size, "sha256": digest.hexdigest()}
    pilot = {}
    for line, selected in _pilot_routes(routes.values()).items():
        ids = {row["route_id"] for row in selected}
        selected_trips = [row for row in trips.values() if row["route_id"] in ids]
        pilot[line] = {"routes": selected, "unambiguous_route_metadata": len(selected) == 1,
                       "trip_count": len(selected_trips), "stop_time_count": sum(times_by_route[x] for x in ids),
                       "trip_ids_sha256": sha256("\n".join(sorted(row["trip_id"] for row in selected_trips)).encode()).hexdigest(),
                       "direction_counts": dict(Counter(row.get("direction_id") or "unknown" for row in selected_trips)),
                       "coverage": _coverage(selected_trips, services),
                       "selection_status": "metadata_census_not_new_owner_mapping_approval"}
    summary = {"tables": tables, "feed_info": info or None,
               "feed_version": info[0].get("feed_version") or None if len(info) == 1 else None,
               "agency_timezones": timezones, "coverage": _coverage(trips.values(), services),
               "pilot": pilot, "after_midnight_time_fields": after_midnight,
               "validation": {"usable": True, "checks": ["safe_members", "zip_crc", "required_tables_and_columns",
                   "unique_primary_ids", "trip_route_service_references", "stop_time_references_sequences_and_time_syntax",
                   "service_calendar_exceptions"], "scope": "Join-foundation checks, not full GTFS conformance or timetable completeness."}}
    return ScheduleIndex(summary, trips, services)


def inspect_archive(path, *, metro_member=None):
    with zipfile.ZipFile(path) as outer:
        members(outer)
        if outer.testzip() is not None:
            raise StaticValidationError("zip_crc_failed")
        member = metropolitan_member(outer, metro_member)
        if member is None:
            index = inspect_feed(outer)
        else:
            with nested_zip(outer, member) as inner:
                index = inspect_feed(inner)
        return member, index


def possible_versions(indexes, trip_id, *, route_id=None, service_date=None):
    """Report all exact compatible candidates; date coverage never selects a version."""
    candidates = [identity for identity, index in indexes.items()
                  if (match := index.match(trip_id, route_id=route_id, service_date=service_date))["status"] == "exact_trip_id"
                  and match["service_date_compatible"] is not False]
    return {"status": "ambiguous" if len(candidates) > 1 else "candidate_only" if candidates else "unmatched",
            "candidates": candidates, "version_in_use_established": False}
