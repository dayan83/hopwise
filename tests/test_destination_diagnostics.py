from copy import deepcopy
from datetime import datetime, timedelta
import json
import socket

import httpx
import httpx2
import pytest

import agent
from agent_tools import ToolContext, execute_tool
from agent_trace import AgentTrace
from benchmarks import destination as benchmark
import destination_service as service
from destination_diagnostics import build_diagnostics
from evals.fixture_transport import FixtureMiss, FixtureTransport
from evals.multiturn import ScriptedClient
from models import DepartureBoard, DepartureWithDisruptions
from ptv import PTVConfig, get_departures_response


DATA = json.loads(benchmark.CASES_PATH.read_text(encoding="utf-8"))
REFERENCE = datetime.fromisoformat(DATA["reference_time_utc"])
CASES = {row["case_id"]: row for row in DATA["cases"]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Diagnostics tests must not load credentials or use real HTTP/LLM clients")

    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def execute(case_id="first_candidate_match", *, case=None, fixture=None, **kwargs):
    case = deepcopy(case or CASES[case_id])
    timer = benchmark.ControlledTimer()
    transport = benchmark.TimedFixtureTransport(
        fixture or benchmark.fixture_for(case, REFERENCE), timer, case.get("seconds_per_pattern", 0.25))
    options = dict(limit=case["requested"], config=transport.config, transport=transport,
                   clock=lambda: REFERENCE + timedelta(seconds=timer.elapsed), timer=timer)
    options.update(kwargs)
    return service.get_departures_to_destination(1162, 9002, **options), transport


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda row: row["case_id"])
def test_independent_benchmark_expectations(case):
    actual = benchmark.run_case(case, DATA["expected_defaults"], REFERENCE)
    assert actual["passed"], {key: (actual[key], actual["expected"][key]) for key in actual["failed_checks"]}
    assert actual["fixture_misses"] == 0
    assert sum(actual["unknown_by_reason"].values()) == actual["unknown_count"]
    assert actual["pattern_requests"] <= 10
    assert actual["coverage_scope"] == "received_response_buffer"
    assert actual["global_ordering_established"] is False


def test_cutoff_uses_returned_prefix_and_later_skips_are_intentional():
    result, transport = execute()
    assert result.metadata.confirmed_matches == 1 and len(result.matches) == 1
    assert result.metadata.pattern_requests == 1
    assert result.diagnostics.ordering.cutoff_utc == REFERENCE + timedelta(seconds=60)
    assert result.diagnostics.ordering.later == 19
    assert result.diagnostics.ordering.relevant_unknowns == 0
    assert result.diagnostics.ordering.prefix_resolved_within_window is True
    assert result.status == "partial"  # Source-window coverage remains limited.
    assert result.metadata.ordering_confidence == "resolved_within_window"
    assert result.diagnostics.eligible_prefix_skips == 19 and result.diagnostics.eligible_budget_skips == 0
    assert transport.paths[1:] == ["/v3/pattern/run/bench-0/route_type/0"]


def test_later_unknowns_still_matter_when_requested_count_is_not_fulfilled():
    result, _ = execute("later_candidates_unchecked")
    order = result.diagnostics.ordering
    assert order.returned_count == 2 and order.requested_count == 3
    assert order.prefix_resolved_within_window and not order.requested_count_fulfilled
    assert order.later == order.relevant_unknowns == 2


def test_no_match_has_no_invented_cutoff():
    result, _ = execute("first_ten_nonmatching")
    order = result.diagnostics.ordering
    assert order.cutoff_utc is None and order.prefix_resolved_within_window is None
    assert order.earlier is order.tied is order.later is None
    assert order.timed_without_cutoff == order.relevant_unknowns == 10


def test_tied_unknown_prevents_resolved_prefix():
    case = dict(case_id="tied", source_count=2, requested=1,
                time_overrides={"0": {"scheduled": 60}, "1": {"scheduled": 60}},
                pattern_outcomes={"0": "unavailable"})
    result, _ = execute(case=case)
    order = result.diagnostics.ordering
    assert (order.earlier, order.tied, order.later, order.untimed) == (0, 1, 0, 0)
    assert order.relevant_unknowns == 1 and order.prefix_resolved_within_window is False


def test_estimates_order_unknowns_instead_of_scheduled_times():
    case = dict(case_id="estimates", source_count=2, requested=1,
                time_overrides={"0": {"scheduled": 60, "estimated": 180}},
                pattern_outcomes={"0": "unavailable"})
    result, _ = execute(case=case)
    assert result.matches[0].departure.run_ref == "bench-1"
    assert result.diagnostics.ordering.cutoff_utc == REFERENCE + timedelta(seconds=120)
    assert result.diagnostics.ordering.later == 1 and result.diagnostics.ordering.earlier == 0


def test_final_freshness_exclusions_are_not_counted_as_eligible_unknowns():
    result, _ = execute("candidates_become_past")
    assert [row.departure.run_ref for row in result.matches] == ["bench-1"]
    assert result.diagnostics.eligible_candidates == 2 and result.metadata.past_excluded == 1
    assert result.diagnostics.unique_candidate_identities == 3
    assert result.diagnostics.unique_eligible_identities == 2
    assert result.diagnostics.ordering.cutoff_utc == REFERENCE + timedelta(seconds=60)
    assert result.metadata.matches_lost_to_freshness == 1


def test_missing_identifiers_are_accounted_outside_the_verification_selection():
    result, _ = execute("missing_candidate_timestamps")
    diagnostics = result.diagnostics
    assert diagnostics.invalid_source_candidates == diagnostics.unidentified_candidates == 0
    assert diagnostics.preselection.unverifiable_excluded == 1
    assert diagnostics.preselection.unorderable_excluded == 1
    assert diagnostics.outside_selection_unknown_by_reason == {"missing_boarding_details": 1, "missing_departure_time": 1}
    assert diagnostics.invalid_excluded == 0
    assert (diagnostics.ordering.earlier, diagnostics.ordering.untimed) == (1, 1)
    assert diagnostics.eligible_candidates == 1


def test_duplicate_and_conflicting_record_counts_are_distinct():
    duplicate, _ = execute("duplicate_departure_records")
    conflict, _ = execute("conflicting_duplicate_records")
    assert duplicate.diagnostics.preselection.duplicate_records == duplicate.diagnostics.preselection.duplicate_excluded == 2
    assert duplicate.diagnostics.preselection.conflicting_records == 0
    assert conflict.diagnostics.preselection.duplicate_records == 0
    assert conflict.diagnostics.preselection.conflicting_records == 2 and conflict.diagnostics.preselection.conflicting_identities == 1
    assert conflict.diagnostics.outside_selection_unknown_by_reason == {"conflicting_duplicate_departures": 2}
    assert conflict.metadata.duplicates_excluded == 0


def test_failed_fetch_incomplete_response_and_budget_skips_have_separate_counts():
    failed, _ = execute("earlier_pattern_failure")
    incomplete, _ = execute("earlier_pattern_incomplete")
    assert failed.metadata.pattern_requests == incomplete.metadata.pattern_requests == 2
    assert failed.metadata.patterns_fetched == 1 and incomplete.metadata.patterns_fetched == 2
    assert failed.diagnostics.eligible_budget_skips == incomplete.diagnostics.eligible_budget_skips == 0
    assert failed.diagnostics.unknown_by_reason == {"pattern_unavailable": 1, "prefix_not_checked": 18}
    assert incomplete.diagnostics.unknown_by_reason == {"incomplete_pattern": 1, "prefix_not_checked": 18}


def test_monotonic_stage_timings_are_independently_injectable():
    samples = iter([0.0, 0.0, 2.0, 5.0, 9.0])
    clock_calls = []

    def clock():
        clock_calls.append(True)
        return REFERENCE

    result, _ = execute("all_candidates_verified", timer=lambda: next(samples), clock=clock)
    assert result.diagnostics.timings.model_dump() == {
        "initial_departure_retrieval_seconds": 2.0, "pattern_processing_seconds": 3.0,
        "final_processing_seconds": 4.0, "total_seconds": 9.0}
    assert len(clock_calls) == 6  # Start, four verifications, and final freshness.
    assert list(samples) == []


def test_failed_source_is_unavailable_not_a_successful_empty_board():
    fixture = benchmark.fixture_for(CASES["all_candidates_verified"], REFERENCE)
    fixture["responses"][0]["response"] = {"status_code": 503, "body": {"message": "Synthetic failure"}}
    result, transport = execute("all_candidates_verified", fixture=fixture)
    diagnostics = result.diagnostics
    assert result.status == "unavailable" and result.reason == "departure_board_unavailable"
    assert diagnostics.departure_retrieval_succeeded is False
    assert diagnostics.departure_records_received is diagnostics.eligible_candidates is None
    assert diagnostics.candidate_window_excluded is None
    assert diagnostics.ordering.cutoff_utc is None and diagnostics.ordering.prefix_resolved_within_window is None
    assert diagnostics.timings.total_seconds == diagnostics.timings.initial_departure_retrieval_seconds == 1.0
    assert diagnostics.timings.pattern_processing_seconds == 0
    assert transport.match_counts[0] == 1 and sum(transport.match_counts[1:]) == 0


def test_full_buffer_validates_bad_tail_while_ordinary_client_keeps_its_contract():
    fixture = benchmark.fixture_for(CASES["candidate_window_maximum"], REFERENCE)
    # Destination selection accounts for it; the ordinary client still ignores it.
    fixture["responses"][0]["response"]["body"]["departures"][24] = {"stop_id": "malformed"}
    result, _ = execute("candidate_window_maximum", fixture=fixture)
    diagnostics = result.diagnostics
    assert diagnostics.departure_records_received == 25 and diagnostics.records_after_client_window == 20
    assert diagnostics.client_window_excluded == diagnostics.candidate_window_excluded == 5
    assert diagnostics.service_window_excluded == 0 and diagnostics.provider_remainder_count is None
    assert diagnostics.preselection.malformed_records == 1
    assert diagnostics.outside_selection_unknown_by_reason == {"candidate_window_limit": 4, "malformed_departure_record": 1}
    assert diagnostics.ordering.untimed == 1
    transport = FixtureTransport(fixture)
    response = get_departures_response(1162, max_results=20, config=transport.config, transport=transport)
    assert response.source_departure_count == 25
    assert "source_departure_count" not in response.model_dump()


def test_source_count_stays_unknown_for_old_board_callers(monkeypatch):
    monkeypatch.setattr(service, "get_departures_with_disruptions", lambda *a, **k: DepartureBoard(stop_id=1162))
    result, _ = execute()
    assert result.status == "ok"
    assert result.diagnostics.departure_retrieval_succeeded
    assert result.diagnostics.departure_records_received is None
    assert result.diagnostics.records_after_client_window == result.diagnostics.eligible_candidates == 0
    assert result.diagnostics.candidate_window_excluded is None
    assert "source_departure_count" not in DepartureBoard(stop_id=1162, source_departure_count=0).model_dump()


def test_client_and_service_window_exclusions_are_separate(monkeypatch):
    source, _ = execute("all_candidates_verified")
    board = DepartureBoard(stop_id=1162, source_departure_count=7,
        departures=[DepartureWithDisruptions.model_validate(row.model_dump()) for row in source.candidates])
    monkeypatch.setattr(service, "get_departures_with_disruptions", lambda *a, **k: board)
    result, _ = execute("all_candidates_verified", candidate_limit=2)
    diagnostics = result.diagnostics
    assert diagnostics.departure_records_received == 7 and diagnostics.records_after_client_window == 4
    assert diagnostics.client_window_excluded == 3 and diagnostics.service_window_excluded == 2
    assert diagnostics.candidate_window_excluded == 5 and diagnostics.candidates_considered == 2


def test_zero_pattern_budget_is_skipping_not_a_failed_api_request():
    result, transport = execute("all_candidates_verified", max_pattern_requests=0)
    assert result.metadata.pattern_requests == result.metadata.patterns_fetched == 0
    assert result.diagnostics.unknown_by_reason == {"pattern_request_limit": 4}
    assert result.diagnostics.eligible_budget_skips == result.metadata.pattern_budget_skips == 4
    assert len(transport.paths) == 1 and result.diagnostics.timings.total_seconds == 1
    assert result.diagnostics.ordering.cutoff_utc is None


def test_new_unknown_reasons_are_bounded_without_losing_the_unknown_count():
    result, _ = execute("earlier_pattern_failure")
    result.candidates[0].verification.reason = "https://sensitive.invalid/?signature=secret"
    diagnostics = build_diagnostics(result, DepartureBoard(stop_id=1162))
    assert diagnostics.unknown_by_reason == {"other": 1, "prefix_not_checked": 18}


def search_entries():
    return [{"request": {"method": "GET", "path": f"/v3/search/{name}", "query": {
        "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
        "response": {"status_code": 200, "body": {"stops": [{
            "stop_name": name, "stop_suburb": name, "stop_id": stop_id, "route_type": 0}]}}}
        for name, stop_id in (("Richmond", 1162), ("Blackburn", 9002))]


class CapturingClient(ScriptedClient):
    def __init__(self):
        super().__init__([
            {"tool": "search_stations", "arguments": {"query": "Richmond"}},
            {"tool": "search_stations", "arguments": {"query": "Blackburn"}},
            {"tool": "get_departures_to_destination", "arguments": {
                "origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 1}},
            {"answer": "Synthetic answer."}])
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return super().create(**kwargs)


def test_agent_trace_gets_diagnostics_but_model_requests_and_answers_are_unchanged():
    clients = [CapturingClient(), CapturingClient()]
    trace = AgentTrace()
    for client, collector in zip(clients, (None, trace)):
        fixture = benchmark.fixture_for(CASES["first_candidate_match"], REFERENCE)
        fixture["responses"][:0] = search_entries()
        transport = FixtureTransport(fixture)
        with transport.reference_time():
            answer = agent.answer_question("Next train from Richmond to Blackburn?", client=client,
                model="scripted-offline", trace=collector, ptv_config=transport.config, ptv_transport=transport)
        assert answer == "Synthetic answer." and transport.miss_count == 0
    assert clients[0].requests == clients[1].requests
    entry = trace.tool_calls[-1]
    assert entry["diagnostics"]["unknown_by_reason"] == {"prefix_not_checked": 19}
    assert entry["result"]["search_metadata"]["pattern_requests"] == 1
    assert entry["diagnostics"]["ordering"]["relevant_unknowns"] == 0
    assert "diagnostics" not in entry["result"] and "candidates" not in entry["result"]
    sent_results = [json.loads(item["output"]) for item in clients[-1].requests[-1]["input"]
                    if isinstance(item, dict) and item.get("type") == "function_call_output"]
    assert all("diagnostics" not in item and "unknown_by_reason" not in item for item in sent_results)
    # The new fixed-size policy summary adds fields outside the LLM result.
    # Retain explicit bounds for both it and the complete diagnostic snapshot.
    assert len(json.dumps(entry["diagnostics"]["pattern_budget"])) < 1000
    assert len(json.dumps(entry["diagnostics"])) < 3500
    assert all("diagnostics" not in row for row in trace.tool_calls[:-1])


def test_diagnostics_do_not_leak_into_subsequent_rejected_calls():
    transport = FixtureTransport(benchmark.fixture_for(CASES["all_candidates_verified"], REFERENCE))
    context = ToolContext(config=transport.config, transport=transport)
    context.resolved_stations = {1162: {"stop_id": 1162}, 9002: {"stop_id": 9002}}
    with transport.reference_time():
        result = execute_tool("get_departures_to_destination",
            '{"origin_stop_id":1162,"destination_stop_id":9002,"limit":1}', context)
    assert result["ok"] and context.destination_search_diagnostics
    assert execute_tool("unknown", "{}", context)["ok"] is False
    assert context.destination_search_diagnostics is None


def test_trace_diagnostics_are_allowlisted_sanitized_and_independent():
    diagnostics = {"unknown_by_reason": {"pattern_unavailable": 1, "pattern_request_limit": 10,
        "signature=private": 99, "other": "https://sensitive.invalid", "api_unhealthy": -1},
        "api_key": "private", "url": "https://sensitive.invalid", "candidates": [{"run_ref": "raw"}],
        "timings": {"total_seconds": 1.25}, "ordering": {"later": 10}}
    trace = AgentTrace()
    trace.record_tool("get_departures_to_destination", "call", {"limit": 1}, {"ok": True}, diagnostics=diagnostics)
    saved = trace.as_dict()["tool_calls"][0]["diagnostics"]
    assert saved == {"unknown_by_reason": {"pattern_unavailable": 1, "pattern_request_limit": 10},
                     "timings": {"total_seconds": 1.25}, "ordering": {"later": 10}}
    diagnostics["ordering"]["later"] = 999
    saved["ordering"]["later"] = 888
    assert trace.tool_calls[0]["diagnostics"]["ordering"]["later"] == 10


def test_cli_is_offline_by_default_and_saves_new_runs(tmp_path, capsys):
    assert benchmark.main(["--results-dir", str(tmp_path)]) == 0
    original = next(tmp_path.glob("*/summary.json"))
    before = original.read_bytes()
    assert benchmark.main(["--case", "first_candidate_match", "--results-dir", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("*/summary.json"))) == 2 and original.read_bytes() == before
    summary = json.loads(before)
    assert summary["mode"] == "offline-synthetic-controlled-time"
    assert summary["cases_attempted"] == summary["cases_passed"] == 26
    assert len(summary["dataset_sha256"]) == 64 and summary["fixture_misses"] == 0
    assert summary["previous_selection_cases_passed"] == 26
    assert "Passed: 26/26" in capsys.readouterr().out


def test_fixture_misses_never_fall_back_to_live_network(tmp_path, monkeypatch):
    original = benchmark.fixture_for

    def mismatched(case, reference):
        fixture = original(case, reference)
        fixture["responses"][0]["request"]["query"]["max_results"] = "19"
        return fixture

    monkeypatch.setattr(benchmark, "fixture_for", mismatched)
    with pytest.raises(FixtureMiss, match="fixture_miss"):
        benchmark.run_suite(case_id="first_candidate_match", results_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []
