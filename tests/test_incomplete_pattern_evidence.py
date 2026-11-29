from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import socket
from typing import get_args

import httpx
import httpx2
import pytest

import agent
from agent_trace import AgentTrace
from benchmarks.destination import ControlledTimer, TimedFixtureTransport, fixture_for
from destination_diagnostics import build_diagnostics
from destination_service import get_departures_to_destination
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
from models import IncompleteSubreason, PatternStop, StoppingPattern
from ptv import PTVConfig
from stopping_pattern_service import verify_destination
from streamlit_diagnostics import capture_snapshot, snapshot_json


REFERENCE = datetime(2026, 11, 28, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Incomplete-pattern diagnostics must remain offline")
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def pattern():
    fixture = fixture_for(dict(case_id="evidence", source_count=1), REFERENCE)
    body = fixture["responses"][1]["response"]["body"]
    return StoppingPattern(run_ref="bench-0", route_type=0, departures=body["departures"],
                           run=body["runs"]["bench-0"], stops={int(key): value for key, value in body["stops"].items()}, health=1)


@pytest.mark.parametrize("field,flag", [
    ("stop_id", "missing_departure_stop_id"), ("departure_sequence", "missing_departure_sequence"),
    ("run_ref", "missing_departure_run_ref"), ("route_id", "missing_departure_route_id"),
])
def test_each_required_departure_field_keeps_unknown_decision(field, flag):
    data = pattern()
    setattr(data.departures[-1], field, None)
    result = verify_destination(data, 1162, 9002)
    assert (result.status, result.reason) == ("unknown", "incomplete_pattern")
    assert result.incomplete_evidence.subreasons == [flag]
    assert result.incomplete_evidence.phase == "departure_fields"
    assert result.incomplete_evidence.evidence_context == "positive_stop_pair_observed"
    assert "incomplete_evidence" not in result.model_dump()


@pytest.mark.parametrize("field,flag", [
    ("run_ref", "missing_run_ref"), ("route_id", "missing_run_route_id"),
    ("route_type", "missing_run_route_type"), ("final_stop_id", "missing_final_stop_id"),
])
def test_missing_run_completeness_fields_do_not_prove_a_negative(field, flag):
    data = pattern()
    setattr(data.run, field, None)
    result = verify_destination(data, 1162, 9999)
    assert (result.status, result.reason) == ("unknown", "incomplete_pattern")
    assert result.incomplete_evidence.subreasons == [flag]
    assert result.incomplete_evidence.phase == "negative_completeness"
    assert result.incomplete_evidence.evidence_context == "negative_completeness_required"
    assert verify_destination(data, 1162, 9002).status == "served"


@pytest.mark.parametrize("change,flag", [
    ("run", "missing_run_metadata"), ("stops", "missing_stop_expansion"),
    ("final", "final_stop_not_last_departure"), ("trailing", "trailing_skipped_stops"),
    ("missing_expanded", "expanded_stops_missing_accounted_ids"),
    ("extra_expanded", "expanded_stops_include_unaccounted_ids"),
    ("expanded_id", "missing_expanded_stop_id"),
    ("expanded_type", "missing_expanded_stop_route_type"),
])
def test_negative_completeness_conditions_correspond_to_existing_predicates(change, flag):
    data = pattern()
    if change in {"run", "stops"}:
        setattr(data, change, None)
    elif change == "final":
        data.run.final_stop_id = 9002
    elif change == "trailing":
        data.departures[-1].skipped_stops = [PatternStop(stop_id=9004, route_type=0)]
        data.stops[9004] = PatternStop(stop_id=9004, route_type=0)
    elif change == "missing_expanded":
        del data.stops[9002]
    elif change == "extra_expanded":
        data.stops[9004] = PatternStop(stop_id=9004, route_type=0)
    elif change == "expanded_id":
        data.stops[9002].stop_id = None
    else:
        data.stops[9002].route_type = None
    data = StoppingPattern.model_validate(data.model_dump())
    result = verify_destination(data, 1162, 9999)
    assert (result.status, result.reason) == ("unknown", "incomplete_pattern")
    assert result.incomplete_evidence.subreasons == [flag]


def test_all_missing_structural_flags_are_retained_without_inventing_completeness_failures():
    data = pattern().model_dump()
    data["departures"][0]["stop_id"] = None
    data["departures"][0]["departure_sequence"] = None
    data["departures"][1]["run_ref"] = None
    data["departures"][2]["route_id"] = None
    data["departures"][2]["skipped_stops"] = [{"stop_id": None}]
    result = verify_destination(StoppingPattern.model_validate(data), 1162, 9002)
    assert set(result.incomplete_evidence.subreasons) == {
        "missing_departure_stop_id", "missing_departure_sequence", "missing_departure_run_ref",
        "missing_departure_route_id", "missing_skipped_stop_id"}
    assert result.incomplete_evidence.evidence_context == "stop_pair_not_established"


def test_skipped_stop_identifier_path_and_multiple_negative_conditions():
    data = pattern().model_dump()
    data["departures"][0]["skipped_stops"] = [{"stop_id": None}]
    result = verify_destination(StoppingPattern.model_validate(data), 1162, 9002)
    assert result.reason == "incomplete_pattern"
    assert result.incomplete_evidence.phase == "skipped_stop_identifiers"
    assert result.incomplete_evidence.subreasons == ["missing_skipped_stop_id"]
    data = pattern()
    data.run = None
    data.stops = None
    result = verify_destination(data, 1162, 9999)
    assert result.incomplete_evidence.subreasons == ["missing_run_metadata", "missing_stop_expansion"]


@pytest.mark.parametrize("status,destination", [("served", 9002), ("not_served", 9999)])
def test_complete_decisions_have_no_incomplete_diagnostics(status, destination):
    result = verify_destination(pattern(), 1162, destination)
    assert result.status == status and result.incomplete_evidence is None


def test_identity_conflict_is_not_misclassified_as_incomplete():
    data = pattern()
    data.run.run_ref = "different-run"
    result = verify_destination(data, 1162, 9999)
    assert result.reason == "run_identity_mismatch" and result.incomplete_evidence is None


def test_aggregate_is_trace_only_finite_and_exportable_without_payloads():
    case = dict(case_id="aggregate", source_count=3, requested=2,
                pattern_outcomes={"0": "incomplete", "1": "incomplete"})
    timer = ControlledTimer()
    transport = TimedFixtureTransport(fixture_for(case, REFERENCE), timer)
    board = get_departures_to_destination(1162, 9002, limit=2, config=transport.config, transport=transport,
        timer=timer, clock=lambda: REFERENCE + timedelta(seconds=timer.elapsed))
    summary = board.diagnostics.incomplete_pattern_evidence.model_dump()
    assert summary == {"scope": "all_selected_candidate_outcomes", "candidate_outcomes": 2,
        "annotated_outcomes": 2, "subreason_counts": {"missing_departure_sequence": 2},
        "phase_counts": {"departure_fields": 2}, "evidence_context_counts": {"stop_pair_not_established": 2}}
    assert board.diagnostics.unknown_by_reason == {"incomplete_pattern": 2}
    assert all("incomplete_evidence" not in row["verification"] for row in board.model_dump()["candidates"])
    diagnostics = board.diagnostics.model_dump(mode="json")
    diagnostics["incomplete_pattern_evidence"]["subreason_counts"].update({
        "signature=secret": 99, "missing_run_ref": "secret", "missing_final_stop_id": -1,
        "missing_run_metadata": True})
    diagnostics["raw_pattern"] = {"signature": "secret"}
    trace = AgentTrace()
    trace.record_tool("get_departures_to_destination", "call", {"limit": 2}, {"ok": True}, diagnostics=diagnostics)
    exported = capture_snapshot(trace, chat_turn=1)
    saved = exported["trace"]["tool_calls"][0]
    assert saved["diagnostics"]["incomplete_pattern_evidence"] == summary
    assert "diagnostics" not in saved["result"]
    assert "secret" not in snapshot_json(exported) and "raw_pattern" not in snapshot_json(exported)
    assert set(summary["subreason_counts"]) <= set(get_args(IncompleteSubreason))
    assert len(json.dumps(summary)) < 600 and transport.miss_count == 0
    board.candidates[0].exclusion_reason = "past_departure"
    rebuilt = build_diagnostics(board, None)
    assert rebuilt.incomplete_pattern_evidence.candidate_outcomes == 2
    assert rebuilt.unknown_by_reason == {"incomplete_pattern": 1}
    # Historical outcomes without new evidence remain explicitly unannotated.
    for row in board.candidates:
        row.verification.incomplete_evidence = None
    rebuilt = build_diagnostics(board, None).incomplete_pattern_evidence
    assert rebuilt.candidate_outcomes == 2 and rebuilt.annotated_outcomes == 0
    assert rebuilt.subreason_counts == {}


def test_incomplete_trace_adds_no_model_tokens_and_keeps_agent_results_identical(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("The agent must use the supplied scripted client")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)

    class Client(ScriptedClient):
        def __init__(self):
            super().__init__([
                {"tool": "search_stations", "arguments": {"query": "Richmond"}},
                {"tool": "search_stations", "arguments": {"query": "Blackburn"}},
                {"tool": "get_departures_to_destination", "arguments": {
                    "origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 1}},
                {"answer": "A confirmed service with earlier uncertainty."}])
            self.requests = []

        def create(self, **kwargs):
            self.requests.append(deepcopy(kwargs))
            return super().create(**kwargs)

    clients = [Client(), Client()]
    trace = AgentTrace()
    for client, collector in zip(clients, (None, trace)):
        fixture = fixture_for(dict(case_id="agent-evidence", source_count=2,
                                  pattern_outcomes={"0": "incomplete"}), REFERENCE)
        fixture["responses"][:0] = [{"request": {"method": "GET", "path": f"/v3/search/{name}",
            "query": {"route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false",
                      "match_route_by_suburb": "false"}}, "response": {"status_code": 200,
            "body": {"stops": [{"stop_id": stop_id, "stop_name": name, "route_type": 0}]}}}
            for name, stop_id in (("Richmond", 1162), ("Blackburn", 9002))]
        transport = FixtureTransport(fixture)
        with transport.reference_time():
            answer = agent.answer_question("Next train from Richmond to Blackburn?", client=client,
                model="scripted-offline", trace=collector, ptv_config=transport.config, ptv_transport=transport)
        assert answer == "A confirmed service with earlier uncertainty." and transport.miss_count == 0
    assert clients[0].requests == clients[1].requests
    entry = trace.tool_calls[-1]
    assert entry["diagnostics"]["incomplete_pattern_evidence"]["subreason_counts"] == {"missing_departure_sequence": 1}
    outputs = [item["output"] for request in clients[1].requests for item in request["input"]
               if isinstance(item, dict) and item.get("type") == "function_call_output"]
    assert "incomplete_pattern_evidence" not in json.dumps(outputs)
    assert "incomplete_evidence" not in json.dumps(outputs)
