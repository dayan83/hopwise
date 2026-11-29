"""Passenger stops and PTV run labels are different roles; no live APIs."""

import socket

import httpx
import httpx2
import pytest

import agent
import agent_tools
from agent_trace import AgentTrace
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
from evals.multiturn_answer_checks import check_answer
from ptv import PTVConfig, get_departures_response


# Apart from the known Richmond ID, station IDs, runs and times are synthetic.
CASES = {
    "bayswater_ringwood": ((9401, "Bayswater"), (9402, "Ringwood"), (9403, "Parliament")),
    "richmond_blackburn": ((1162, "Richmond"), (9502, "Blackburn"), (9503, "Lilydale")),
    "same_destination": ((1162, "Richmond"), (9602, "Glen Waverley"), (9602, "Glen Waverley")),
}
SCHEDULED, ESTIMATED = "2026-11-28T02:18:00Z", "2026-11-28T02:19:00Z"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Destination-presentation regressions must not load credentials or use live APIs")

    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def station(identity):
    stop_id, name = identity
    return {"stop_id": stop_id, "stop_name": name, "stop_suburb": name, "route_type": 0}


def fixture(case_id, *, unknown=False, missing_label=False):
    origin, destination, final = CASES[case_id]
    run = "synthetic-presentation-" + case_id

    def entry(path, query, body, status=200):
        return {"request": {"method": "GET", "path": path, "query": query},
                "response": {"status_code": status, "body": body}}

    responses = [entry("/v3/search/" + name, {"route_types": "0", "include_outlets": "false",
        "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}, {"stops": [station((stop_id, name))]})
        for stop_id, name in (origin, destination)]
    departure = {"stop_id": origin[0], "route_id": 2101, "direction_id": 4101, "run_ref": run,
                 "scheduled_departure_utc": SCHEDULED, "estimated_departure_utc": ESTIMATED,
                 "platform_number": "1", "disruption_ids": []}
    run_details = {"run_ref": run, "route_id": 2101, "direction_id": 4101, "route_type": 0,
                   "final_stop_id": final[0], "destination_name": None if missing_label else final[1]}
    responses.append(entry(f"/v3/departures/route_type/0/stop/{origin[0]}", {"max_results": "20", "expand": ["5", "2", "3"]}, {
        "departures": [departure], "routes": {"2101": {"route_id": 2101, "route_name": "Synthetic line"}},
        "runs": {run: run_details}, "disruptions": {}}))
    stops = [(origin, 10, SCHEDULED), (destination, 40, "2026-11-28T02:30:00Z")]
    if destination != final:
        stops.append((final, 90, "2026-11-28T02:50:00Z"))
    pattern = [{**departure, "stop_id": identity[0], "departure_sequence": sequence,
                "scheduled_departure_utc": time, "estimated_departure_utc": None, "skipped_stops": []}
               for identity, sequence, time in stops]
    responses.append(entry(f"/v3/pattern/run/{run}/route_type/0", {"expand": ["1", "3"],
        "date_utc": "2026-11-28T02:18:00+00:00", "include_skipped_stops": "true",
        "include_geopath": "false", "include_advertised_interchange": "false"},
        {"message": "Synthetic pattern unavailable"} if unknown else {"departures": pattern[::-1],
            "stops": {str(identity[0]): station(identity) for identity, _, _ in stops},
            "runs": {run: run_details}, "status": {"health": 1}}, 503 if unknown else 200))
    return {"scenario_id": case_id, "as_of_utc": "2026-11-28T02:15:00Z", "responses": responses}


def spec(case_id, *, unknown=False, missing_label=False):
    origin, destination, service = CASES[case_id]
    run = "synthetic-presentation-" + case_id
    return {"destination_presentation": True, "answer_service_identity": "destination_and_scheduled_time",
        "expected_state_after": {"station_name": origin[1], "destination_name": destination[1], "departure_limit": 1},
        "expected_facts": {"departures": [] if unknown else [{"run_ref": run, "stop_id": origin[0], "route_id": 2101,
            "destination_name": None if missing_label else service[1], "scheduled_departure_utc": SCHEDULED,
            "estimated_departure_utc": ESTIMATED, "platform_number": "1", "delay_seconds": 60, "delay_status": "late"}]},
        "destination_expectations": {"origin": {"stop_id": origin[0], "stop_name": origin[1]},
            "destination": {"stop_id": destination[0], "stop_name": destination[1]}, "requires_uncertainty": False,
            "candidate_outcomes": [{"run_ref": run, "status": "unknown" if unknown else "served"}],
            "answer_destination_aliases": {} if unknown else {run: [destination[1]]}}}


def answer(case_id, *, omit_service_label=False):
    origin, destination, service = CASES[case_id]
    text = (f"{origin[1]} → {destination[1]}\n"
            "Estimated departure: 2026-11-28 13:19:00 AEDT; scheduled departure: 2026-11-28 13:18:00 AEDT.\n"
            "Platform 1.\nAbout 1 minute late (estimated).\n"
            f"Stops at {destination[1]}.\n")
    return text if omit_service_label else text + f"Train listed by PTV as bound for {service[1]}."


@pytest.mark.parametrize("case_id", CASES)
def test_existing_client_and_agent_keep_requested_stop_separate_from_service_label(case_id):
    data = fixture(case_id)
    origin, destination, service = CASES[case_id]
    transport, trace = FixtureTransport(data), AgentTrace()
    client = ScriptedClient([
        {"tool": "search_stations", "arguments": {"query": origin[1]}},
        {"tool": "search_stations", "arguments": {"query": destination[1]}},
        {"tool": "get_departures_to_destination", "arguments": {"origin_stop_id": origin[0], "destination_stop_id": destination[0], "limit": 1}},
        {"answer": answer(case_id)},
    ])
    with transport.reference_time():
        result = agent.answer_question(f"Next train from {origin[1]} to {destination[1]}?", client=client, model="scripted",
            ptv_config=transport.config, ptv_transport=transport, trace=trace)
    transport.assert_all_used()
    assert transport.match_counts == (1, 1, 1, 1)
    tool = trace.tool_calls[-1]["result"]
    assert tool["origin"]["stop_name"] == origin[1] and tool["destination"]["stop_name"] == destination[1]
    departure = tool["board"]["departures"][0]["departure"]
    assert departure["destination_name"] == service[1] and departure["direction_id"] == 4101
    assert departure["scheduled_departure_utc"] == SCHEDULED and departure["estimated_departure_utc"] == ESTIMATED
    assert departure["delay_seconds"] == 60 and departure["passenger_delay_description"] == "About 1 minute late (estimated)."
    assert tool["search_metadata"]["candidate_limit"] == 20 and tool["search_metadata"]["max_pattern_requests"] == 10
    assert check_answer(spec(case_id), result)["status"] == "verified"


@pytest.mark.parametrize("case_id", CASES)
def test_destination_first_answers_distinguish_roles_without_requiring_a_terminus(case_id):
    assert check_answer(spec(case_id), answer(case_id))["status"] == "verified"


def test_matching_ptv_label_does_not_confirm_an_unknown_stopping_pattern():
    case_id = "same_destination"
    origin, destination, _ = CASES[case_id]
    transport, trace = FixtureTransport(fixture(case_id, unknown=True)), AgentTrace()
    text = ("Richmond → Glen Waverley: no confirmed matching services were found. "
            "One candidate's stopping pattern is unavailable, so I cannot confirm whether it stops at Glen Waverley.")
    client = ScriptedClient([
        {"tool": "search_stations", "arguments": {"query": origin[1]}},
        {"tool": "search_stations", "arguments": {"query": destination[1]}},
        {"tool": "get_departures_to_destination", "arguments": {"origin_stop_id": origin[0], "destination_stop_id": destination[0], "limit": 1}},
        {"answer": text},
    ])
    with transport.reference_time():
        agent.answer_question("Next train from Richmond to Glen Waverley?", client=client, model="scripted", trace=trace,
                              ptv_config=transport.config, ptv_transport=transport)
    result = trace.tool_calls[-1]["result"]
    assert result["board"]["departures"] == [] and result["status"] == "partial"
    assert result["search_metadata"]["unknown_verifications"] == 1
    assert check_answer(spec(case_id, unknown=True), text)["status"] == "verified"
    assert check_answer(spec(case_id, unknown=True), text + " Stops at Glen Waverley.")["status"] == "factual_mismatch"
    assert check_answer(spec(case_id, unknown=True), text + " This is a confirmed service.")["status"] == "factual_mismatch"
    assert check_answer(spec(case_id, unknown=True), "Richmond → Glen Waverley: no confirmed services found.")["passed"] is False
    transport.assert_all_used()


@pytest.mark.parametrize("bad_label", ["Destination: Parliament.", "Destination/terminus: Parliament.", "Terminus: Parliament."])
def test_unqualified_service_destination_does_not_replace_passenger_destination(bad_label):
    text = answer("bayswater_ringwood", omit_service_label=True) + bad_label
    checked = check_answer(spec("bayswater_ringwood"), text)
    assert checked["passed"] is False
    assert any(row["id"] == "passenger_and_service_destination_labels_distinct" and not row["passed"] for row in checked["checks"])


def test_wrong_service_label_fails_even_when_passenger_stop_and_times_are_correct():
    text = answer("richmond_blackburn").replace("bound for Lilydale", "bound for Parliament")
    assert check_answer(spec("richmond_blackburn"), text)["status"] == "factual_mismatch"


def test_same_requested_and_service_name_can_omit_redundant_label():
    assert check_answer(spec("same_destination"), answer("same_destination", omit_service_label=True))["status"] == "verified"


@pytest.mark.parametrize("claim", ["Terminus: Glen Waverley.", "The train terminates at Glen Waverley.",
                                   "The train's headsign reads Glen Waverley."])
def test_requested_stop_match_does_not_supply_endpoint_or_physical_display_evidence(claim):
    assert check_answer(spec("same_destination"), answer("same_destination") + " " + claim)["status"] == "factual_mismatch"


def test_missing_service_label_stays_missing_in_model_and_answer():
    transport = FixtureTransport(fixture("richmond_blackburn", missing_label=True))
    response = get_departures_response(1162, max_results=20, config=transport.config, transport=transport)
    assert response.departures[0].destination_name is None
    text = answer("richmond_blackburn", omit_service_label=True)
    assert check_answer(spec("richmond_blackburn", missing_label=True), text)["status"] == "verified"
    assert check_answer(spec("richmond_blackburn", missing_label=True), text + " PTV service destination: Blackburn.")["passed"] is False


def test_mere_destination_label_is_not_evidence_of_a_confirmed_requested_stop():
    text = answer("richmond_blackburn").replace("Stops at Blackburn.\n", "")
    assert check_answer(spec("richmond_blackburn"), text)["passed"] is False


def test_new_role_checks_are_opt_in_and_leave_historical_presentation_contracts_unchanged():
    legacy = spec("richmond_blackburn")
    legacy.pop("destination_presentation")
    text = "From Richmond to Blackburn:\n- Lilydale: estimated 13:19 AEDT (scheduled 13:18 AEDT), platform 1."
    assert check_answer(legacy, text)["status"] == "verified"


def test_agent_policy_uses_ptv_field_semantics_and_preserves_existing_count_rules():
    policy = " ".join(agent.INSTRUCTIONS.split())
    for phrase in ("Lead with that passenger journey", "PTV's run destination name", "not direction_id",
                   "not independent proof of a physical terminus or train headsign", "Only returned confirmed matches",
                   "Never label Parliament simply 'Destination'", "even when its PTV destination label matches that station",
                   "otherwise use limit=3 (use 1 when asked for the next train)", "unless another count was requested"):
        assert phrase in policy
    assert agent.MAX_TOOL_ROUNDS == 5
    assert agent_tools.DESTINATION_CANDIDATE_LIMIT == 20 and agent_tools.DESTINATION_PATTERN_REQUEST_LIMIT == 10
