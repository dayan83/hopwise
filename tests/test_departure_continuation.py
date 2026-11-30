"""Reproducible continuation sequences: real services, fixed HTTP, scripted LLM."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import httpx2
from openai import APIError
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import agent
import app_safety
from agent_presentation import PresentationCollector
from agent_trace import AgentTrace
from benchmarks.destination import fixture_for
from conversation import ConversationState, ORIGIN_CLARIFICATION
from departure_continuation import (CONTINUATION_CLARIFICATION, ContinuationCursor,
                                    ServiceIdentity, additional_count)
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient


ROOT = Path(__file__).resolve().parents[1]
SCENARIO = json.loads((Path(__file__).parent / "fixtures/departure_continuation.json").read_text())
NOW = datetime.fromisoformat(SCENARIO["as_of_utc"])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Continuation tests must never load real credentials or call live providers")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(agent.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(app_safety, "validate_startup", lambda: None)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "fixed10")
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "0")


def fixture(*, case=None, window=True, ordinary=False, count=3, now=NOW, modify=None):
    data = fixture_for(case or deepcopy(SCENARIO), NOW)
    data["as_of_utc"] = now.isoformat()
    query = data["responses"][0]["request"]["query"]
    if window:
        query["date_utc"] = "2026-11-30T05:00:00+00:00" if window is True else window
    if ordinary:
        query["max_results"] = str(count)
    if modify:
        modify(data)
    searches = []
    for name, stop_id in (("Bayswater", 1162), ("Box Hill", 9002)):
        searches.append({"request": {"method": "GET", "path": f"/v3/search/{name}", "query": {
            "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
            "response": {"status_code": 200, "body": {"stops": [{"stop_id": stop_id, "stop_name": name, "stop_suburb": name, "route_type": 0}]}}})
    data["responses"][:0] = searches
    transport = FixtureTransport(data)
    transport.specification = data
    return transport


def turn(state, question, *, transport=None, count=3, ordinary=False, final_error=False, presentation=None):
    transport = transport or fixture()
    script = [{"tool": "search_stations", "arguments": {"query": "Bayswater"}},
              *([] if ordinary else [{"tool": "search_stations", "arguments": {"query": "Box Hill"}}]),
              {"tool": "get_departures_with_disruptions" if ordinary else "get_departures_to_destination", "arguments":
                  {"stop_id": 1162, "limit": count} if ordinary else {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": count}},
              {"answer": "Use the fresh structured board; fewer confirmed services do not mean no later trains operate."}]
    base, requests = ScriptedClient(script), []
    def create(**kwargs):
        requests.append(deepcopy(kwargs))
        if final_error and len(requests) == len(script):
            raise APIError("synthetic SDK failure", request=httpx2.Request("POST", "https://synthetic.invalid"), body=None)
        return base.create(**kwargs)
    client = SimpleNamespace(responses=SimpleNamespace(create=create), requests=requests)
    collector, trace = presentation or PresentationCollector(), AgentTrace()
    with transport.reference_time():
        answer = agent.answer_question(question, client=client, model="scripted-offline", conversation=state,
            ptv_config=transport.config, ptv_transport=transport, presentation=collector, trace=trace)
    assert transport.miss_count == 0
    return answer, collector.snapshot, trace, client


def departure_result(trace):
    return next(item for item in trace.tool_calls if item["tool_name"].startswith("get_departures"))


def runs(snapshot):
    return [row.run_ref for row in snapshot.services]


def pattern_runs(transport):
    return [row["request"]["path"].split("/")[4] for row, count in
            zip(transport.specification["responses"], transport.match_counts)
            if "/pattern/" in row["request"]["path"] for _ in range(count)]


def initial(*, window=True, ordinary=False, count=3, case=None):
    state = ConversationState("Bayswater", count, None if ordinary else "Box Hill")
    question = "Trains from Bayswater" if ordinary else "Trains from Bayswater to Box Hill"
    if window:
        question += " after 4pm today"
    result = turn(state, question, transport=fixture(case=case, window=window, ordinary=ordinary, count=count), count=count, ordinary=ordinary)
    return state, result


def test_reported_three_train_sequence_and_repeated_continuation():
    state, snapshots, shown = ConversationState("Bayswater", 3, "Box Hill"), [], set()
    original_json = None
    for index, spec in enumerate(SCENARIO["turns"]):
        transport = fixture(now=NOW + timedelta(minutes=index))
        _, snapshot, trace, client = turn(state, spec["question"], transport=transport, count=spec["limit"])
        assert runs(snapshot) == spec["runs"]
        assert [row.scheduled_departure_utc.isoformat() for row in snapshot.services] == spec["scheduled_utc"]
        assert shown.isdisjoint(runs(snapshot))
        shown.update(runs(snapshot))
        assert snapshot.departure_window.start_utc.isoformat() == "2026-11-30T05:00:00+00:00"
        assert snapshot.retrieved_at_utc == NOW + timedelta(minutes=index)
        assert len(client.requests) == 4 and sum(transport.match_counts[:3]) == 3
        assert len(pattern_runs(transport)) == spec["limit"]
        assert departure_result(trace)["arguments"]["limit"] == spec["limit"]
        if snapshots:
            assert snapshots[0].model_dump_json() == original_json
        snapshots.append(snapshot)
        original_json = original_json or snapshot.model_dump_json()
    assert state.departure_limit == 2 and len(state.continuation.shown) == 7


@pytest.mark.parametrize("question,count,expected", [
    ("Show me two trains", 2, [0, 1]), ("Show five trains", 5, [0, 1, 2, 3, 4]),
    ("Show me two more", 2, [3, 4]), ("Show five more", 5, [3, 4, 5, 6, 7]),
    ("Give me the next three", 3, [3, 4, 5]), ("Any later trains?", 3, [3, 4, 5]),
    ("What comes after those?", 3, [3, 4, 5]), ("What about the next two?", 2, [0, 1]),
    ("Just the next two, please", 2, [0, 1]),
])
def test_additional_and_absolute_counts_are_different(question, count, expected):
    state, _ = initial()
    _, snapshot, _, _ = turn(state, question, count=count)
    assert runs(snapshot) == [f"bench-{index}" for index in expected]


def test_server_applies_explicit_additional_count_to_validated_execution():
    state, _ = initial()
    _, snapshot, trace, _ = turn(state, "Show me two more", count=5)
    assert runs(snapshot) == ["bench-3", "bench-4"]
    assert departure_result(trace)["arguments"]["limit"] == snapshot.requested_count == 2


@pytest.mark.parametrize("question", ["Show me more disruptions on the Belgrave line", "Show two more notices", "Any more details?"])
def test_notice_followups_are_not_departure_continuations(question):
    assert additional_count(question, fallback=3) is None


@pytest.mark.parametrize("question", ["Show eleven more", "Show 0 more", "Show twenty more"])
def test_invalid_additional_counts_do_not_call_models(question):
    state, _ = initial()
    answer, snapshot, _, client = turn(state, question)
    assert "between one and ten" in answer and snapshot is None and client.requests == []


@pytest.mark.parametrize("state,expected", [(ConversationState(), ORIGIN_CLARIFICATION),
    (ConversationState("Bayswater", 3, "Box Hill"), CONTINUATION_CLARIFICATION)])
def test_without_a_published_board_no_cursor_is_invented(state, expected):
    answer, snapshot, _, client = turn(state, "Show me two more")
    assert answer == expected and snapshot is None and client.requests == []


def test_same_time_unshown_train_is_not_skipped():
    case = deepcopy(SCENARIO)
    case["time_overrides"]["3"]["scheduled"] = 13380
    state, (__, first, _, _) = initial(case=case)
    assert runs(first) == ["bench-0", "bench-1", "bench-2"]
    transport = fixture(case=case)
    _, snapshot, _, _ = turn(state, "Two more", transport=transport, count=2)
    assert runs(snapshot) == ["bench-3", "bench-4"]
    assert snapshot.services[0].scheduled_departure_utc == first.services[-1].scheduled_departure_utc
    assert pattern_runs(transport) == ["bench-3", "bench-4"]


def test_changed_estimates_and_platforms_do_not_create_a_new_identity():
    state, _ = initial()
    def modify(data):
        row = data["responses"][0]["response"]["body"]["departures"][0]
        row.update(estimated_departure_utc="2026-11-30T06:30:00+00:00", platform_number="99")
    transport = fixture(modify=modify)
    _, snapshot, _, _ = turn(state, "Show two more", transport=transport, count=2)
    assert runs(snapshot) == ["bench-3", "bench-4"] and "bench-0" not in pattern_runs(transport)


def test_missing_estimate_stays_scheduled_in_additional_results():
    state, _ = initial()
    _, snapshot, _, _ = turn(state, "Two more", count=2)
    assert snapshot.services[0].estimated_departure_utc is None
    assert snapshot.services[0].delay_status == "unknown" and snapshot.services[0].delay_seconds is None
    assert "Scheduled" in snapshot.services[0].departure_time_description


def test_ordinary_continuation_uses_one_twenty_record_buffer():
    state, _ = initial(window=False, ordinary=True)
    transport = fixture(window=False, ordinary=True, count=20)
    _, snapshot, _, _ = turn(state, "Show me two more", transport=transport, count=2, ordinary=True)
    assert runs(snapshot) == ["bench-3", "bench-4"]
    assert sum(transport.match_counts) == 2 and pattern_runs(transport) == []
    assert snapshot.destination is None and snapshot.departure_window is None


@pytest.mark.parametrize("outcome", ["incomplete", "unavailable"])
def test_unverified_candidate_is_not_a_non_match(outcome):
    state, _ = initial()
    case = deepcopy(SCENARIO)
    case["pattern_outcomes"] = {"3": outcome}
    _, snapshot, trace, _ = turn(state, "Two more", transport=fixture(case=case), count=2)
    assert runs(snapshot) == ["bench-4", "bench-5"]
    result = departure_result(trace)["result"]
    # One attempted unknown plus two intentionally unchecked later candidates.
    assert result["search_metadata"]["unknown_verifications"] == 3
    assert result["search_metadata"]["pattern_requests"] == 3
    assert "earlier" in snapshot.passenger_search_description


def test_twenty_candidate_and_ten_pattern_budgets_remain_bounded():
    state, _ = initial()
    case = deepcopy(SCENARIO)
    case["source_count"] = 28
    case["time_overrides"].update({str(index): {"scheduled": 13380 + (index - 2) * 900} for index in range(8, 28)})
    case["pattern_outcomes"] = {str(index): "incomplete" for index in range(3, 13)}
    transport = fixture(case=case)
    _, snapshot, trace, _ = turn(state, "Two more", transport=transport, count=2)
    metadata = departure_result(trace)["result"]["search_metadata"]
    assert len(pattern_runs(transport)) == 10 and metadata["candidates_examined"] == 20
    assert metadata["unknown_verifications"] >= 10 and metadata["search_limit_reached"]
    assert snapshot.services == () and "couldn't confirm 2 additional" in snapshot.passenger_search_description


def test_no_additional_services_keeps_cursor_and_does_not_claim_no_trains():
    state, _ = initial()
    cursor = state.continuation
    case = deepcopy(SCENARIO)
    case["source_count"] = 3
    transport = fixture(case=case)
    _, snapshot, _, _ = turn(state, "Two more", transport=transport, count=2)
    assert snapshot.services == () and state.continuation == cursor
    assert "does not establish that no later trains operate" in snapshot.passenger_search_description
    assert pattern_runs(transport) == []


@pytest.mark.parametrize("failure", ["ptv", "llm", "ambiguous"])
def test_failed_or_ambiguous_requests_do_not_advance_cursor(failure):
    state, _ = initial()
    previous = state.continuation
    def modify(data):
        if failure == "ptv":
            data["responses"][0]["response"] = {"status_code": 503, "body": {"message": "Synthetic unavailable"}}
    transport = fixture(modify=modify)
    if failure == "ambiguous":
        raw = deepcopy(transport.specification)
        raw["responses"][0]["response"]["body"]["stops"].append({"stop_id": 9999, "stop_name": "Bayswater", "route_type": 0})
        transport = FixtureTransport(raw)
    if failure == "llm":
        with pytest.raises(agent.AgentError):
            turn(state, "Two more", transport=transport, count=2, final_error=True)
    else:
        answer, snapshot, _, _ = turn(state, "Two more", transport=transport, count=2)
        assert snapshot is None
        if failure == "ambiguous":
            assert "Which station" in answer
    assert state.continuation == previous


@pytest.mark.parametrize("question,window", [("After 5pm today instead", "2026-11-30T06:00:00+00:00"),
                                            ("Next trains now", False), ("After 4pm today again", True)])
def test_explicit_time_replacement_resets_continuation(question, window):
    state, _ = initial()
    turn(state, "Show two more", count=2)
    _, snapshot, _, _ = turn(state, question, transport=fixture(window=window), count=2)
    assert runs(snapshot) == (["bench-4", "bench-5"] if window == "2026-11-30T06:00:00+00:00" else ["bench-0", "bench-1"])
    assert len(state.continuation.shown) == 2


def test_general_journey_replaces_destination_continuation():
    state, _ = initial()
    _, snapshot, _, _ = turn(state, "Show two trains from Bayswater", transport=fixture(ordinary=True, count=2), count=2, ordinary=True)
    assert snapshot.destination is None and state.continuation.destination_stop_id is None
    _, following, _, _ = turn(state, "Two more", transport=fixture(ordinary=True, count=20), count=2, ordinary=True)
    assert runs(following) == ["bench-2", "bench-3"]


def test_reset_and_untrusted_cursor_cannot_authorize_a_followup():
    state, _ = initial()
    state.reset()
    assert state.continuation is None
    assert turn(state, "Two more")[0] == ORIGIN_CLARIFICATION
    state.station_name, state.continuation = "Bayswater", {"origin_stop_id": 1162}
    assert turn(state, "Two more")[0] == CONTINUATION_CLARIFICATION


def test_concurrent_sessions_have_independent_cursors():
    def execute(count):
        state, _ = initial()
        _, snapshot, _, _ = turn(state, f"Show {count} more", count=count)
        return state, snapshot
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(execute, [1, 2]))
    assert runs(first[1]) == ["bench-3"] and runs(second[1]) == ["bench-3", "bench-4"]
    assert first[0].continuation is not second[0].continuation


def test_identity_uses_route_service_date_and_boarding_stop():
    key = ServiceIdentity(1162, 2101, "same-run", NOW)
    assert not key.same_service(ServiceIdentity(1162, 2202, "same-run", NOW))
    assert not key.same_service(ServiceIdentity(1162, 2101, "same-run", NOW + timedelta(days=1)))
    assert not key.same_service(ServiceIdentity(9002, 2101, "same-run", NOW))
    assert key.same_service(ServiceIdentity(1162, None, "same-run", NOW))


def test_different_route_at_same_time_keeps_its_service_association():
    case = deepcopy(SCENARIO)
    case["time_overrides"]["3"]["scheduled"] = 13380
    state, _ = initial(case=case)
    def modify(data):
        board = data["responses"][0]["response"]["body"]
        board["routes"]["2202"] = {"route_id": 2202, "route_name": "Another synthetic line"}
        for response in data["responses"]:
            body = response["response"]["body"]
            for row in body.get("departures", []):
                if row["run_ref"] == "bench-3":
                    row["route_id"] = 2202
            if "bench-3" in body.get("runs", {}):
                body["runs"]["bench-3"]["route_id"] = 2202
    _, snapshot, trace, _ = turn(state, "Two more", transport=fixture(case=case, modify=modify), count=2)
    assert runs(snapshot) == ["bench-3", "bench-4"]
    assert [item["departure"]["route_id"] for item in departure_result(trace)["result"]["board"]["departures"]] == [2202, 2101]


def test_same_run_ref_on_a_different_service_date_is_new():
    state, _ = initial(window=False)
    case = deepcopy(SCENARIO)
    case.update(source_count=4)
    case["time_overrides"]["3"]["scheduled"] = 10980 + 86400
    def modify(data):
        for response in data["responses"]:
            body = response["response"]["body"]
            for row in body.get("departures", []):
                if row["run_ref"] == "bench-3":
                    row["run_ref"] = "bench-0"
            if "bench-3" in body.get("runs", {}):
                details = body["runs"].pop("bench-3")
                details["run_ref"] = "bench-0"
                body["runs"]["bench-0"] = details
            response["request"]["path"] = response["request"]["path"].replace("/bench-3/", "/bench-0/")
    _, snapshot, _, _ = turn(state, "One more", transport=fixture(case=case, window=False, now=NOW + timedelta(days=1), modify=modify), count=1)
    assert runs(snapshot) == ["bench-0"]
    assert snapshot.services[0].scheduled_departure_utc == datetime(2026, 12, 1, 5, 3, tzinfo=timezone.utc)


def test_duplicate_additional_ordinary_records_do_not_fill_two_slots():
    state, _ = initial(window=False, ordinary=True)
    def modify(data):
        rows = data["responses"][0]["response"]["body"]["departures"]
        rows.insert(4, deepcopy(rows[3]))
    _, snapshot, _, _ = turn(state, "Two more", transport=fixture(window=False, ordinary=True, count=20, modify=modify), count=2, ordinary=True)
    assert runs(snapshot) == ["bench-3", "bench-4"]


def test_midnight_continuation_uses_fresh_clock_and_aware_dates():
    case = deepcopy(SCENARIO)
    case.update(source_count=3, time_overrides={"0": {"scheduled": 39000}, "1": {"scheduled": 39300}, "2": {"scheduled": 40200}})
    state = ConversationState("Bayswater", 2, "Box Hill")
    _, old, _, _ = turn(state, "Next two trains", transport=fixture(case=case, window=False, now=NOW + timedelta(seconds=38700)), count=2)
    _, fresh, _, _ = turn(state, "One more", transport=fixture(case=case, window=False, now=NOW + timedelta(seconds=39600)), count=1)
    assert runs(old) == ["bench-0", "bench-1"] and runs(fresh) == ["bench-2"]
    assert fresh.services[0].scheduled_departure_utc == datetime(2026, 11, 30, 13, 10, tzinfo=timezone.utc)


def test_streamlit_publication_reset_failure_reruns_and_historical_cards(monkeypatch):
    captured, calls = [], []
    def answer(question, *, conversation, presentation, trace=None):
        calls.append(question)
        transport = fixture(now=NOW + timedelta(minutes=len(calls)))
        value, snapshot, _, _ = turn(conversation, question, transport=transport,
                                     count=3 if len(calls) == 1 else 2, presentation=presentation)
        captured.append(snapshot.model_dump_json())
        return value
    monkeypatch.setattr(agent, "answer_question_from_env", answer)
    app = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    app.chat_input[0].set_value("Bayswater to Box Hill after 4pm today").run()
    first = deepcopy(app.session_state["chat_messages"][1]["departure_view"])
    app.chat_input[0].set_value("Show two more").run()
    assert len(calls) == 2 and app.session_state["chat_messages"][1]["departure_view"] == first
    assert [row["run_ref"] for row in app.session_state["chat_messages"][3]["departure_view"]["services"]] == ["bench-3", "bench-4"]
    app.run()
    assert len(calls) == 2
    cursor = app.session_state["conversation_state"].continuation
    def fail(question, *, conversation, presentation, **kwargs):
        conversation.continuation = None
        raise agent.AgentError("Synthetic failure")
    monkeypatch.setattr(agent, "answer_question_from_env", fail)
    app.chat_input[0].set_value("One more").run()
    assert app.session_state["conversation_state"].continuation == cursor
    def stale(question, *, conversation, presentation, **kwargs):
        conversation.continuation = None
        guard = st.session_state.submission_guard
        guard.reset(lambda active: None)
        return "Stale answer"
    monkeypatch.setattr(agent, "answer_question_from_env", stale)
    app.chat_input[0].set_value("Two more please").run()
    assert app.session_state["conversation_state"].continuation == cursor
    assert not any(message.get("content") == "Stale answer" for message in app.session_state["chat_messages"])
