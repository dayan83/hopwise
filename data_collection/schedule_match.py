"""Deterministic exact historical matching; no network, model or outcome inference."""
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
import json
import re
import zipfile
from zoneinfo import ZoneInfo

from data_collection.historical import instant, require
from data_collection.service_time import service_time_utc
from data_collection.static_schedule import ScheduleIndex, members, rows, service_dates

ZONE = "Australia/Melbourne"


def identity(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def seconds(value):
    if value is None or value == "":
        return None
    if not re.fullmatch(r"[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]", value):
        raise ValueError("invalid_gtfs_time")
    h, m, s = map(int, value.split(":"))
    return h * 3600 + m * 60 + s


@lru_cache(maxsize=65536)
def scheduled(day, value, zone, offset=0):
    return service_time_utc(day, value, zone) + timedelta(seconds=offset) if value else None


def consensus(values):
    """Missing in any candidate is not agreement with a supplied value."""
    values = list(values)
    if not values:
        return None, False
    same = all(value == values[0] for value in values)
    return (values[0] if same else None), not same


@dataclass(frozen=True)
class TripKey:
    trip_id: str | None
    route_id: str | None = None
    start_date: str | None = None
    service_date: str | None = None
    start_time: str | None = None
    direction_id: int | None = None
    relationship: str | None = None
    deleted: bool | None = False
    provenance_hash: str = ""
    reference_day: date | None = None

    @property
    def id(self):
        return identity(asdict(self))


@dataclass
class StaticVersion:
    archive_sha256: str
    metro_sha256: str
    index: ScheduleIndex
    stop_times: dict
    routes: dict = field(default_factory=dict)
    stops: dict = field(default_factory=dict)
    frequencies: dict = field(default_factory=dict)
    zone: str = ZONE
    provenance: dict = field(default_factory=dict)

    @classmethod
    def load(cls, store, manifest, wanted):
        """Read metadata once and retain only relevant exact trip stop patterns."""
        with zipfile.ZipFile(store.object_path(manifest.metro_sha256)) as archive:
            names = members(archive)
            agencies = list(rows(archive, "agency.txt"))
            zones = {r["agency_timezone"] for r in agencies}
            require(len(zones) == 1, "ambiguous_static_timezone")
            trips = {r["trip_id"]: r for r in rows(archive, "trips.txt") if r["trip_id"] in wanted}
            calendars = list(rows(archive, "calendar.txt")) if "calendar.txt" in names else []
            exceptions = list(rows(archive, "calendar_dates.txt")) if "calendar_dates.txt" in names else []
            services = service_dates(calendars, exceptions)
            route_data = {r["route_id"]: r for r in rows(archive, "routes.txt")}
            stop_data = {r["stop_id"]: r for r in rows(archive, "stops.txt")}
            patterns = {}
            for row in rows(archive, "stop_times.txt"):
                if row["trip_id"] in trips:
                    seq = int(row["stop_sequence"])
                    require(seq not in patterns.setdefault(row["trip_id"], {}), "duplicate_static_sequence")
                    patterns[row["trip_id"]][seq] = row
            frequencies = {}
            if "frequencies.txt" in names:
                for row in rows(archive, "frequencies.txt"):
                    if row["trip_id"] in trips:
                        frequencies.setdefault(row["trip_id"], []).append(row)
        prov = {"first_archived_utc": manifest.first_observed_utc,
                "source_retrieved_utc": manifest.source_retrieved_at_utc,
                "provider_published_utc": manifest.provider_published_at_utc,
                "earlier_local_provenance_utc": None, "earlier_provenance_sha256": None}
        for observation in store.observations():
            if observation.archive_sha256 != manifest.archive_sha256:
                continue
            for digest in observation.evidence_sha256:
                evidence = json.loads(store.object_path(digest, evidence=True).read_text(encoding="utf-8-sig"))
                source = evidence.get("source") or {}
                if (evidence.get("prepared_at_utc") and isinstance(source, dict)
                        and source.get("archive_sha256") == manifest.archive_sha256):
                    at = instant(evidence["prepared_at_utc"])
                    if prov["earlier_local_provenance_utc"] is None or at < prov["earlier_local_provenance_utc"]:
                        prov.update(earlier_local_provenance_utc=at, earlier_provenance_sha256=digest)
        return cls(manifest.archive_sha256, manifest.metro_sha256,
                   ScheduleIndex(manifest.gtfs, trips, services), patterns, route_data, stop_data,
                   frequencies, next(iter(zones)), prov)

    def first(self, trip_id):
        pattern = self.stop_times.get(trip_id, {})
        if not pattern:
            return None
        row = pattern[min(pattern)]
        departure = seconds(row.get("departure_time"))
        return departure if departure is not None else seconds(row.get("arrival_time"))

    def signature(self, trip_id, offset=0):
        result = []
        for seq, row in sorted(self.stop_times.get(trip_id, {}).items()):
            result.append((seq, row["stop_id"],
                None if seconds(row.get("arrival_time")) is None else seconds(row["arrival_time"]) + offset,
                None if seconds(row.get("departure_time")) is None else seconds(row["departure_time"]) + offset,
                row.get("pickup_type"), row.get("drop_off_type")))
        trip = self.index.trips[trip_id]
        return identity((trip["route_id"], trip.get("direction_id") or None, self.zone, result))

    @property
    def available_at(self):
        values = [self.provenance.get(k) for k in (
            "first_archived_utc", "source_retrieved_utc", "earlier_local_provenance_utc")]
        return min((v for v in values if v is not None), default=None)


class Matcher:
    def __init__(self, versions):
        require(bool(versions), "static_versions_required")
        self.versions = {v.archive_sha256: v for v in versions}
        self.trips, self.stops = {}, {}
        self.trip_cache_hits = self.stop_cache_hits = 0

    def resolve_trip(self, key):
        if key in self.trips:
            self.trip_cache_hits += 1
            return self.trips[key]
        notes = []
        invalid_date = False
        explicit = key.start_date is not None
        if explicit:
            try:
                require(bool(re.fullmatch(r"[0-9]{8}", key.start_date)), "invalid_explicit_service_date")
                dates = [datetime.strptime(key.start_date, "%Y%m%d").date()]
                if key.service_date is not None and key.service_date != dates[0].isoformat():
                    raise ValueError("decoded_service_date_conflict")
            except ValueError:
                dates, invalid_date = [], True
                notes.append("invalid_or_conflicting_explicit_service_date")
        elif key.reference_day is None:
            dates = []
            notes.append("missing_date_reference")
        else:
            maximum = max((seconds(row.get(name)) or 0
                for v in self.versions.values() for row in v.stop_times.get(key.trip_id, {}).values()
                for name in ("arrival_time", "departure_time")), default=0)
            dates = [key.reference_day - timedelta(days=i) for i in range(max(1, maximum // 86400) + 1)]
            dates.append(key.reference_day + timedelta(days=1))
            notes.append("bounded_inferred_service_date_candidates")
        if key.relationship is None:
            notes.append("implicit_scheduled_trip_relationship")
        if not explicit and key.service_date is not None:
            notes.append("decoded_date_without_source_confirmation")
        if key.route_id is None:
            notes.append("missing_reported_route_uses_exact_trip_identity")
        special = key.deleted or key.relationship not in {None, "SCHEDULED"}
        if special:
            notes.append("entity_deletion" if key.deleted else "non_scheduled_trip_relationship")
        candidates = []
        for v in self.versions.values():
            trip = v.index.trips.get(key.trip_id)
            for day in dates or [None]:
                hard, uncertain = [], []
                offset = 0
                if not key.trip_id:
                    hard.append("missing_trip_id")
                elif trip is None:
                    hard.append("unmatched_trip")
                if day is None:
                    hard.append("invalid_or_missing_service_date")
                if trip is not None:
                    check = v.index.match(key.trip_id, route_id=key.route_id, service_date=day)
                    if check["status"] == "route_conflict":
                        hard.append("route_conflict")
                    if day is not None and check.get("service_date_compatible") is False:
                        hard.append("service_date_inactive")
                    direction = trip.get("direction_id")
                    if key.direction_id is not None and direction not in {None, ""} and str(key.direction_id) != str(direction):
                        hard.append("direction_conflict")
                    try:
                        start = seconds(key.start_time)
                    except ValueError:
                        start = None
                        hard.append("invalid_reported_start_time")
                    frequencies = v.frequencies.get(key.trip_id, [])
                    if frequencies:
                        if start is None:
                            uncertain.append("missing_frequency_start_time")
                        else:
                            hits = []
                            for row in frequencies:
                                lo, hi, step = seconds(row["start_time"]), seconds(row["end_time"]), int(row["headway_secs"])
                                require(lo is not None and hi is not None and hi > lo and step > 0, "invalid_static_frequency")
                                if lo <= start < hi and (row.get("exact_times", "0") != "1" or (start - lo) % step == 0):
                                    hits.append(row)
                            if not hits:
                                hard.append("frequency_start_conflict")
                            elif len(hits) != 1 or hits[0].get("exact_times", "0") != "1":
                                uncertain.append("non_exact_or_ambiguous_frequency")
                            elif v.first(key.trip_id) is None:
                                uncertain.append("missing_static_template_start")
                            else:
                                offset = start - v.first(key.trip_id)
                    elif key.start_time is not None and not hard:
                        if v.first(key.trip_id) is None:
                            uncertain.append("unverifiable_static_start")
                        elif start != v.first(key.trip_id):
                            hard.append("start_time_conflict")
                eligibility = "ineligible" if hard else "unresolved" if uncertain else "eligible"
                candidates.append({"candidate_id": identity((key.id, v.archive_sha256, day, offset)),
                    "match_id": key.id, "archive_sha256": v.archive_sha256, "metro_sha256": v.metro_sha256,
                    "service_date": day, "eligibility": eligibility, "reasons": hard + uncertain,
                    "static_trip_id": trip["trip_id"] if trip else None,
                    "static_route_id": trip["route_id"] if trip else None,
                    "static_service_id": trip["service_id"] if trip else None,
                    "static_start_seconds":v.first(key.trip_id) if trip else None,
                    "static_route_name":v.routes.get(trip["route_id"],{}).get("route_short_name") if trip else None,
                    "static_route_long_name":v.routes.get(trip["route_id"],{}).get("route_long_name") if trip else None,
                    "static_trip_headsign":trip.get("trip_headsign") if trip else None,
                    "static_direction_id": int(trip["direction_id"]) if trip and trip.get("direction_id") in {"0", "1"} else None,
                    "template_offset_seconds": offset,
                    "pattern_sha256": v.signature(key.trip_id, offset) if trip and eligibility == "eligible" else None,
                    "local_available_utc": v.available_at,
                    "first_archived_utc": v.provenance.get("first_archived_utc"),
                    "source_retrieved_utc": v.provenance.get("source_retrieved_utc"),
                    "earlier_local_provenance_utc": v.provenance.get("earlier_local_provenance_utc"),
                    "provider_published_utc": v.provenance.get("provider_published_utc"),
                    "historical_version_verified": False})
        eligible = [c for c in candidates if c["eligibility"] == "eligible"]
        unresolved = [c for c in candidates if c["eligibility"] == "unresolved"]
        eligible_dates = sorted({c["service_date"] for c in eligible})
        reasons = sorted({r for c in candidates for r in c["reasons"]} | set(notes))
        if special:
            status = "unsupported_schedule_relationship"
        elif not key.trip_id or invalid_date or not dates:
            status = "insufficient_identifiers"
        elif unresolved:
            status = "ambiguous_trip_instance"
        elif eligible:
            if len(eligible_dates) > 1:
                status = "ambiguous_service_date"
            elif len(eligible) == 1:
                status = "unique_eligible_match"
            elif len({c["pattern_sha256"] for c in eligible}) == 1:
                status = "multiple_equivalent_matches"
            else:
                status = "ambiguous_version"
        elif all(c["static_trip_id"] is None for c in candidates):
            status = "unmatched_trip"
        else:
            status = next((s for s,r in (("start_time_conflict","start_time_conflict"),
                ("start_time_conflict","frequency_start_conflict"),("start_time_conflict","invalid_reported_start_time"),
                ("direction_conflict","direction_conflict"),("service_date_mismatch","service_date_inactive"),
                ("route_conflict","route_conflict")) if r in reasons), "insufficient_identifiers")
        route, route_conflict = consensus(c["static_route_id"] for c in eligible)
        direction, direction_conflict = consensus(c["static_direction_id"] for c in eligible)
        result = {"match_id":key.id,"trip_id":key.trip_id,"route_id":key.route_id,"start_date":key.start_date,
            "reported_service_date":key.service_date,"start_time":key.start_time,"reported_direction_id":key.direction_id,
            "reported_relationship":key.relationship,"entity_deleted":key.deleted,"provenance_hash":key.provenance_hash,
            "reference_day":key.reference_day,"status":status,"reasons":reasons,
            "candidate_count":len(eligible),"unresolved_candidate_count":len(unresolved),
            "version_count":len({c['archive_sha256'] for c in eligible}),"candidate_service_dates":eligible_dates,
            "resolved_service_date":eligible_dates[0] if len(eligible_dates)==1 else None,
            "service_date_basis":"invalid_reported" if invalid_date else "reported" if explicit else "inferred_unique_candidate" if len(eligible_dates)==1 else "unresolved_or_ambiguous",
            "agreed_static_route_id":route,"agreed_static_direction_id":direction,
            "route_fact_conflict":route_conflict,"direction_fact_conflict":direction_conflict,
            "historical_version_verified":False,"point_in_time_validated":False,"_candidates":candidates,"_key":key}
        self.trips[key]=result
        return result

    def resolve_stop(self, trip, stop_id, stop_sequence, relationship):
        key = (trip["match_id"],stop_id,stop_sequence,relationship)
        if key in self.stops:
            self.stop_cache_hits += 1
            return self.stops[key]
        details=[]
        reasons=[]
        if relationship is None:
            reasons.append("implicit_scheduled_stop_relationship")
        ambiguous=False
        for c in trip["_candidates"]:
            if c["eligibility"] != "eligible":
                continue
            v=self.versions[c["archive_sha256"]]
            pattern=v.stop_times.get(c["static_trip_id"],{})
            why=None
            if stop_sequence is not None:
                row=pattern.get(stop_sequence)
                if row is None:
                    found=[];why="unmatched_stop_sequence"
                elif stop_id is not None and row["stop_id"]!=stop_id:
                    found=[];why="stop_id_sequence_conflict"
                else:
                    found=[(stop_sequence,row)]
            elif stop_id is not None:
                found=[(seq,row) for seq,row in pattern.items() if row["stop_id"]==stop_id]
                if not found:why="unmatched_stop_id"
                if len(found)>1:ambiguous=True;reasons.append("repeated_stop_id_without_sequence")
            else:
                found=[];why="missing_stop_identifiers"
            if not found:
                details.append({"stop_match_id":identity(key),"candidate_id":c["candidate_id"],
                    "archive_sha256":c["archive_sha256"],"eligible_stop":False,"reason":why,
                    "static_stop_id":None,"static_stop_sequence":None,"scheduled_arrival_utc":None,
                    "scheduled_departure_utc":None,"arrival_gtfs":None,"departure_gtfs":None,
                    "pickup_type":None,"drop_off_type":None})
                reasons.append(why)
            for seq,row in found:
                details.append({"stop_match_id":identity(key),"candidate_id":c["candidate_id"],
                    "archive_sha256":c["archive_sha256"],"eligible_stop":True,"reason":None,
                    "static_stop_id":row["stop_id"],"static_stop_sequence":seq,
                    "scheduled_arrival_utc":scheduled(c["service_date"],row.get("arrival_time"),v.zone,c["template_offset_seconds"]),
                    "scheduled_departure_utc":scheduled(c["service_date"],row.get("departure_time"),v.zone,c["template_offset_seconds"]),
                    "arrival_gtfs":row.get("arrival_time") or None,"departure_gtfs":row.get("departure_time") or None,
                    "pickup_type":row.get("pickup_type"),"drop_off_type":row.get("drop_off_type")})
                details[-1].update(static_stop_name=v.stops.get(row["stop_id"],{}).get("stop_name"),
                    static_parent_station=v.stops.get(row["stop_id"],{}).get("parent_station") or None,
                    static_platform_code=v.stops.get(row["stop_id"],{}).get("platform_code") or None)
        good=[d for d in details if d["eligible_stop"]]
        arr,ac=consensus(d["scheduled_arrival_utc"] for d in good)
        dep,dc=consensus(d["scheduled_departure_utc"] for d in good)
        sid,sc=consensus(d["static_stop_id"] for d in good)
        seq,qc=consensus(d["static_stop_sequence"] for d in good)
        _,pickup_conflict=consensus(d["pickup_type"] for d in good)
        _,dropoff_conflict=consensus(d["drop_off_type"] for d in good)
        special = trip["status"]=="unsupported_schedule_relationship" or relationship not in {None,"SCHEDULED"}
        blocked=trip["status"] in {"ambiguous_service_date","ambiguous_trip_instance","insufficient_identifiers"}
        if special:
            status="unsupported_schedule_relationship"
        elif blocked:
            status=trip["status"]
        elif stop_id is None and stop_sequence is None:
            status="insufficient_identifiers"
        elif ambiguous:
            status="ambiguous_stop"
        elif not good:
            status=trip["status"] if not trip["candidate_count"] else "stop_conflict" if "stop_id_sequence_conflict" in reasons else "unmatched_stop"
        elif ac or dc or sc or qc or pickup_conflict or dropoff_conflict:
            status="ambiguous_version"
        elif len(good)==1:
            status="unique_eligible_match"
        else:
            status="multiple_equivalent_matches"
        if blocked or ambiguous:
            arr=dep=None
        if len(good)<trip["candidate_count"] and good:
            reasons.append("stop_evidence_narrows_candidate_set")
        result={"stop_match_id":identity(key),"match_id":trip["match_id"],"reported_stop_id":stop_id,
            "reported_stop_sequence":stop_sequence,"reported_stop_relationship":relationship,
            "status":status,"reasons":sorted(set(reasons)),"candidate_count":len(good),
            "version_count":len({d['archive_sha256'] for d in good}),"prior_trip_version_count":trip["version_count"],
            "static_stop_id":sid,"static_stop_sequence":seq,"scheduled_arrival_utc":arr,"scheduled_departure_utc":dep,
            "arrival_fact_conflict":ac,"departure_fact_conflict":dc,"stop_identity_conflict":sc or qc,
            "stopping_policy_conflict":pickup_conflict or dropoff_conflict,
            "can_calculate_delay":bool(good) and not (special or blocked or ambiguous),
            "historical_version_verified":False,"_details":details}
        self.stops[key]=result
        return result


def event_difference(row, name, stop):
    """Absolute event time has precedence; preserve explicit delay independently."""
    baseline=stop["scheduled_"+name+"_utc"]
    absolute=row.get(name+"_time_utc")
    reported=row.get(name+"_delay")
    allowed=stop["can_calculate_delay"] and baseline is not None
    predicted=absolute
    origin="reported_absolute" if absolute is not None else "invalid_reported_absolute" if row.get(name+"_time") is not None else "absent"
    if absolute is not None:
        require(absolute.utcoffset() is not None, "aware_prediction_time_required")
    calculated=difference=None
    if allowed:
        if absolute is not None:
            calculated=int((absolute-baseline).total_seconds())
            if reported is not None:difference=calculated-reported
        elif row.get(name+"_time") is None and reported is not None:
            predicted=baseline+timedelta(seconds=reported)
            calculated=reported
            origin="derived_from_explicit_delay"
    return {name+"_effective_prediction_utc":predicted,name+"_prediction_origin":origin,
        "calculated_"+name+"_delay_seconds":calculated,name+"_delay_difference_seconds":difference,
        name+"_delay_discrepancy":None if difference is None else difference!=0}
