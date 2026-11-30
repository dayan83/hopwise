"""Session preferences plus real service execution against fixed, synthetic PTV data."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import socket
from types import SimpleNamespace

import httpx
import httpx2
import pytest

import agent
import agent_tools
from agent_trace import AgentTrace
from conversation import (CONVERSATION_INSTRUCTIONS, DESTINATION_CLARIFICATION,
                          ORIGIN_CLARIFICATION, ConversationState)
from evals.fixture_transport import FixtureTransport
from evals.multiturn import _preferences_snapshot
from ptv import PTVConfig


RICHMOND, FLINDERS, BLACKBURN, GLEN = 1162, 9001, 9002, 9006
NAMES = {RICHMOND: "Richmond", FLINDERS: "Flinders Street", BLACKBURN: "Blackburn", GLEN: "Glen Waverley"}
REFERENCE = datetime(2026, 11, 25, 6, 1, 59, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Conversation tests must use scripted LLMs and fixed PTV responses only")

    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def call(name, arguments):
    return SimpleNamespace(type="function_call", name=name, arguments=json.dumps(arguments), call_id=name + "-call")


class ScriptedClient:
    def __init__(self, script):
        self.responses = self
        self.script = iter(script)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        value = next(self.script)
        if not isinstance(value, str):
            value = deepcopy(value)
            value.call_id = f"call-{len(self.requests)}"
        return SimpleNamespace(status="completed", output=[] if isinstance(value, str) else [value],
                               output_text=value if isinstance(value, str) else "")


def station(stop_id):
    return {"stop_id": stop_id, "stop_name": NAMES[stop_id], "stop_suburb": NAMES[stop_id], "route_type": 0}


def fixture(origin=RICHMOND, revision=0, general_limit=None):
    """Three runs: A/C stop at Blackburn, B at Glen; nonconsecutive stop sequences.

    Each revision has different run IDs, timestamps and platforms. No fixture or
    expected outcome is obtained from production calculations or live responses.
    """
    def response(path, query, body):
        return {"request": {"method": "GET", "path": path, "query": query},
                "response": {"status_code": 200, "body": body}}

    entries = [response(f"/v3/search/{name}", {
        "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false",
        "match_route_by_suburb": "false"}, {"stops": [station(stop_id)]}) for stop_id, name in NAMES.items()]
    rows, patterns, runs = [], [], {}
    for index, target in enumerate((BLACKBURN, GLEN, BLACKBURN)):
        run = f"synthetic-{origin}-v{revision}-{index}"
        scheduled = REFERENCE.replace(second=0, minute=4 + index) + timedelta(minutes=revision)
        row = {"stop_id": origin, "route_id": 2101, "direction_id": 4101, "run_ref": run,
               "scheduled_departure_utc": scheduled.isoformat(),
               "estimated_departure_utc": (scheduled + timedelta(seconds=30)).isoformat() if index == 0 else None,
               "platform_number": str(3 + revision), "disruption_ids": []}
        rows.append(row)
        runs[run] = {"run_ref": run, "route_id": 2101, "route_type": 0, "direction_id": 4101,
                     "final_stop_id": target, "destination_name": NAMES[target]}
        pattern_rows = [{**row, "departure_sequence": 10, "skipped_stops": []},
                        {**row, "stop_id": target, "departure_sequence": 50, "skipped_stops": [],
                         "scheduled_departure_utc": (scheduled + timedelta(minutes=35)).isoformat(),
                         "estimated_departure_utc": None}]
        patterns.append(response(f"/v3/pattern/run/{run}/route_type/0", {
            "date_utc": scheduled.isoformat(), "expand": ["1", "3"], "include_skipped_stops": "true",
            "include_geopath": "false", "include_advertised_interchange": "false"}, {
                "departures": pattern_rows, "stops": {str(key): station(key) for key in (origin, target)},
                "runs": {run: runs[run]}, "status": {"health": 1}}))
    entries.append(response(f"/v3/departures/route_type/0/stop/{origin}", {
        "max_results": str(general_limit if general_limit is not None else 20), "expand": ["5", "2", "3"]}, {
            "departures": rows, "runs": runs, "routes": {"2101": {"route_id": 2101, "route_name": "Synthetic line"}},
            "disruptions": {}}))
    entries.extend(patterns)
    return {"scenario_id": f"conversation-{origin}-v{revision}",
            "as_of_utc": (REFERENCE + timedelta(minutes=revision)).isoformat(), "responses": entries}


def script(origin=RICHMOND, destination=BLACKBURN, limit=1):
    return [call("search_stations", {"query": NAMES[origin]}),
            call("search_stations", {"query": NAMES[destination]}),
            call("get_departures_to_destination", {"origin_stop_id": origin,
                 "destination_stop_id": destination, "limit": limit}), "Fresh destination services."]


def run_turn(state, question, calls, data=None):
    transport = FixtureTransport(data or fixture())
    trace, client = AgentTrace(), ScriptedClient(calls)
    with transport.reference_time():
        answer = agent.answer_question(question, client=client, model="scripted", conversation=state, trace=trace,
                                       ptv_config=transport.config, ptv_transport=transport)
    assert transport.miss_count == 0
    return answer, client, trace, transport


def preferences(client):
    return json.loads(client.requests[0]["input"][0]["content"].split(": ", 1)[1])


def departures(trace):
    return [item["departure"] for item in trace.tool_calls[-1]["result"]["board"]["departures"]]


def test_origin_change_then_count_follow_up_revalidates_both_names_and_fetches_changed_board():
    state = ConversationState()
    _, first, first_trace, _ = run_turn(state, "When is the next train from Richmond to Blackburn?", script())
    assert preferences(first) == {"station_name": None, "departure_limit": None}
    assert state.preferences() == {"station_name": "Richmond", "departure_limit": 1, "destination_name": "Blackburn"}

    _, second, second_trace, second_http = run_turn(state, "What about from Flinders Street instead?",
                                                   script(FLINDERS), fixture(FLINDERS))
    assert preferences(second)["destination_name"] == "Blackburn"
    assert state.station_name == "Flinders Street" and state.destination_name == "Blackburn"
    assert second_trace.tool_calls[-1]["arguments"] == {"origin_stop_id": FLINDERS, "destination_stop_id": BLACKBURN, "limit": 1}
    assert second_http.match_counts == (0, 1, 1, 0, 1, 1, 0, 0)

    _, third, third_trace, third_http = run_turn(state, "Just the next two, please.",
                                                script(FLINDERS, limit=2), fixture(FLINDERS, revision=1))
    assert preferences(third) == {"station_name": "Flinders Street", "departure_limit": 1, "destination_name": "Blackburn"}
    assert state.preferences() == {"station_name": "Flinders Street", "departure_limit": 2, "destination_name": "Blackburn"}
    assert len(departures(third_trace)) == 2
    assert [row["run_ref"] for row in departures(third_trace)] == ["synthetic-9001-v1-0", "synthetic-9001-v1-2"]
    assert departures(third_trace)[0]["scheduled_departure_utc"] == "2026-11-25T06:05:00Z"
    assert departures(third_trace)[0]["estimated_departure_utc"] == "2026-11-25T06:05:30Z"
    assert all(row["platform_number"] == "4" for row in departures(third_trace))
    assert departures(second_trace)[0]["platform_number"] == "3"
    assert third_http.match_counts == (0, 1, 1, 0, 1, 1, 1, 1)  # Two matches require three fresh patterns.
    assert third_trace.tool_calls[-1]["result"]["search_metadata"]["max_pattern_requests"] == 10
    assert third_trace.tool_calls[-1]["result"]["search_metadata"]["candidate_limit"] == 20
    assert agent.MAX_TOOL_ROUNDS == 5 and len(third.requests) == 4
    initial_input = json.dumps(third.requests[0]["input"])
    for old_fact in ("run_ref", "stop_id", "06:04", "platform_number", "Fresh destination services"):
        assert old_fact not in initial_input
    assert departures(first_trace)[0]["run_ref"] != departures(third_trace)[0]["run_ref"]


def test_destination_change_preserves_origin_and_count_and_fetches_only_confirmed_new_target():
    state = ConversationState("Richmond", 2, "Blackburn")
    _, client, trace, transport = run_turn(state, "And to Glen Waverley instead?", script(destination=GLEN, limit=2))
    assert preferences(client)["destination_name"] == "Blackburn"
    assert state.preferences() == {"station_name": "Richmond", "departure_limit": 2, "destination_name": "Glen Waverley"}
    assert [row["run_ref"] for row in departures(trace)] == ["synthetic-1162-v0-1"]
    assert trace.tool_calls[-1]["result"]["search_metadata"]["confirmed_matches"] == 1
    assert transport.match_counts == (1, 0, 0, 1, 1, 1, 1, 1)


def test_explicit_general_question_clears_destination_and_count_follow_up_stays_general():
    state = ConversationState("Richmond", 1, "Blackburn")
    for question, limit in (("Show me the next five trains from Richmond.", 5), ("Just the next two, please.", 2)):
        data = fixture(general_limit=limit)
        data["responses"][4]["response"]["body"]["departures"] = data["responses"][4]["response"]["body"]["departures"][:limit]
        calls = [call("search_stations", {"query": "Richmond"}),
                 call("get_departures_with_disruptions", {"stop_id": RICHMOND, "limit": limit}), "Fresh general services."]
        _, client, trace, transport = run_turn(state, question, calls, data)
        assert state.destination_name is None and state.departure_limit == limit
        assert len(departures(trace)) == min(3, limit)
        assert transport.match_counts == (1, 0, 0, 0, 1, 0, 0, 0)
        assert [entry["tool_name"] for entry in trace.tool_calls] == ["search_stations", "get_departures_with_disruptions"]


@pytest.mark.parametrize("role, status", [("origin", "ambiguous"), ("destination", "ambiguous"),
                                         ("origin", "empty"), ("destination", "failed")])
def test_unresolved_changes_preserve_validated_preferences_and_stop_before_any_departures(role, status):
    state = ConversationState("Richmond", 2, "Blackburn")
    before = state.preferences()
    data = fixture()
    index = 1 if role == "origin" else 3
    entry = data["responses"][index]
    if status == "ambiguous":
        entry["request"]["path"] = "/v3/search/Ambiguous"
        entry["response"]["body"]["stops"] = [station(FLINDERS), station(GLEN)]
    elif status == "empty":
        entry["response"]["body"]["stops"] = []
    else:
        entry["response"]["status_code"] = 503
    query = "Ambiguous" if status == "ambiguous" else NAMES[FLINDERS if role == "origin" else GLEN]
    calls = ([] if role == "origin" else [call("search_stations", {"query": "Richmond"})]) + [call("search_stations", {"query": query})]
    answer, _, trace, transport = run_turn(state, f"Change the {role} to {query}", calls, data)
    assert state.preferences() == before
    assert all(entry["tool_name"] == "search_stations" for entry in trace.tool_calls)
    assert sum(transport.match_counts[4:]) == 0
    expected_text = {"ambiguous": "Which station", "empty": "No matching", "failed": "could not be retrieved"}
    assert expected_text[status] in answer


@pytest.mark.parametrize("state, question, answer", [
    (ConversationState(), "Just the next two", ORIGIN_CLARIFICATION),
    (ConversationState(None, 2, "Blackburn"), "What about from there?", ORIGIN_CLARIFICATION),
    (ConversationState("Richmond", 2), "When is the next train to there?", DESTINATION_CLARIFICATION),
])
def test_missing_required_context_can_be_clarified_without_any_api(state, question, answer):
    before = state.preferences()
    actual, _, _, transport = run_turn(state, question, [answer])
    assert actual == answer and state.preferences() == before
    assert not any(transport.match_counts)


@pytest.mark.parametrize("answer", ["The next train leaves at 17:04.", DESTINATION_CLARIFICATION + " Next train at 17:04."])
def test_clarification_exception_cannot_be_used_to_smuggle_old_departure_facts(answer):
    state = ConversationState("Richmond", 2)
    with pytest.raises(agent.AgentError, match="Fresh departure information"):
        run_turn(state, "And to there?", [answer])


@pytest.mark.parametrize("resolved", [[], [RICHMOND], [BLACKBURN]])
def test_remembered_or_injected_ids_never_authorize_a_new_destination_tool_call(resolved):
    state = ConversationState("Richmond", 2, "Blackburn")
    state.origin_stop_id = RICHMOND  # Untrusted extra attributes must never enter model preferences.
    state.destination_stop_id = BLACKBURN
    before = state.preferences()
    calls = [call("search_stations", {"query": NAMES[key]}) for key in resolved]
    calls += [script(limit=2)[2], "Stale departures."]
    client, transport, trace = ScriptedClient(calls), FixtureTransport(fixture()), AgentTrace()
    with transport.reference_time(), pytest.raises(agent.AgentError, match="Fresh departure information"):
        agent.answer_question("Just two, please", client=client, model="fake", conversation=state, trace=trace,
                              ptv_config=transport.config, ptv_transport=transport)
    expected_error = "unverified_destination_stop_id" if resolved == [RICHMOND] else "unverified_origin_stop_id"
    assert trace.tool_calls[-1]["result"]["error"]["code"] == expected_error
    assert sum(transport.match_counts[4:]) == 0 and state.preferences() == before
    assert "stop_id" not in json.dumps(preferences(client))


@pytest.mark.parametrize("search_index, error", [(0, "unverified_origin_stop_id"), (2, "unverified_destination_stop_id")])
def test_fresh_station_identity_takes_precedence_over_previous_turns_ids(search_index, error):
    state = ConversationState("Richmond", 2, "Blackburn")
    data = fixture()
    data["responses"][search_index]["response"]["body"]["stops"][0]["stop_id"] = 9999
    client, transport, trace = ScriptedClient(script(limit=2)), FixtureTransport(data), AgentTrace()
    with transport.reference_time(), pytest.raises(agent.AgentError, match="Fresh departure information"):
        agent.answer_question("Next two?", client=client, model="fake", conversation=state, trace=trace,
                              ptv_config=transport.config, ptv_transport=transport)
    assert trace.tool_calls[-1]["result"]["error"]["code"] == error
    assert sum(transport.match_counts[4:]) == 0
    assert state.preferences() == {"station_name": "Richmond", "departure_limit": 2, "destination_name": "Blackburn"}


@pytest.mark.parametrize("failure", ["board", "pattern"])
def test_follow_up_errors_do_not_reuse_previous_boards_or_discard_unknowns(failure):
    state = ConversationState()
    run_turn(state, "Richmond to Blackburn?", script())
    data = fixture(revision=1)
    entries = [data["responses"][4]] if failure == "board" else data["responses"][5:]
    for entry in entries:
        entry["response"] = {"status_code": 503, "body": {"message": "Synthetic API unavailable"}}
    _, _, trace, transport = run_turn(state, "Just the next two", script(limit=2), data)
    result = trace.tool_calls[-1]["result"]
    assert state.preferences() == {"station_name": "Richmond", "departure_limit": 2, "destination_name": "Blackburn"}
    if failure == "board":
        assert result["status"] == "unavailable" and result["ok"] is False and "board" not in result
        assert sum(transport.match_counts[5:]) == 0
    else:
        assert result["status"] == "partial" and result["search_metadata"]["unknown_verifications"] == 3
        assert result["board"]["departures"] == []
        assert transport.match_counts[4:] == (1, 1, 1, 1)


def test_missing_estimate_on_follow_up_is_not_filled_from_the_previous_board():
    state = ConversationState()
    _, _, first, _ = run_turn(state, "Next Richmond to Blackburn train?", script())
    assert departures(first)[0]["estimated_departure_utc"] is not None
    data = fixture(revision=1)
    data["responses"][4]["response"]["body"]["departures"][0]["estimated_departure_utc"] = None
    _, _, second, _ = run_turn(state, "Next two?", script(limit=2), data)
    row = departures(second)[0]
    assert row["estimated_departure_utc"] is None and row["delay_seconds"] is None
    assert row["delay_status"] == "unknown" and "real-time estimate unavailable" in row["departure_time_description"]


def test_reset_clears_all_preferences_and_new_question_needs_station_again():
    state = ConversationState("Richmond", 2, "Blackburn")
    state.reset()
    assert vars(state) == {"station_name": None, "departure_limit": None, "destination_name": None, "departure_window": None, "continuation": None, "pending_clarification": None}
    answer, client, _, transport = run_turn(state, "Just the next two", [ORIGIN_CLARIFICATION])
    assert answer == ORIGIN_CLARIFICATION and preferences(client) == {"station_name": None, "departure_limit": None}
    assert not any(transport.match_counts)


def test_separate_sessions_have_independent_origin_destination_and_count_preferences():
    first, second = ConversationState(), ConversationState()
    run_turn(first, "Richmond to Blackburn?", script())
    run_turn(second, "Flinders Street to Glen Waverley, three trains?", script(FLINDERS, GLEN, 3), fixture(FLINDERS))
    run_turn(first, "Next two?", script(limit=2), fixture(revision=1))
    assert first.preferences() == {"station_name": "Richmond", "departure_limit": 2, "destination_name": "Blackburn"}
    assert second.preferences() == {"station_name": "Flinders Street", "departure_limit": 3, "destination_name": "Glen Waverley"}
    first.reset()
    assert second.destination_name == "Glen Waverley" and second.departure_limit == 3


def test_searches_without_accepted_departure_interaction_cannot_update_station_roles():
    state = ConversationState("Richmond", 2, "Blackburn")
    calls = [call("search_stations", {"query": "Flinders Street"}), call("search_stations", {"query": "Glen Waverley"}), "Old board."]
    with pytest.raises(agent.AgentError, match="Fresh departure information"):
        run_turn(state, "Flinders Street to Glen Waverley?", calls)
    assert state.preferences() == {"station_name": "Richmond", "departure_limit": 2, "destination_name": "Blackburn"}


def test_policy_distinguishes_follow_ups_from_general_queries_without_changing_tool_schemas_or_budgets():
    policy = " ".join(CONVERSATION_INSTRUCTIONS.split())
    for rule in ("Changing only the origin preserves the destination", "changing only the destination preserves the origin",
                 "count-only follow-up retains both stations", "fresh general departure question without a destination",
                 "general departure interaction clears the destination", "Preferences authorize no stop IDs",
                 "Never reuse previous IDs, departures or stopping patterns", "validate the intended origin",
                 "the intended destination separately in this turn"):
        assert rule in policy
    assert len(agent_tools.TOOL_DEFINITIONS) == 4
    assert agent_tools.DESTINATION_CANDIDATE_LIMIT == 20 and agent_tools.DESTINATION_PATTERN_REQUEST_LIMIT == 10


def test_preference_recording_retains_destination_without_changing_legacy_snapshot_shape():
    legacy = ConversationState("Richmond", 2).preferences()
    assert _preferences_snapshot(legacy) == legacy
    preferences_with_destination = ConversationState("Richmond", 2, "Blackburn").preferences()
    assert _preferences_snapshot(preferences_with_destination) == preferences_with_destination
    assert _preferences_snapshot({**preferences_with_destination, "stop_id": 1234}) is None
