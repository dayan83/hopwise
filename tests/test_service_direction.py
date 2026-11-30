"""Synthetic direction evidence, independent of live PTV observations or IDs."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
from unittest.mock import Mock

import httpx
import httpx2
import pytest
from streamlit.testing.v1 import AppTest

import agent
import agent_tools
import app_safety
from agent_presentation import DepartureSnapshot, PresentationCollector
from agent_trace import AgentTrace
from departure_presentation import service_description
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
from models import Departure, StoppingPattern
from stopping_pattern_service import verify_destination


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "0")
    def forbidden(*args, **kwargs):
        pytest.fail("Direction tests must never load credentials or call live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(app_safety, "validate_startup", lambda: None)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(agent.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.delenv("HOPWISE_DESTINATION_PATTERN_POLICY", raising=False)
    monkeypatch.delenv("HOPWISE_DESTINATION_EXTENSION_SECONDS", raising=False)


def evidence(names=("Bayswater", "Ringwood", "Parliament"), *, boarding="Bayswater",
             advertised="Parliament", line="Belgrave", direction_id=827):
    """The names/order are explicit test inputs; IDs, run and times are synthetic."""
    stops = {101 + i: {"stop_id": 101 + i, "stop_name": name, "route_type": 0} for i, name in enumerate(names)}
    rows = [{"stop_id": key, "run_ref": "synthetic-direction", "route_id": 77,
             "direction_id": direction_id, "scheduled_departure_utc": REFERENCE + timedelta(minutes=5 * i + 1),
             "departure_sequence": 10 + 30 * i, "skipped_stops": []}
            for i, key in enumerate(stops)]
    selected = next(row for row in rows if stops[row["stop_id"]]["stop_name"] == boarding)
    departure = Departure.model_validate({**selected, "route_name": line, "destination_name": advertised,
        "estimated_departure_utc": selected["scheduled_departure_utc"] + timedelta(seconds=30),
        "platform_number": "1", "disruption_ids": []})
    pattern = StoppingPattern.model_validate({"run_ref": departure.run_ref, "route_type": 0, "health": 1,
        "departures": rows[::-1], "stops": stops,
        "run": {"run_ref": departure.run_ref, "route_id": 77, "route_type": 0,
                "direction_id": direction_id, "final_stop_id": rows[-1]["stop_id"]}})
    return departure, pattern


def identity(pattern, name):
    return next(key for key, stop in pattern.stops.items() if stop.stop_name == name)


@pytest.mark.parametrize("city", ["Parliament", "Southern Cross", "Flinders Street"])
def test_bayswater_ringwood_cityward_uses_served_onward_city_evidence(city):
    departure, pattern = evidence(("Bayswater", "Ringwood", city), advertised=city)
    original = (departure.model_dump(), pattern.model_dump())
    proof = verify_destination(pattern, departure.stop_id, identity(pattern, "Ringwood"), departure=departure)
    result = service_description(departure, pattern=pattern)
    assert proof.status == "served"
    assert result["service_label"] == "Belgrave line · Towards city"
    assert result["travel_direction"] == "cityward" and result["direction_label"] == "Towards city"
    assert result["direction_evidence"] == "verified_onward_city_stop"
    assert departure.destination_name == city and (departure.model_dump(), pattern.model_dump()) == original
    assert verify_destination(pattern, departure.stop_id, identity(pattern, "Ringwood"), departure=departure) == proof
    assert not any(word in result["service_label"] for word in ("Loop", "Direct", "terminat"))


@pytest.mark.parametrize("destination,line,boarding,stops", [
    ("Belgrave", "Belgrave", "Ringwood", ("Flinders Street", "Ringwood", "Bayswater", "Belgrave")),
    ("Lilydale", "Lilydale", "Richmond", ("Flinders Street", "Richmond", "Blackburn", "Lilydale")),
    ("Glen Waverley", "Glen Waverley", "Richmond", ("Flinders Street", "Richmond", "Burnley", "Glen Waverley")),
])
def test_outbound_requires_a_preceding_city_stop_and_verified_onward_advertised_stop(destination, line, boarding, stops):
    departure, pattern = evidence(stops, boarding=boarding, advertised=destination, line=line)
    result = service_description(departure, pattern=pattern)
    assert result["travel_direction"] == "outbound"
    assert result["service_label"] == f"{line} line · Towards {destination}"
    assert result["direction_evidence"] == "verified_preceding_city_and_onward_advertised_stop"
    assert result["reported_final_stop_name"] == destination


@pytest.mark.parametrize("destination,label", [
    ("Parliament", "Parliament (PTV destination)"),
    ("Southern Cross", "Southern Cross (PTV destination)"),
    ("Flinders Street", "Flinders Street (PTV destination)"),
    ("Flagstaff", "Flagstaff (PTV destination)"),
    ("Melbourne Central", "Melbourne Central (PTV destination)"),
    ("Belgrave", "Belgrave service"),
    ("Lilydale", "Lilydale service"),
    ("Glen Waverley", "Glen Waverley service"),
    ("Sandringham", "Sandringham service"),
])
@pytest.mark.parametrize("direction_id", [0, 1, 827])
def test_advertised_names_and_opaque_direction_ids_never_classify_ordinary_departures(destination, label, direction_id):
    departure, _ = evidence(advertised=destination, direction_id=direction_id)
    result = service_description(departure)
    assert result["service_label"] == label
    assert result["travel_direction"] == "unknown" and result["direction_label"] is None
    assert result["reported_final_stop_name"] is None


def test_short_working_before_city_has_unknown_direction_but_a_confirmed_ptv_run_endpoint():
    departure, pattern = evidence(("Bayswater", "Ringwood"), advertised="Ringwood")
    result = service_description(departure, pattern=pattern)
    assert result["travel_direction"] == "unknown"  # No independently documented corridor order is assumed.
    assert result["service_label"] == "To Ringwood" and result["reported_final_stop_name"] == "Ringwood"
    assert result["direction_evidence"] == "verified_reported_run_endpoint"


def test_ringwood_bayswater_unknown_direction_uses_the_advertised_belgrave_service_label():
    departure, pattern = evidence(("Ringwood", "Bayswater", "Belgrave"), boarding="Ringwood", advertised="Belgrave")
    pattern.run.final_stop_id = None  # Incomplete endpoint data; the requested stop is still observed.
    proof = verify_destination(pattern, departure.stop_id, identity(pattern, "Bayswater"), departure=departure)
    original = (departure.model_dump(), pattern.model_dump())
    result = service_description(departure, pattern=pattern)
    assert proof.status == "served" and result["service_label"] == "Belgrave service"
    assert result["travel_direction"] == "unknown" and result["direction_label"] is None
    assert result["reported_final_stop_name"] is None
    assert (departure.model_dump(), pattern.model_dump()) == original
    assert verify_destination(pattern, departure.stop_id, identity(pattern, "Bayswater"), departure=departure) == proof


@pytest.mark.parametrize("advertised,route,label,line_label", [
    (None, None, None, None),
    ("", "Belgrave", None, "Belgrave line"),
    ("   ", None, None, None),
    ("Glen Waverley", None, "Glen Waverley service", None),
    ("Parliament", None, "Parliament (PTV destination)", None),
    ("  Sandringham  ", "   ", "Sandringham service", None),
])
def test_fallback_preserves_raw_fields_and_does_not_invent_missing_names(advertised, route, label, line_label):
    departure, _ = evidence(advertised=advertised, line=route)
    original = departure.model_dump()
    result = service_description(departure)
    assert result["service_label"] == label and result["line_label"] == line_label
    assert result["travel_direction"] == "unknown" and result["direction_label"] is None
    assert result["reported_final_stop_name"] is None and departure.model_dump() == original


def test_conflicting_pattern_can_use_an_advertised_label_without_promoting_it_to_direction():
    departure, pattern = evidence(("Flinders Street", "Ringwood", "Bayswater", "Belgrave"),
                                 boarding="Ringwood", advertised="Belgrave")
    departure.route_id = 999
    result = service_description(departure, pattern=pattern)
    assert result["service_label"] == "Belgrave service" and result["travel_direction"] == "unknown"
    assert result["direction_label"] is result["reported_final_stop_name"] is None
    assert "Towards" not in result["service_label"] and "Loop" not in result["service_label"]


def test_requested_intermediate_stop_does_not_establish_termination():
    departure, pattern = evidence(("Bayswater", "Ringwood", "Parliament"), advertised="Ringwood")
    result = service_description(departure, pattern=pattern)
    assert result["travel_direction"] == "cityward" and result["service_label"] != "To Ringwood"
    assert result["reported_final_stop_name"] == "Parliament"


@pytest.mark.parametrize("mutation", ["missing_end", "wrong_end", "extra_stop", "missing_stop_expansion", "trailing_skip"])
def test_positive_requested_stop_evidence_does_not_supply_endpoint_completeness(mutation):
    departure, pattern = evidence(("Bayswater", "Ringwood"), advertised="Ringwood")
    if mutation == "missing_end": pattern.run.final_stop_id = None
    elif mutation == "wrong_end": pattern.run.final_stop_id = departure.stop_id
    elif mutation == "extra_stop": pattern.stops[999] = pattern.stops[102].model_copy(update={"stop_id": 999})
    elif mutation == "missing_stop_expansion": del pattern.stops[102]
    else: pattern.departures[0].skipped_stops = [pattern.stops[102].model_copy(update={"stop_id": 999})]
    assert verify_destination(pattern, departure.stop_id, 102, departure=departure).status == "served"
    result = service_description(departure, pattern=pattern)
    assert result["service_label"] == "Ringwood service"
    assert result["reported_final_stop_name"] is None


@pytest.mark.parametrize("mutation", ["route", "direction", "run", "time", "missing_sequence", "repeat_stop", "unhealthy", "missing_origin_name", "ambiguous_names"])
def test_conflicting_or_insufficient_pattern_identity_falls_back_without_guessing(mutation):
    departure, pattern = evidence()
    if mutation == "route": departure.route_id = 999
    elif mutation == "direction": departure.direction_id = 999
    elif mutation == "run": departure.run_ref = "other-run"
    elif mutation == "time": departure.scheduled_departure_utc += timedelta(days=1)
    elif mutation == "missing_sequence": pattern.departures[0].departure_sequence = None
    elif mutation == "repeat_stop": pattern.departures.append(pattern.departures[0].model_copy(update={"departure_sequence": 999}))
    elif mutation == "unhealthy": pattern.health = 0
    elif mutation == "missing_origin_name": pattern.stops[departure.stop_id].stop_name = None
    else: pattern.stops[999] = pattern.stops[103].model_copy(update={"stop_id": 999})
    result = service_description(departure, pattern=pattern)
    assert result["travel_direction"] == "unknown" and result["service_label"] == "Parliament (PTV destination)"
    assert result["reported_final_stop_name"] is None


def test_city_metadata_and_skipped_city_stop_do_not_count_as_onward_served_evidence():
    departure, pattern = evidence()
    pattern.departures = [row for row in pattern.departures if row.stop_id != 103]
    pattern.departures[0].skipped_stops = [pattern.stops[103]]
    pattern.run.final_stop_id = 102
    result = service_description(departure, pattern=pattern)
    assert result["travel_direction"] == "unknown" and result["direction_label"] is None


def test_city_on_both_sides_is_not_forced_into_a_single_direction():
    departure, pattern = evidence(("Flinders Street", "Bayswater", "Ringwood", "Parliament"))
    result = service_description(departure, pattern=pattern)
    assert result["travel_direction"] == "unknown" and result["direction_evidence"] == "city_stops_on_both_sides"
    pattern.run.final_stop_id = None
    assert service_description(departure, pattern=pattern)["travel_direction"] == "unknown"


def test_onward_city_stop_can_establish_direction_without_establishing_the_run_endpoint():
    departure, pattern = evidence()
    pattern.run.final_stop_id = None
    result = service_description(departure, pattern=pattern)
    assert result["direction_label"] == "Towards city" and result["reported_final_stop_name"] is None


@pytest.mark.parametrize("name", ["State Library", "Town Hall", "Anzac"])
def test_metro_tunnel_is_outside_this_reference_and_is_not_a_loop_inference(name):
    departure, pattern = evidence(("Bayswater", "Ringwood", name, "Parliament"))
    result = service_description(departure, pattern=pattern)
    assert result["travel_direction"] == "unknown" and result["direction_evidence"] == "metro_tunnel_out_of_scope"


def test_shared_corridor_and_different_advertised_destinations_keep_separate_roles():
    for destination in ("Belgrave", "Lilydale"):
        departure, pattern = evidence(("Flinders Street", "Richmond", "Blackburn", destination),
                                     boarding="Richmond", advertised=destination, line="Belgrave line")
        result = service_description(departure, pattern=pattern)
        assert result["service_label"] == f"Belgrave line · Towards {destination}"
        assert result["line_label"] == "Belgrave line" and departure.destination_name == destination
        assert "line line" not in result["service_label"]


def test_missing_names_stay_missing_while_independently_supported_direction_can_survive():
    departure, pattern = evidence(advertised=None, line=None)
    ordinary = service_description(departure)
    assert ordinary["service_label"] is ordinary["line_label"] is ordinary["direction_label"] is None
    verified = service_description(departure, pattern=pattern)
    assert verified["service_label"] == "Towards city" and verified["line_label"] is None
    assert departure.destination_name is departure.route_name is None


def test_reference_is_versioned_and_contains_no_station_order_or_direction_id_mapping():
    reference = json.loads((ROOT / "data/city_direction_reference.json").read_text(encoding="utf-8"))
    assert reference["version"] == "0.1.0" and reference["reviewed_on"] == "2026-11-29"
    assert reference["source"].startswith("https://transport.vic.gov.au/")
    assert set(reference["city_stations"]) == {"Flagstaff", "Melbourne Central", "Parliament", "Flinders Street", "Southern Cross"}
    assert "station-order" in reference["coverage"] and "Metro Tunnel" in reference["limitations"]


class Client(ScriptedClient):
    def __init__(self, steps):
        super().__init__(steps)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return super().create(**kwargs)


def fixture(departure, pattern, *, target_name="Ringwood"):
    def response(path, query, body):
        return {"request": {"method": "GET", "path": path, "query": query}, "response": {"status_code": 200, "body": body}}
    target_id = identity(pattern, target_name)
    responses = [response(f"/v3/search/{pattern.stops[key].stop_name}", {"route_types": "0", "include_outlets": "false",
                 "match_stop_by_suburb": "false", "match_route_by_suburb": "false"},
                 {"stops": [{**pattern.stops[key].model_dump(), "stop_suburb": pattern.stops[key].stop_name}]})
                 for key in (departure.stop_id, target_id)]
    responses.append(response(f"/v3/departures/route_type/0/stop/{departure.stop_id}", {"max_results": "20", "expand": ["5", "2", "3"]},
        {"departures": [departure.model_dump(mode="json")], "runs": {}, "routes": {}, "disruptions": {}}))
    responses.append(response(f"/v3/pattern/run/{departure.run_ref}/route_type/0", {"expand": ["1", "3"],
        "date_utc": departure.scheduled_departure_utc.isoformat(), "include_skipped_stops": "true",
        "include_geopath": "false", "include_advertised_interchange": "false"},
        {"departures": [row.model_dump(mode="json") for row in pattern.departures],
         "stops": {str(key): value.model_dump(mode="json") for key, value in pattern.stops.items()},
         "runs": {departure.run_ref: pattern.run.model_dump()}, "status": {"health": 1}}))
    return {"scenario_id": "synthetic-cityward-presentation", "as_of_utc": REFERENCE.isoformat(), "responses": responses}


def test_real_agent_tool_and_snapshot_share_labels_without_extra_calls_or_changed_budgets(monkeypatch):
    departure, pattern = evidence()
    transport = FixtureTransport(fixture(departure, pattern))
    target_id = identity(pattern, "Ringwood")
    client = Client([
        {"tool": "search_stations", "arguments": {"query": "Bayswater"}},
        {"tool": "search_stations", "arguments": {"query": "Ringwood"}},
        {"tool": "get_departures_to_destination", "arguments": {"origin_stop_id": departure.stop_id, "destination_stop_id": target_id, "limit": 1}},
        {"answer": "Bayswater → Ringwood\nBelgrave line · Towards city\nConfirmed to stop at Ringwood."}])
    collector = PresentationCollector()
    with transport.reference_time():
        answer = agent.answer_question("Next train from Bayswater to Ringwood?", client=client, model="scripted",
            ptv_config=transport.config, ptv_transport=transport, presentation=collector)
    transport.assert_all_used()
    assert transport.match_counts == (1, 1, 1, 1) and transport.miss_count == 0 and len(client.requests) == 4
    output = json.loads([row["output"] for row in client.requests[-1]["input"]
        if isinstance(row, dict) and row.get("type") == "function_call_output"][-1])
    actual = output["board"]["departures"][0]["departure"]
    row = collector.snapshot.services[0]
    for name in ("service_label", "line_label", "travel_direction", "direction_label", "direction_evidence", "reported_final_stop_name"):
        assert getattr(row, name) == actual[name]
    assert row.service_label == "Belgrave line · Towards city" and row.destination_name == "Parliament"
    assert actual["route_name"] == "Belgrave" and actual["route_id"] == 77 and actual["direction_id"] == 827
    assert row.confirmed_destination_stop_id == target_id
    assert output["search_metadata"]["candidate_limit"] == 20 and output["search_metadata"]["max_pattern_requests"] == 10
    assert output["search_metadata"]["pattern_requests"] == 1
    assert "stopping_pattern" not in json.dumps(output) and "departure_sequence" not in json.dumps(output)
    assert output["board"]["departures"][0]["departure"]["delay_seconds"] == 30
    assert output["board"]["departures"][0]["departure"]["passenger_delay_description"] == "Estimate is close to the schedule; timing may change."
    fake = Mock(side_effect=AssertionError("Saved cards must not call APIs"))
    monkeypatch.setattr(agent, "answer_question_from_env", fake)
    app = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    app.session_state["chat_messages"] = [{"role": "assistant", "content": answer, "departure_view": collector.snapshot.model_dump(mode="json")}]
    app.run()
    assert not app.exception and not app.tabs
    assert not app.chat_message[0].expander
    assert app.session_state["chat_messages"][0]["content"] == answer
    assert "Belgrave line · Towards city" in [item.value for item in app.chat_message[0].markdown]
    assert "Confirmed to stop at Ringwood." in "\n".join(item.value for item in app.chat_message[0].markdown)
    app.run()
    fake.assert_not_called()
    assert transport.match_counts == (1, 1, 1, 1)


def test_ordinary_service_interface_does_not_fetch_a_pattern_for_direction():
    departure, pattern = evidence()
    data = fixture(departure, pattern)
    data["responses"][2]["request"]["query"]["max_results"] = "1"
    transport = FixtureTransport(data)
    client = Client([
        {"tool": "search_stations", "arguments": {"query": "Bayswater"}},
        {"tool": "get_departures_with_disruptions", "arguments": {"stop_id": departure.stop_id, "limit": 1}},
        {"answer": "Parliament (PTV destination)."}])
    collector = PresentationCollector()
    with transport.reference_time():
        agent.answer_question("Next train from Bayswater?", client=client, model="scripted", presentation=collector,
                              ptv_config=transport.config, ptv_transport=transport)
    assert collector.snapshot.services[0].travel_direction == "unknown"
    assert collector.snapshot.services[0].service_label == "Parliament (PTV destination)"
    assert transport.match_counts == (1, 0, 1, 0) and len(client.requests) == 3


@pytest.mark.parametrize("advertised,expected,destination_query", [
    ("Glen Waverley", "Glen Waverley service", False),
    ("Sandringham", "Sandringham service", False),
    ("Parliament", "Parliament (PTV destination)", False),
    ("Southern Cross", "Southern Cross (PTV destination)", False),
    ("Flinders Street", "Flinders Street (PTV destination)", False),
    ("Belgrave", "Belgrave service", True),
])
def test_fallbacks_reach_agent_and_cards_unchanged_without_extra_requests(monkeypatch, advertised, expected, destination_query):
    names = ("Ringwood", "Bayswater", advertised) if destination_query else ("Richmond", "Ringwood", advertised)
    origin, target = names[:2]
    departure, pattern = evidence(names, boarding=origin, advertised=advertised)
    if destination_query:
        pattern.run.final_stop_id = None
    target_id = identity(pattern, target)
    data = fixture(departure, pattern, target_name=target)
    steps = [{"tool": "search_stations", "arguments": {"query": origin}}]
    if destination_query:
        steps.extend([
            {"tool": "search_stations", "arguments": {"query": target}},
            {"tool": "get_departures_to_destination", "arguments": {
                "origin_stop_id": departure.stop_id, "destination_stop_id": target_id, "limit": 1}}])
    else:
        data["responses"][2]["request"]["query"]["max_results"] = "1"
        steps.append({"tool": "get_departures_with_disruptions", "arguments": {"stop_id": departure.stop_id, "limit": 1}})
    answer = f"{expected}\n11:01 am (estimated) | Platform 1."
    if destination_query:
        answer += f"\nConfirmed to stop at {target}."
    steps.append({"answer": answer})
    collector, transport, client = PresentationCollector(), FixtureTransport(data), Client(steps)
    with transport.reference_time():
        actual_answer = agent.answer_question(f"Next train from {origin}" + (f" to {target}?" if destination_query else "?"),
            client=client, model="scripted", presentation=collector, ptv_config=transport.config, ptv_transport=transport)
    output = json.loads([item["output"] for item in client.requests[-1]["input"]
        if isinstance(item, dict) and item.get("type") == "function_call_output"][-1])
    record = output["board"]["departures"][0]["departure"]
    snapshot = collector.snapshot
    assert actual_answer == answer and record["service_label"] == snapshot.services[0].service_label == expected
    assert record["destination_name"] == snapshot.services[0].destination_name == advertised
    assert record["travel_direction"] == snapshot.services[0].travel_direction == "unknown"
    assert snapshot.services[0].direction_label is None
    assert record["run_ref"] == departure.run_ref and record["platform_number"] == "1"
    assert snapshot.services[0].confirmed_destination_stop_id == (target_id if destination_query else None)
    assert transport.match_counts == ((1, 1, 1, 1) if destination_query else (1, 0, 1, 0))
    assert transport.miss_count == 0 and len(client.requests) == (4 if destination_query else 3)
    if destination_query:
        assert output["search_metadata"]["candidate_limit"] == 20 and output["search_metadata"]["max_pattern_requests"] == 10
    fake = Mock(side_effect=AssertionError("Rendering saved cards must not retrieve data"))
    monkeypatch.setattr(agent, "answer_question_from_env", fake)
    app = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    app.session_state["chat_messages"] = [{"role": "assistant", "content": answer, "departure_view": snapshot.model_dump(mode="json")}]
    app.run()
    assert not app.exception and not app.tabs
    assert not app.chat_message[0].expander and expected in [item.value for item in app.chat_message[0].markdown]
    assert app.session_state["chat_messages"][0]["content"] == answer
    app.run()
    fake.assert_not_called()
    assert len(client.requests) == (4 if destination_query else 3)
    assert transport.match_counts == ((1, 1, 1, 1) if destination_query else (1, 0, 1, 0))


@pytest.mark.parametrize("legacy_label", ["Parliament service", "Destination shown by PTV: Parliament"])
def test_legacy_snapshot_keeps_old_label_and_compact_layout_without_reclassification(monkeypatch, legacy_label):
    departure, _ = evidence()
    from agent_presentation import DepartureSnapshot, PresentedService, PresentedStation
    view = DepartureSnapshot(board_type="ordinary_departures", origin=PresentedStation(stop_id=departure.stop_id, stop_name="Bayswater"),
        destination=None, retrieved_at_utc=REFERENCE, requested_count=1, status="ok", passenger_search_description=None, notices=(),
        services=(PresentedService(run_ref=departure.run_ref, service_label=legacy_label, destination_name="Parliament",
            scheduled_departure_utc=departure.scheduled_departure_utc, estimated_departure_utc=None,
            departure_time_description="Scheduled 11:01 am; real-time estimate unavailable.", delay_seconds=None,
            delay_status="unknown", passenger_delay_description="Timing comparison unavailable.", platform_number="1",
            confirmed_destination_stop_id=None, disruption_ids=(), unresolved_disruption_ids=()),))
    payload = view.model_dump(mode="json")
    for field in ("line_label", "travel_direction", "direction_label", "direction_evidence", "direction_reference_version", "reported_final_stop_name"):
        payload["services"][0].pop(field)
    assert DepartureSnapshot.model_validate_json(json.dumps(payload)).services[0].service_label == legacy_label
    monkeypatch.setattr(agent, "answer_question_from_env", Mock(side_effect=AssertionError("No rendering calls")))
    app = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    app.session_state["chat_messages"] = [{"role": "assistant", "content": "Historical answer", "departure_view": payload}]
    app.run()
    assert not app.exception and not app.tabs and legacy_label in [item.value for item in app.chat_message[0].markdown]
    assert len(app.chat_message[0].columns) == 2 and "Towards city" not in "\n".join(item.value for item in app.chat_message[0].markdown)
    assert app.session_state["chat_messages"][0]["departure_view"] == payload


def test_policy_requires_supplied_direction_without_city_loop_or_terminus_embellishment():
    policy = " ".join(agent.INSTRUCTIONS.split())
    assert "Python-provided service_label verbatim" in policy
    assert "Never embellish 'Towards city'" in policy and "Unknown means direction is not established" in policy
    assert "not an observation of the physical train's eventual terminus" in policy
    assert "Only returned confirmed matches" in policy
    assert "fallbacks do not establish direction or a physical terminus" in policy
    assert "Do not promote them to 'Towards' or 'To' descriptions" in policy


def test_trace_keeps_direction_fields_with_existing_redaction_but_excludes_raw_patterns():
    trace = AgentTrace()
    trace.record_tool("get_departures_to_destination", "direction-call", {},
        {"ok": True, "board": {"departures": [{"departure": {
            "service_label": "Belgrave line · Towards city", "travel_direction": "cityward",
            "direction_label": "Towards city", "direction_evidence": "verified_onward_city_stop",
            "direction_reference_version": "0.1.0", "line_label": "Belgrave private-test-credential",
            "reported_final_stop_name": "Parliament", "stopping_pattern": {"private": "raw pattern"}}}]}},
        secrets=("private-test-credential",))
    record = trace.tool_calls[0]["result"]["board"]["departures"][0]["departure"]
    assert record["direction_label"] == "Towards city" and record["direction_reference_version"] == "0.1.0"
    assert "private-test-credential" not in json.dumps(record) and "stopping_pattern" not in record
