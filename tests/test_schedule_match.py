"""Exact matching, uncertainty and GTFS service-day arithmetic, entirely offline."""
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import socket

import pytest

from data_collection.schedule_match import Matcher, StaticVersion, TripKey, event_difference
from data_collection.static_schedule import ScheduleIndex, service_dates

DAY=date(2026,12,3)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args,**kwargs):pytest.fail("Schedule matching tests must remain offline")
    monkeypatch.setattr(socket,"create_connection",forbidden)


def version(tag="a", *, arrival="08:30:00",departure="08:31:00",days=None,route="rail",direction="0",extra=()):
    stops={1:{"stop_id":"origin","arrival_time":"08:00:00","departure_time":"08:00:00","pickup_type":"0","drop_off_type":"0"},
           4:{"stop_id":"destination","arrival_time":arrival,"departure_time":departure,"pickup_type":"0","drop_off_type":"0"}}
    stops.update(dict(extra))
    trips={"trip":{"trip_id":"trip","route_id":route,"service_id":"service","direction_id":direction}}
    return StaticVersion(tag*64,tag*64,ScheduleIndex({},trips,{"service":set(days if days is not None else [DAY])}),
        {"trip":stops},{route:{"route_id":route,"route_short_name":"Synthetic"}},provenance={"first_archived_utc":datetime(2026,12,5,tzinfo=timezone.utc)})


def key(**changes):
    return replace(TripKey("trip","rail","20261203","2026-12-03","08:00:00"),**changes)


def stop_result(vs=None,**changes):
    matcher=Matcher(vs or [version()]);trip=matcher.resolve_trip(key(**changes))
    return matcher,trip,matcher.resolve_stop(trip,"destination",4,"SCHEDULED")


def test_exact_trip_and_stop_identity_and_qualified_uniqueness():
    _,trip,stop=stop_result()
    assert trip["status"]==stop["status"]=="unique_eligible_match"
    assert trip["resolved_service_date"]==DAY and trip["agreed_static_direction_id"]==0
    assert stop["static_stop_sequence"]==4 and stop["static_stop_id"]=="destination"
    assert stop["scheduled_arrival_utc"]==datetime(2026,12,2,21,30,tzinfo=timezone.utc)
    assert trip["historical_version_verified"] is False and trip["point_in_time_validated"] is False


def test_different_hashes_can_have_equivalent_facts_and_remain_unverified():
    _,trip,stop=stop_result([version("a"),version("b")])
    assert trip["status"]==stop["status"]=="multiple_equivalent_matches"
    assert trip["version_count"]==2 and stop["scheduled_departure_utc"] is not None
    assert trip["historical_version_verified"] is False


def test_arrival_equivalence_does_not_hide_departure_conflict():
    _,trip,stop=stop_result([version("a"),version("b",departure="08:32:00")])
    assert trip["status"]==stop["status"]=="ambiguous_version"
    assert stop["scheduled_arrival_utc"] is not None and stop["scheduled_departure_utc"] is None
    assert not stop["arrival_fact_conflict"] and stop["departure_fact_conflict"]
    row={"arrival_time_utc":stop["scheduled_arrival_utc"]+timedelta(seconds=30),"arrival_delay":30,
         "departure_time_utc":datetime(2026,12,2,21,33,tzinfo=timezone.utc),"departure_delay":60}
    assert event_difference(row,"arrival",stop)["calculated_arrival_delay_seconds"]==30
    assert event_difference(row,"departure",stop)["calculated_departure_delay_seconds"] is None
    assert {c["departure_gtfs"] for c in stop["_details"]}=={"08:31:00","08:32:00"}


def test_missing_fact_in_a_remaining_candidate_is_not_agreement():
    _,_,stop=stop_result([version("a"),version("b",arrival="")])
    assert stop["scheduled_arrival_utc"] is None and stop["arrival_fact_conflict"]
    assert stop["scheduled_departure_utc"] is not None


@pytest.mark.parametrize("changes,status",[
    ({"trip_id":None},"insufficient_identifiers"),({"trip_id":"Trip"},"unmatched_trip"),
    ({"route_id":"other"},"route_conflict"),({"direction_id":1},"direction_conflict"),
    ({"start_time":"08:01:00"},"start_time_conflict"),({"start_time":"not-a-time"},"start_time_conflict"),
    ({"start_date":"20261204","service_date":"2026-12-04"},"service_date_mismatch"),
    ({"start_date":"20261399"},"insufficient_identifiers"),
    ({"service_date":"2026-12-04"},"insufficient_identifiers")])
def test_conflicts_never_guess_or_transform_identifiers(changes,status):
    result=Matcher([version()]).resolve_trip(key(**changes))
    assert result["status"]==status
    if changes.get("start_time")=="08:01:00":
        assert result["_candidates"][0]["static_start_seconds"]==28800


def test_optional_route_and_ordinary_start_can_be_missing_without_fabricating_source():
    result=Matcher([version()]).resolve_trip(key(route_id=None,start_time=None))
    assert result["status"]=="unique_eligible_match" and result["route_id"] is None
    assert result["agreed_static_route_id"]=="rail"
    assert "missing_reported_route_uses_exact_trip_identity" in result["reasons"]


def test_missing_date_can_have_one_deterministic_calendar_candidate():
    result=Matcher([version()]).resolve_trip(key(start_date=None,service_date=None,reference_day=DAY))
    assert result["status"]=="unique_eligible_match" and result["resolved_service_date"]==DAY
    assert result["service_date_basis"]=="inferred_unique_candidate"


def test_missing_date_retains_all_compatible_dates_without_small_delay_assumption():
    matcher=Matcher([version(days=[DAY-timedelta(days=1),DAY,DAY+timedelta(days=1)])])
    trip=matcher.resolve_trip(key(start_date=None,service_date=None,reference_day=DAY))
    assert trip["status"]=="ambiguous_service_date" and len(trip["candidate_service_dates"])==3
    stop=matcher.resolve_stop(trip,"destination",4,"SCHEDULED")
    assert stop["scheduled_arrival_utc"] is None and not stop["can_calculate_delay"]


def test_same_trip_id_on_two_service_dates_is_two_instances():
    matcher=Matcher([version(days=[DAY,DAY+timedelta(days=1)])])
    a=matcher.resolve_trip(key());b=matcher.resolve_trip(key(start_date="20261204",service_date="2026-12-04"))
    assert a["match_id"]!=b["match_id"] and b["resolved_service_date"]==DAY+timedelta(days=1)


def test_calendar_exceptions_override_weekdays():
    flags={day:"0" for day in ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")}
    calendar=[dict(service_id="service",start_date="20261203",end_date="20261205",**flags)]
    days=service_dates(calendar,[{"service_id":"service","date":"20261203","exception_type":"1"}])
    v=version(days=days["service"])
    assert Matcher([v]).resolve_trip(key())["status"]=="unique_eligible_match"
    days=service_dates(calendar,[{"service_id":"service","date":"20261203","exception_type":"1"},
        {"service_id":"service","date":"20261204","exception_type":"2"}])
    assert DAY in days["service"] and DAY+timedelta(days=1) not in days["service"]


def test_stop_id_and_sequence_conflict_is_not_silently_repaired():
    m=Matcher([version()]);t=m.resolve_trip(key())
    s=m.resolve_stop(t,"origin",4,"SCHEDULED")
    assert s["status"]=="stop_conflict" and s["scheduled_arrival_utc"] is None
    assert s["_details"][0]["reason"]=="stop_id_sequence_conflict"


def test_stop_evidence_can_narrow_versions_without_erasing_rejected_evidence():
    a,b=version("a"),version("b")
    b.stop_times["trip"][4]["stop_id"]="different"
    _,trip,s=stop_result([a,b])
    assert trip["version_count"]==2 and s["version_count"]==1
    assert s["status"]=="unique_eligible_match" and len(s["_details"])==2
    assert "stop_evidence_narrows_candidate_set" in s["reasons"]


@pytest.mark.parametrize("stop_id,sequence,status",[(None,4,"unique_eligible_match"),("destination",None,"unique_eligible_match"),
    (None,None,"insufficient_identifiers"),("unknown",None,"unmatched_stop"),(None,99,"unmatched_stop")])
def test_partial_stop_identity_is_handled_exactly(stop_id,sequence,status):
    m=Matcher([version()]);s=m.resolve_stop(m.resolve_trip(key()),stop_id,sequence,"SCHEDULED")
    assert s["status"]==status


def test_repeated_stop_visit_without_sequence_remains_ambiguous():
    v=version();v.stop_times["trip"][9]={**v.stop_times["trip"][4],"arrival_time":"09:00:00","departure_time":"09:01:00"}
    m=Matcher([v]);s=m.resolve_stop(m.resolve_trip(key()),"destination",None,"SCHEDULED")
    assert s["status"]=="ambiguous_stop" and not s["can_calculate_delay"]
    assert len(s["_details"])==2


@pytest.mark.parametrize("relationship",["ADDED","UNSCHEDULED","CANCELED","REPLACEMENT","DUPLICATED","DELETED","NEW"])
def test_special_trip_relationships_preserve_structure_but_never_create_event_delays(relationship):
    m,t,s=stop_result(relationship=relationship)
    assert t["status"]==s["status"]=="unsupported_schedule_relationship"
    assert s["candidate_count"]==1
    assert event_difference({"arrival_delay":0},"arrival",s)["arrival_effective_prediction_utc"] is None


@pytest.mark.parametrize("relationship",["SKIPPED","NO_DATA","UNSCHEDULED"])
def test_special_stops_keep_reported_time_without_inventing_calculated_delays(relationship):
    m=Matcher([version()]);s=m.resolve_stop(m.resolve_trip(key()),"destination",4,relationship)
    source={"arrival_time_utc":datetime(2026,12,3,tzinfo=timezone.utc),"arrival_delay":0}
    result=event_difference(source,"arrival",s)
    assert s["status"]=="unsupported_schedule_relationship"
    assert result["arrival_effective_prediction_utc"]==source["arrival_time_utc"]
    assert result["calculated_arrival_delay_seconds"] is None


def test_entity_deletion_is_preserved_without_inference_of_cancellation():
    _,t,s=stop_result(deleted=True)
    assert t["reported_relationship"] is None and "entity_deletion" in t["reasons"]
    assert not s["can_calculate_delay"]


@pytest.mark.parametrize("delta",[-90,0,129])
def test_calculated_predicted_delay_sign_and_seconds(delta):
    _,_,s=stop_result();source={"arrival_time_utc":s["scheduled_arrival_utc"]+timedelta(seconds=delta),"arrival_delay":delta}
    before=deepcopy(source);result=event_difference(source,"arrival",s)
    assert result["calculated_arrival_delay_seconds"]==delta and result["arrival_delay_difference_seconds"]==0
    assert result["arrival_prediction_origin"]=="reported_absolute" and source==before


@pytest.mark.parametrize("reported",[None,0,-30,120])
def test_missing_time_and_explicit_delay_derivation_preserve_absence(reported):
    _,_,s=stop_result();result=event_difference({"arrival_delay":reported},"arrival",s)
    if reported is None:
        assert result["arrival_effective_prediction_utc"] is None and result["calculated_arrival_delay_seconds"] is None
    else:
        assert result["arrival_prediction_origin"]=="derived_from_explicit_delay"
        assert result["arrival_effective_prediction_utc"]==s["scheduled_arrival_utc"]+timedelta(seconds=reported)


def test_absolute_time_has_precedence_and_discrepancy_cannot_select_a_version():
    _,_,s=stop_result();result=event_difference({"arrival_time_utc":s["scheduled_arrival_utc"]+timedelta(seconds=5),"arrival_delay":12},"arrival",s)
    assert result["calculated_arrival_delay_seconds"]==5 and result["arrival_delay_difference_seconds"]==-7
    assert result["arrival_delay_discrepancy"] is True
    _,t,s=stop_result([version("a"),version("b",arrival="08:32:00")])
    result=event_difference({"arrival_time_utc":datetime(2026,12,2,21,32,tzinfo=timezone.utc),"arrival_delay":0},"arrival",s)
    assert t["version_count"]==2 and result["calculated_arrival_delay_seconds"] is None


def test_invalid_reported_absolute_does_not_fall_back_to_explicit_delay():
    _,_,s=stop_result();r=event_difference({"arrival_time":2**64-1,"arrival_time_utc":None,"arrival_delay":0},"arrival",s)
    assert r["arrival_prediction_origin"]=="invalid_reported_absolute" and r["arrival_effective_prediction_utc"] is None


@pytest.mark.parametrize("service_day,expected",[(date(2026,10,4),datetime(2026,10,3,15,30,tzinfo=timezone.utc)),
    (date(2026,4,5),datetime(2026,4,4,16,30,tzinfo=timezone.utc))])
def test_gtfs_dst_noon_anchor_not_naive_midnight(service_day,expected):
    v=version(days=[service_day],arrival="02:30:00",departure="02:31:00")
    m=Matcher([v]);t=m.resolve_trip(key(start_date=service_day.strftime('%Y%m%d'),service_date=service_day.isoformat()))
    assert m.resolve_stop(t,"destination",4,"SCHEDULED")["scheduled_arrival_utc"]==expected


def test_gtfs_after_midnight_keeps_preceding_service_date():
    m,t,s=stop_result([version(arrival="25:30:00",departure="25:31:00")])
    assert t["resolved_service_date"]==DAY
    assert s["scheduled_arrival_utc"]==datetime(2026,12,3,14,30,tzinfo=timezone.utc)


@pytest.mark.parametrize("change",[{"provenance_hash":"different"},{"direction_id":0},{"relationship":"SCHEDULED"},
    {"route_id":None},{"start_time":None},{"deleted":True}])
def test_cache_keys_retain_observation_specific_evidence(change):
    m=Matcher([version()]);a=m.resolve_trip(key());b=m.resolve_trip(key(**change))
    assert a["match_id"]!=b["match_id"] and len(m.trips)==2
    assert m.resolve_trip(key()) is a and m.trip_cache_hits==1


def test_future_retrieval_does_not_eliminate_compatible_versions():
    a,b=version("a"),version("b");b.provenance["source_retrieved_utc"]=datetime(2027,1,1,tzinfo=timezone.utc)
    m,t,s=stop_result([a,b]);assert t["version_count"]==2
    assert all(c["historical_version_verified"] is False for c in t["_candidates"])


@pytest.mark.parametrize("mode,start,status",[("1","08:10:00","unique_eligible_match"),("1",None,"ambiguous_trip_instance"),
    ("0","08:03:00","ambiguous_trip_instance"),("1","08:03:00","start_time_conflict")])
def test_frequency_instance_eligibility_is_not_assumed(mode,start,status):
    v=version();v.frequencies["trip"]=[{"start_time":"08:00:00","end_time":"09:00:00","headway_secs":"600","exact_times":mode}]
    m=Matcher([v]);t=m.resolve_trip(key(start_time=start));assert t["status"]==status
    if status=="unique_eligible_match":
        s=m.resolve_stop(t,"destination",4,"SCHEDULED")
        assert s["scheduled_arrival_utc"]==datetime(2026,12,2,21,40,tzinfo=timezone.utc)


def test_overlapping_frequency_rows_do_not_select_an_arbitrary_instance():
    v=version();row={"start_time":"08:00:00","end_time":"09:00:00","headway_secs":"600","exact_times":"1"}
    v.frequencies["trip"]=[row,dict(row)]
    assert Matcher([v]).resolve_trip(key(start_time="08:10:00"))["status"]=="ambiguous_trip_instance"


def test_missing_service_date_considers_older_days_for_49_hour_gtfs_times():
    v=version(arrival="49:30:00",departure="49:31:00")
    m=Matcher([v]);t=m.resolve_trip(key(start_date=None,service_date=None,reference_day=DAY+timedelta(days=2)))
    assert t["resolved_service_date"]==DAY and t["service_date_basis"]=="inferred_unique_candidate"


def test_full_pattern_conflict_can_leave_a_particular_stop_time_agreed():
    a,b=version("a"),version("b")
    b.stop_times["trip"][9]={"stop_id":"another","arrival_time":"09:00:00","departure_time":"09:00:00"}
    _,t,s=stop_result([a,b])
    assert t["status"]=="ambiguous_version" and s["status"]=="multiple_equivalent_matches"


def test_changed_stopping_policy_remains_visible_even_when_times_agree():
    a,b=version("a"),version("b");b.stop_times["trip"][4]["pickup_type"]="1"
    _,_,s=stop_result([a,b])
    assert s["status"]=="ambiguous_version" and s["stopping_policy_conflict"]
    assert s["scheduled_arrival_utc"] is not None
