"""Passenger defaults, explicit counts and continuation, with fixed synthetic PTV data."""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import socket

import httpx
import httpx2
import pytest

import agent
from agent_presentation import PresentationCollector
from agent_trace import AgentTrace
from agent_tools import ToolContext, execute_tool
from benchmarks.destination import fixture_for
from conversation import ConversationState, ORIGIN_CLARIFICATION
from departure_continuation import requested_count
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient


ROOT = Path(__file__).resolve().parents[1]
CASE = json.loads((ROOT / "tests/fixtures/departure_continuation.json").read_text())
NOW = datetime.fromisoformat(CASE["as_of_utc"])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Count tests must use scripted responses and fixture HTTP only")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(agent.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def run(state, question, *, expected_count=3, model_limit=5, destination=False, additional=False, timed=False):
    fixture = fixture_for(deepcopy(CASE), NOW)
    query = fixture["responses"][0]["request"]["query"]
    query["max_results"] = str(20 if destination or additional else expected_count)
    if timed:
        query["date_utc"] = "2026-11-30T05:00:00+00:00"
    for name, stop_id in (("Bayswater", 1162), ("Box Hill", 9002)):
        fixture["responses"].append({"request": {"method": "GET", "path": f"/v3/search/{name}", "query": {
            "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
            "response": {"status_code": 200, "body": {"stops": [{"stop_id": stop_id,
                "stop_name": name, "stop_suburb": name, "route_type": 0}]}}})
    script = [{"tool": "search_stations", "arguments": {"query": "Bayswater"}}]
    if destination:
        script.append({"tool": "search_stations", "arguments": {"query": "Box Hill"}})
    script.extend([{"tool": "get_departures_to_destination" if destination else "get_departures_with_disruptions",
                    "arguments": {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": model_limit}
                    if destination else {"stop_id": 1162, "limit": model_limit}},
                   {"answer": "Fresh source-backed services; timetable coverage is limited."}])
    transport, collector, trace = FixtureTransport(fixture), PresentationCollector(), AgentTrace()
    with transport.reference_time():
        agent.answer_question(question, client=ScriptedClient(script), model="scripted", conversation=state,
            presentation=collector, trace=trace, ptv_config=transport.config, ptv_transport=transport)
    assert transport.miss_count == 0
    assert collector.snapshot.requested_count == expected_count
    assert trace.tool_calls[-1]["arguments"]["limit"] == expected_count
    return collector.snapshot, trace, transport


@pytest.mark.parametrize("question,count", [
    ("What are the next trains from Ringwood?", None),
    ("Next trains from Richmond", None),
    ("Next trains from Bayswater to Box Hill", None),
    ("Next train from Ringwood", 1),
    ("Show me one train", 1),
    ("Show me the next two trains", 2),
    ("Show me five trains", 5),
    ("Show me 10 trains", 10),
    ("What about the next two?", 2),
    ("Show me two more", 2),
    ("Show me three more", 3),
    ("Next trains after 4 pm today", None),
    ("Trains from platform 5", None),
    ("Are twenty trains cancelled on the Belgrave line?", None),
    ("Show twenty more notices", None),
])
def test_only_explicit_passenger_counts_become_preferences(question, count):
    assert requested_count(question) == count


@pytest.mark.parametrize("destination", [False, True])
def test_default_three_is_enforced_even_if_model_requests_five_without_an_explicit_count(destination):
    state = ConversationState()
    question = "Next trains from Bayswater" + (" to Box Hill" if destination else "")
    snapshot, trace, transport = run(state, question, destination=destination)
    assert len(snapshot.services) == 3
    assert state.departure_limit is None  # A default is not a passenger preference.
    assert snapshot.requested_count == 3
    assert len(trace.tool_calls) == (3 if destination else 2)
    if destination:
        metadata = trace.tool_calls[-1]["result"]["search_metadata"]
        assert metadata["candidate_limit"] == 20 and metadata["max_pattern_requests"] == 10
    assert sum(transport.match_counts) == (6 if destination else 2)


@pytest.mark.parametrize("count", [1, 2, 3, 5, 10])
@pytest.mark.parametrize("destination", [False, True])
def test_explicit_counts_are_not_silently_capped_at_three(count, destination):
    state = ConversationState()
    snapshot, _, _ = run(state, f"Show me {count} trains from Bayswater" + (" to Box Hill" if destination else ""),
        expected_count=count, model_limit=3, destination=destination)
    assert len(snapshot.services) == min(count, 8)  # Eight independent synthetic source services.
    assert state.departure_limit == count


@pytest.mark.parametrize("destination", [False, True])
def test_default_three_then_two_more_three_more_and_absolute_five(destination):
    state = ConversationState()
    first, _, _ = run(state, "Next trains from Bayswater" + (" to Box Hill" if destination else ""), destination=destination)
    original = first.model_dump_json()
    assert state.departure_limit is None
    second, _, _ = run(state, "Show me two more", expected_count=2, destination=destination, additional=True)
    third, _, _ = run(state, "Show me three more", expected_count=3, destination=destination, additional=True)
    assert [[row.run_ref for row in board.services] for board in (first, second, third)] == [
        ["bench-0", "bench-1", "bench-2"], ["bench-3", "bench-4"], ["bench-5", "bench-6", "bench-7"]]
    assert len(state.continuation.shown) == 8
    absolute, trace, _ = run(state, "Show me five trains", expected_count=5, destination=destination)
    assert [row.run_ref for row in absolute.services] == [f"bench-{index}" for index in range(5)]
    assert "continuation" not in trace.tool_calls[-1]["result"]
    assert state.departure_limit == 5 and first.model_dump_json() == original


def test_explicit_preference_persists_but_new_chat_restores_default():
    state = ConversationState()
    run(state, "Show me five trains from Bayswater", expected_count=5)
    snapshot, _, _ = run(state, "Next trains from Bayswater", expected_count=5, model_limit=3)
    assert len(snapshot.services) == 5 and state.departure_limit == 5
    state.reset()
    snapshot, _, _ = run(state, "Next trains from Bayswater")
    assert len(snapshot.services) == 3 and state.departure_limit is None


def test_time_filtered_default_and_explicit_count_preserve_original_window():
    state = ConversationState()
    first, _, _ = run(state, "Next trains from Bayswater after 4pm today", timed=True)
    window = state.departure_window
    assert len(first.services) == 3 and state.departure_limit is None
    second, _, _ = run(state, "Show me five trains", expected_count=5, timed=True)
    assert len(second.services) == 5 and state.departure_window is window


@pytest.mark.parametrize("question", ["Show me eleven trains", "Show me 0 trains", "Show 20 more"])
def test_existing_maximum_is_preserved_for_explicit_counts(question):
    with pytest.raises(ValueError, match="between one and ten"):
        requested_count(question)


@pytest.mark.parametrize("invalid", [0, -1, 11, True, "5"])
def test_invalid_remembered_count_cannot_bypass_the_request_maximum(invalid):
    state = ConversationState(departure_limit=invalid)
    snapshot, _, _ = run(state, "Next trains from Bayswater")
    assert snapshot.requested_count == 3


@pytest.mark.parametrize("invalid", [0, 11, True, "5"])
def test_server_count_override_is_still_subject_to_strict_tool_validation(invalid):
    context = ToolContext(result_limit=invalid)
    result = execute_tool("get_departures_with_disruptions", '{"stop_id":1162,"limit":3}', context)
    assert result["error"]["code"] == "invalid_arguments"


def clarify(state, question):
    transport = FixtureTransport(fixture_for(deepcopy(CASE), NOW))
    with transport.reference_time():
        answer = agent.answer_question(question, client=ScriptedClient([{"answer": ORIGIN_CLARIFICATION}]),
            model="scripted", conversation=state, ptv_config=transport.config, ptv_transport=transport)
    assert answer == ORIGIN_CLARIFICATION and not any(transport.match_counts)


@pytest.mark.parametrize("count", [1, 2, 5])
def test_explicit_count_survives_missing_station_clarification(count):
    state = ConversationState()
    clarify(state, f"Show me {count} trains")
    assert state.departure_limit is None
    assert state.pending_clarification.requested_count == count
    snapshot, _, _ = run(state, "Bayswater", expected_count=count, model_limit=3)
    assert len(snapshot.services) == count and state.departure_limit == count
    assert state.pending_clarification is None


def test_explicit_count_followup_while_waiting_for_station_is_retained_without_api_calls():
    state = ConversationState()
    clarify(state, "Next trains?")
    clarify(state, "What about the next two?")
    assert state.pending_clarification.requested_count == 2 and state.departure_limit is None
    snapshot, _, _ = run(state, "Bayswater", expected_count=2, model_limit=3)
    assert len(snapshot.services) == 2 and state.departure_limit == 2
