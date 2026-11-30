"""Frozen, fixture-backed time constraints from chat to signed PTV requests."""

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
import app_safety
import ptv
from agent_presentation import PresentationCollector
from agent_tools import ToolContext, execute_tool
from agent_trace import AgentTrace
from benchmarks.destination import fixture_for
from conversation import ConversationState, ORIGIN_CLARIFICATION
from departure_service import get_departures_with_disruptions
from departure_time import TIME_CLARIFICATION, resolve_departure_window
from destination_service import get_departures_to_destination
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient


ROOT = Path(__file__).resolve().parents[1]
INPUT = json.loads((Path(__file__).parent / "fixtures/departure_time_window.json").read_text(encoding="utf-8"))
NOW = datetime(2026, 11, 29, 7, 5, tzinfo=timezone.utc)
WINDOW = resolve_departure_window("after 8pm today", clock=lambda: NOW)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Time constraints must never use environment credentials or a live provider")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(ptv.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(app_safety, "validate_startup", lambda: None)
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "0")
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "fixed10")
    monkeypatch.delenv("HOPWISE_DESTINATION_EXTENSION_SECONDS", raising=False)


def fixture(*, timed=True, ordinary_limit=None, modify=None, as_of=NOW, expected_utc="2026-11-29T09:00:00+00:00", response_status=200):
    case = deepcopy(INPUT)
    if modify:
        modify(case)
    data = fixture_for(case, as_of)
    if response_status != 200:
        data["responses"][0]["response"] = {"status_code": response_status, "body": {"message": "Synthetic unavailable"}}
    query = data["responses"][0]["request"]["query"]
    if timed:
        query["date_utc"] = expected_utc
    if ordinary_limit is not None:
        query["max_results"] = str(ordinary_limit)
    stations = [("Bayswater", 1162), ("Box Hill", 9002)]
    data["responses"][:0] = [{"request": {"method": "GET", "path": f"/v3/search/{name}", "query": {
        "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
        "response": {"status_code": 200, "body": {"stops": [{"stop_id": stop_id, "stop_name": name,
            "stop_suburb": name, "route_type": 0}]}}} for name, stop_id in stations]
    return FixtureTransport(data)


class Client(ScriptedClient):
    def __init__(self, steps):
        super().__init__(steps)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return super().create(**kwargs)


def turn(question, transport, *, state=None, limit=2, ordinary=False, clock=None, steps=None, presentation=None):
    steps = steps or ([{"tool": "search_stations", "arguments": {"query": "Bayswater"}},
        *([] if ordinary else [{"tool": "search_stations", "arguments": {"query": "boxhill"}}]),
        {"tool": "get_departures_with_disruptions" if ordinary else "get_departures_to_destination", "arguments":
            {"stop_id": 1162, "limit": limit} if ordinary else {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": limit}},
        {"answer": "Here are the confirmed services in the requested departure window."}])
    client, collector, trace = Client(steps), presentation or PresentationCollector(), AgentTrace()
    with transport.reference_time():
        answer = agent.answer_question(question, client=client, model="scripted-offline", ptv_config=transport.config,
            ptv_transport=transport, conversation=state, presentation=collector, trace=trace, clock=clock)
    return answer, client, collector, trace


def departures_trace(trace):
    return next(row for row in trace.tool_calls if row["tool_name"].startswith("get_departures"))


def test_initial_destination_time_constraint_reaches_api_selection_trace_and_snapshot():
    transport = fixture()
    _, client, collector, trace = turn("Next two trains from Bayswater to Box Hill after 8pm today?", transport)
    snapshot = collector.snapshot
    assert [row.run_ref for row in snapshot.services] == ["bench-3", "bench-5"]
    assert snapshot.departure_window == WINDOW and snapshot.retrieved_at_utc == NOW
    assert snapshot.services[0].scheduled_departure_utc.isoformat() == "2026-11-29T08:58:00+00:00"
    assert snapshot.services[0].estimated_departure_utc.isoformat() == "2026-11-29T09:01:00+00:00"
    assert snapshot.services[1].estimated_departure_utc is None
    assert snapshot.services[1].delay_seconds is None
    call = departures_trace(trace)
    assert call["arguments"] == {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 2}
    assert call["result"]["departure_window"]["start_utc"] == "2026-11-29T09:00:00Z"
    assert call["result"]["search_metadata"]["max_pattern_requests"] == 10
    assert call["result"]["search_metadata"]["pattern_requests"] == 2
    # Exactly two station requests, one retimed board, two patterns. No calls for
    # the 18:19, 19:09, exact-boundary, early-estimated or next-day records.
    assert sum(transport.match_counts) == 5 and transport.miss_count == 0
    assert transport.match_counts[2] == 1
    assert "Validated departure window" in client.requests[0]["input"][-2]["content"]


def test_followups_retain_stations_and_window_change_count_and_retrieve_fresh_data():
    state = ConversationState()
    first = fixture(timed=False)
    turn("Next trains from Bayswater to Box Hill?", first, state=state, limit=3)
    assert state.departure_window is None
    second = fixture()
    _, _, old, _ = turn("How about trains after 8pm today?", second, state=state)
    assert state.station_name == "Bayswater" and state.destination_name == "Box Hill" and state.departure_window == WINDOW
    third = fixture(modify=lambda case: case["platforms"].update({"3": "7"}))
    _, _, fresh, trace = turn("Show me two trains", third, state=state)
    assert state.departure_limit == 2 and state.departure_window == WINDOW
    assert fresh.snapshot.services[0].platform_number == "7" and old.snapshot.services[0].platform_number == "1"
    assert departures_trace(trace)["arguments"]["limit"] == 2
    assert second.match_counts[2] == third.match_counts[2] == 1
    assert sum(second.match_counts) == 6  # Default three, without an explicit preference.
    assert sum(third.match_counts) == 5  # The subsequent explicit count is two.
    assert first.miss_count == second.miss_count == third.miss_count == 0


def test_replacing_time_context_and_explicit_now_clearing_it():
    state = ConversationState("Bayswater", 2, "Box Hill", WINDOW)
    replacement = fixture(expected_utc="2026-11-29T10:00:00+00:00")
    turn("What about after 9pm today?", replacement, state=state)
    assert state.departure_window.start_utc.isoformat() == "2026-11-29T10:00:00+00:00"
    unfiltered = fixture(timed=False)
    turn("Show next trains now", unfiltered, state=state)
    assert state.departure_window is None and unfiltered.match_counts[2] == 1
    assert state.station_name == "Bayswater" and state.destination_name == "Box Hill"


def test_no_estimate_and_pre_threshold_records_use_the_right_time_source_on_an_ordinary_board():
    transport = fixture(ordinary_limit=3)
    _, _, collector, trace = turn("Trains from Bayswater after 8pm today", transport, ordinary=True, limit=3)
    assert [row.run_ref for row in collector.snapshot.services] == ["bench-3", "bench-5", "bench-6"]
    assert collector.snapshot.services[0].delay_seconds == 180
    assert collector.snapshot.services[1].delay_status == "unknown"
    assert departures_trace(trace)["result"]["time_filter_metadata"]["complete_timetable"] is False
    assert sum(transport.match_counts) == 2 and transport.miss_count == 0


def test_time_filter_runs_before_candidate_truncation_and_pattern_budget_spending():
    transport = fixture(ordinary_limit=2)
    result = get_departures_to_destination(1162, 9002, limit=2, candidate_limit=2, max_pattern_requests=2,
        departure_window=WINDOW, clock=lambda: NOW, config=transport.config, transport=transport)
    assert [row.departure.run_ref for row in result.matches] == ["bench-3", "bench-5"]
    assert result.metadata.pattern_requests == 2
    assert result.diagnostics.preselection.time_window_excluded == 5
    assert result.diagnostics.preselection.raw_records == 8 and result.diagnostics.preselection.selected_candidates == 2


def test_inclusive_at_request_can_return_the_exact_boundary_service():
    transport = fixture()
    _, _, collector, trace = turn("Next train from Bayswater to Box Hill at 8pm today", transport, limit=1)
    assert collector.snapshot.services[0].run_ref == "bench-2"
    assert not collector.snapshot.departure_window.strictly_after
    assert departures_trace(trace)["result"]["search_metadata"]["pattern_requests"] == 1


def test_unorderable_source_service_stays_unknown_in_a_time_filtered_destination_search():
    transport = fixture(modify=lambda case: case["time_overrides"].update({"0": {"scheduled": None, "estimated": None}}))
    result = get_departures_to_destination(1162, 9002, limit=2, departure_window=WINDOW,
        clock=lambda: NOW, config=transport.config, transport=transport)
    assert [row.departure.run_ref for row in result.matches] == ["bench-3", "bench-5"]
    assert result.diagnostics.ordering.untimed == 1 and result.status == "partial"
    assert result.diagnostics.outside_selection_unknown_by_reason["missing_departure_time"] == 1
    assert not result.diagnostics.ordering.prefix_resolved_within_window


@pytest.mark.parametrize("kind", ["empty", "all_before", "unverifiable", "api_failure"])
def test_empty_unknown_and_failed_time_searches_are_distinct(kind):
    def change(case):
        if kind == "all_before":
            case.update(source_count=2)
        elif kind == "unverifiable":
            case["pattern_outcomes"].update({"3": "incomplete", "5": "unavailable"})
        elif kind == "empty":
            case.update(source_count=0)
    transport = fixture(modify=change)
    if kind == "api_failure":
        # Fixed realistic HTTP error through the real client's controlled path.
        data = fixture_for(deepcopy(INPUT), NOW)
        data["responses"][0]["request"]["query"]["date_utc"] = "2026-11-29T09:00:00+00:00"
        data["responses"][0]["response"] = {"status_code": 503, "body": {"message": "Synthetic unavailable"}}
        transport = FixtureTransport(data)
    result = get_departures_to_destination(1162, 9002, limit=3, departure_window=WINDOW,
        clock=lambda: NOW, config=transport.config, transport=transport)
    assert not result.matches and transport.miss_count == 0
    if kind == "empty":
        assert result.reason == "no_candidates_returned" and result.metadata.pattern_requests == 0
    elif kind == "all_before":
        assert result.reason == "no_candidates_in_requested_time_window" and result.metadata.pattern_requests == 0
    elif kind == "unverifiable":
        assert result.reason == "no_confirmed_matches_unverifiable" and result.metadata.unknown_verifications == 3
    else:
        assert result.status == "unavailable" and result.reason == "departure_board_unavailable"


def test_earlier_unknown_within_window_and_budget_shortfall_remain_explicit():
    transport = fixture(modify=lambda case: case["pattern_outcomes"].update({"3": "incomplete", "5": "incomplete"}))
    result = get_departures_to_destination(1162, 9002, limit=2, max_pattern_requests=1,
        departure_window=WINDOW, clock=lambda: NOW, config=transport.config, transport=transport)
    assert not result.matches and result.status == "partial"
    assert result.metadata.pattern_requests == 1 and result.metadata.pattern_budget_skips == 2
    assert result.diagnostics.unknown_by_reason == {"incomplete_pattern": 1, "pattern_request_limit": 2}
    assert result.diagnostics.preselection.time_window_excluded == 5
    transport = fixture(modify=lambda case: case["pattern_outcomes"].update({"3": "incomplete"}))
    result = get_departures_to_destination(1162, 9002, limit=1, departure_window=WINDOW,
        clock=lambda: NOW, config=transport.config, transport=transport)
    assert result.matches[0].departure.run_ref == "bench-5" and result.diagnostics.ordering.earlier == 1
    assert not result.diagnostics.ordering.prefix_resolved_within_window


@pytest.mark.parametrize("question,as_of,expected", [
    ("Tomorrow morning at 9", NOW, "2026-11-29T22:00:00+00:00"),
    ("Tomorrow at 12:15am", datetime(2026, 12, 31, 12, 45, tzinfo=timezone.utc), "2026-12-31T13:15:00+00:00"),
])
def test_future_and_cross_midnight_requests_are_retimed_at_the_api(question, as_of, expected):
    transport = fixture(as_of=as_of, expected_utc=expected, modify=lambda case: case.update(source_count=1))
    _, _, collector, _ = turn(question, transport, clock=lambda: as_of)
    assert not collector.snapshot.services  # Earlier fixture records are never substitutes.
    assert collector.snapshot.departure_window.start_utc.isoformat() == expected
    assert transport.match_counts[2] == 1 and sum(transport.match_counts) == 3


@pytest.mark.parametrize("question", ["After 8?", "Tomorrow morning", "Before 8pm", "After 5pm today"])
def test_invalid_time_is_fact_free_clarification_without_provider_calls_or_state_overwrite(question):
    state = ConversationState("Bayswater", 2, "Box Hill", WINDOW)
    transport = fixture()
    answer, client, collector, trace = turn(question, transport, state=state, steps=[{"answer": "unused"}])
    assert answer == TIME_CLARIFICATION and not client.requests and not trace.tool_calls
    assert collector.snapshot is None and state.departure_window == WINDOW
    assert sum(transport.match_counts) == 0


def test_missing_station_retains_only_validated_time_intent_and_sessions_are_isolated():
    first, second = ConversationState(), ConversationState()
    _, _, collector, _ = turn("After 8pm today?", fixture(), state=first, steps=[{"answer": ORIGIN_CLARIFICATION}])
    assert first.departure_window == WINDOW and first.station_name is None and collector.snapshot is None
    assert second.departure_window is second.station_name is None
    first.reset()
    assert first.preferences() == {"station_name": None, "departure_limit": None}


def test_model_can_request_fact_free_time_clarification_without_retrieval():
    state = ConversationState("Bayswater", 2, "Box Hill", WINDOW)
    transport = fixture()
    answer, client, collector, trace = turn("After supper?", transport, state=state,
        steps=[{"answer": TIME_CLARIFICATION}])
    assert answer == TIME_CLARIFICATION and len(client.requests) == 1
    assert collector.snapshot is None and not trace.tool_calls and sum(transport.match_counts) == 0
    assert state.departure_window == WINDOW


def test_expired_remembered_window_asks_again_instead_of_using_departures_now():
    state = ConversationState("Bayswater", 2, "Box Hill", WINDOW)
    transport = fixture()
    answer, _, collector, _ = turn("Two more", transport, state=state, clock=lambda: WINDOW.end_utc)
    assert "window has ended" in answer and collector.snapshot is None
    assert sum(transport.match_counts) == 0  # An expired continuation is rejected before any provider request.


def test_ambiguous_station_does_not_authorize_a_departure_lookup_or_replace_station_preferences():
    state = ConversationState("Bayswater", 2, "Box Hill", WINDOW)
    data = fixture_for(deepcopy(INPUT), NOW)
    data["responses"].insert(0, {"request": {"method": "GET", "path": "/v3/search/Rich", "query": {
        "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
        "response": {"status_code": 200, "body": {"stops": [
            {"stop_id": 5001, "stop_name": "Richmond", "route_type": 0},
            {"stop_id": 5002, "stop_name": "East Richmond", "route_type": 0}]}}})
    transport = FixtureTransport(data)
    answer, _, collector, _ = turn("After 8pm from Rich instead?", transport, state=state,
        steps=[{"tool": "search_stations", "arguments": {"query": "Rich"}}])
    assert "Richmond" in answer and collector.snapshot is None
    assert state.station_name == "Bayswater" and state.destination_name == "Box Hill"
    assert state.departure_window == WINDOW and sum(transport.match_counts) == 1


@pytest.mark.parametrize("kind", ["empty", "api_failure"])
def test_empty_or_failed_followup_preserves_time_intent_but_never_reuses_a_successful_board(kind):
    state = ConversationState()
    _, _, first, _ = turn("Bayswater to Box Hill after 8pm", fixture(), state=state)
    later = (fixture(modify=lambda case: case.update(source_count=0)) if kind == "empty"
             else fixture(response_status=503))
    _, _, second, trace = turn("Show two more", later, state=state)
    assert first.snapshot.services
    if kind == "empty":
        assert second.snapshot.services == ()
        assert second.snapshot.departure_window == first.snapshot.departure_window
        assert departures_trace(trace)["result"]["reason"] == "no_candidates_returned"
    else:
        assert second.snapshot is None and not departures_trace(trace)["ok"]
        assert departures_trace(trace)["result"]["reason"] == "departure_board_unavailable"
    assert state.departure_window == WINDOW and sum(later.match_counts) == 3


def test_missing_departure_times_remain_unknown_with_a_visible_board_qualification():
    transport = fixture(ordinary_limit=2, modify=lambda case: case["time_overrides"].update(
        {"0": {"scheduled": None, "estimated": None}}))
    _, _, collector, trace = turn("Next two trains from Bayswater after 8pm today", transport, ordinary=True)
    assert [row.run_ref for row in collector.snapshot.services] == ["bench-3", "bench-5"]
    assert "unavailable departure times" in collector.snapshot.passenger_search_description
    assert departures_trace(trace)["result"]["time_filter_metadata"]["unverifiable_times"] == 1


def test_standalone_line_query_does_not_modify_the_departure_window_or_stations(monkeypatch):
    import line_disruption_service
    from models import LineDisruptions, TrainRoute

    state = ConversationState("Bayswater", 2, "Box Hill", WINDOW)
    before = state.preferences()
    lookup = Mock(return_value=LineDisruptions(line_name="Belgrave", status="no_records",
        line=TrainRoute(route_id=9900, route_name="Belgrave", route_type=0)))
    monkeypatch.setattr(line_disruption_service, "get_line_disruptions", lookup)
    turn("Any disruptions on the Belgrave line?", fixture(), state=state, steps=[
        {"tool": "get_line_disruptions", "arguments": {"line_name": "Belgrave"}},
        {"answer": "No notice records returned; this does not guarantee normal operation."}])
    assert state.preferences() == before and lookup.call_count == 1


def test_invented_time_tool_arguments_are_rejected_without_provider_access():
    context = ToolContext(known_stop_ids={1162}, departure_window=WINDOW)
    result = execute_tool("get_departures_with_disruptions",
        '{"stop_id":1162,"limit":2,"date_utc":"2026-11-29T07:00:00Z"}', context)
    assert not result["ok"] and result["error"]["code"] == "invalid_arguments"


def test_client_validates_aware_date_and_encodes_utc_inside_signed_request():
    requests = []
    def respond(request):
        requests.append(request)
        assert request.url.params["date_utc"] == "2026-11-29T09:00:00+00:00"
        assert request.url.params["signature"] and request.url.params["devid"] == "synthetic"
        return httpx.Response(200, json={"departures": []})
    config = ptv.PTVConfig("synthetic", "synthetic-key", "https://ptv.example")
    transport = httpx.MockTransport(respond)
    ptv.get_departures(1162, date_utc=WINDOW.start_utc, config=config, transport=transport)
    assert len(requests) == 1
    with pytest.raises(ValueError, match="timezone-aware"):
        ptv.get_departures(1162, date_utc=NOW.replace(tzinfo=None), config=config, transport=transport)
    assert len(requests) == 1


def test_streamlit_keeps_window_visible_historical_and_clears_it_on_reset(monkeypatch):
    transports = []
    def answer(question, *, conversation, presentation, trace=None):
        transport = fixture()
        transports.append(transport)
        turn(question, transport, state=conversation, presentation=presentation)
        return "Duplicate narrative must not be rendered."
    fake = Mock(side_effect=answer)
    monkeypatch.setattr(agent, "answer_question_from_env", fake)
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    application.chat_input[0].set_value("Next two trains from Bayswater to Box Hill after 8pm today?").run()
    assert not application.exception
    texts = "\n".join(item.value for item in application.chat_message[1].markdown)
    assert "Departures after 8:00 pm on Sun 29 Nov 2026" in texts
    assert "8:01 pm · Est." in [row.value for row in application.chat_message[1].subheader]
    assert "Scheduled 8:05 pm" in [row.value for row in application.chat_message[1].subheader]
    assert "arrival" not in texts.lower() and "Duplicate narrative" not in texts
    old = deepcopy(application.session_state["chat_messages"])
    counts = transports[0].match_counts
    application.run()
    assert application.session_state["chat_messages"] == old and transports[0].match_counts == counts
    fake.assert_called_once()
    application.button(key="new_conversation").click().run()
    assert not application.session_state["chat_messages"]
    assert application.session_state["conversation_state"].departure_window is None
    fake.assert_called_once()
