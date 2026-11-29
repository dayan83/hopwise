from copy import deepcopy
from datetime import datetime, timedelta
import json
import socket
import traceback
from unittest.mock import Mock

import httpx
import httpx2
import pytest

import agent
import agent_tools
from agent_trace import AgentTrace
from benchmarks import pattern_budgets as benchmark
from benchmarks.destination import ControlledTimer, TimedFixtureTransport, passenger_warning
import destination_service as service
from destination_policy import DestinationRequestPolicy
from models import DepartureBoard, DestinationSearchMetadata
from ptv import PTVConfig, PTVRequestError, PTVTimeoutError, get_route_types, get_stopping_pattern
from streamlit_diagnostics import capture_snapshot, snapshot_json


DATA = json.loads(benchmark.CASES_PATH.read_text(encoding="utf-8"))
REFERENCE = datetime.fromisoformat(DATA["reference_time_utc"])
CASES = {case["case_id"]: case for case in DATA["cases"]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Conditional policy tests must never load credentials or call live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.delenv("HOPWISE_DESTINATION_PATTERN_POLICY", raising=False)
    monkeypatch.delenv("HOPWISE_DESTINATION_EXTENSION_SECONDS", raising=False)


class ProbeTransport(TimedFixtureTransport):
    def __init__(self, fixture, timer, cost=0.25, *, timeout_at=None, overrun_at=None):
        super().__init__(fixture, timer, cost)
        self.pattern_calls = []
        self.timeouts = []
        self.timeout_at = timeout_at
        self.overrun_at = overrun_at

    def _respond(self, request):
        if "/pattern/" in request.url.path:
            self.pattern_calls.append(request.url.path)
            self.timeouts.append(deepcopy(request.extensions["timeout"]))
            if len(self.pattern_calls) == self.timeout_at:
                self.timer.elapsed += request.extensions["timeout"]["read"]
                raise httpx.ReadTimeout("private signed URL https://private.invalid/?signature=do-not-log", request=request)
            if len(self.pattern_calls) == self.overrun_at:
                # MockTransport cannot enforce a real network timeout. Model an
                # overlong response to verify that no subsequent HTTP call starts.
                self.timer.elapsed += 5
        return super()._respond(request)


def execute(case_id="third_match_at_15", *, case=None, mode="conditional15", allowance=5,
            modify=None, clock_hook=None, timeout_at=None, overrun_at=None, **options):
    case = deepcopy(case or CASES[case_id])
    fixture = benchmark.synthetic_fixture(case, REFERENCE)
    if modify:
        modify(fixture)
    timer = ControlledTimer()
    transport = ProbeTransport(fixture, timer, case.get("seconds_per_pattern", 0.25),
                               timeout_at=timeout_at, overrun_at=overrun_at)
    def clock():
        if clock_hook:
            clock_hook(timer, transport)
        return REFERENCE + timedelta(seconds=timer.elapsed)
    result = service.get_departures_to_destination(1162, 9002, limit=case["requested"],
        config=transport.config, transport=transport, clock=clock, timer=timer,
        request_policy=DestinationRequestPolicy(mode, allowance) if mode else None, **options)
    assert transport.miss_count == 0
    assert len(transport.pattern_calls) <= 15
    assert len(transport.pattern_calls) == len(set(transport.pattern_calls))
    assert transport.paths.count("/v3/departures/route_type/0/stop/1162") == 1
    assert all(row.best_departure_utc >= result.checked_at_utc for row in result.matches)
    return result, transport


def runs(board):
    return [row.departure.run_ref for row in board.matches]


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda case: case["case_id"])
def test_fixed10_default_and_explicit_policy_are_identical_to_frozen_goldens(case):
    default, _ = execute(case=case, mode=None)
    explicit, _ = execute(case=case, mode="fixed10")
    assert default.model_dump() == explicit.model_dump()
    actual = benchmark.summarize(case, default)
    for key, value in case["expected"]["fixed_10"].items():
        # Extra diagnostic metrics are checked in the benchmark runner.
        if key in actual:
            assert actual[key] == value, key
    diag = default.diagnostics.pattern_budget
    assert diag.configured_policy == "fixed10" and diag.additional_requests_attempted == 0
    assert not diag.extension_triggered and diag.extension_decision_reason == "fixed_policy"
    assert diag.total_pattern_requests == default.metadata.pattern_requests <= 10


@pytest.mark.parametrize("position", [11, 12, 15])
def test_continue_to_third_match_with_same_cursor_and_one_board(position):
    board, transport = execute(f"third_match_at_{position}")
    assert runs(board) == ["bench-1", "bench-5", f"bench-{position-1}"]
    assert board.metadata.pattern_requests == position
    assert board.metadata.ordering_confidence == "resolved_within_window"
    diag = board.diagnostics.pattern_budget
    assert diag.initial_requests_attempted == 10 and diag.additional_requests_attempted == position - 10
    assert diag.extension_triggered and diag.extension_decision_reason == "count_shortfall"
    assert diag.extension_end_reason == "requested_count_fulfilled"
    assert (diag.confirmed_matches_before_extension, diag.confirmed_matches_after_extension) == (2, 3)
    assert transport.pattern_calls == [f"/v3/pattern/run/bench-{i}/route_type/0" for i in range(position)]
    assert "earlier" not in passenger_warning(board)


@pytest.mark.parametrize("case_id", ["first_matching_candidate", "early_count_fulfilment",
    "incomplete_earlier_count_fulfilled", "equal_time_twelve_candidates", "small_buffer_exhausted"])
def test_extension_is_not_opened_for_satisfied_count_or_exhausted_candidates(case_id):
    board, _ = execute(case_id)
    diag = board.diagnostics.pattern_budget
    assert not diag.extension_triggered and diag.additional_requests_attempted == 0
    assert diag.extension_decision_reason == ("no_eligible_candidates" if case_id == "small_buffer_exhausted"
                                              else "requested_count_fulfilled")


def test_count_fulfilled_at_exactly_ten_does_not_extend():
    case = dict(case_id="tenth-match", source_count=20, requested=3, nonmatching_first=20,
                pattern_outcomes={"1": "served", "5": "served", "9": "served"})
    board, _ = execute(case=case)
    assert runs(board) == ["bench-1", "bench-5", "bench-9"]
    assert board.metadata.pattern_requests == 10 and not board.diagnostics.pattern_budget.extension_triggered
    assert not board.metadata.pattern_request_limit_reached  # Initial ten met, maximum fifteen not exhausted.


@pytest.mark.parametrize("case_id", ["no_confirmed_matches", "no_additional_match_through_15", "matches_outside_candidate_window"])
def test_five_extra_attempts_do_not_imply_no_more_matching_trains(case_id):
    board, _ = execute(case_id)
    assert board.metadata.pattern_requests == 15
    assert board.diagnostics.pattern_budget.extension_end_reason == "request_cap_reached"
    assert board.diagnostics.unknown_by_reason.get("pattern_request_limit") == 5
    if board.matches:
        assert "Some later services could not be verified." in passenger_warning(board)
    else:
        assert "further matching trains may be available" in passenger_warning(board)
    if case_id == "matches_outside_candidate_window":
        assert board.diagnostics.preselection.selected_candidates == 20
        assert board.diagnostics.candidate_window_excluded == 220 and not board.matches


def test_earlier_incomplete_evidence_remains_unknown_after_count_improves():
    board, _ = execute("incomplete_earlier_late_third")
    assert len(board.matches) == 3 and board.diagnostics.ordering.earlier == 1
    assert board.candidates[0].verification.reason == "incomplete_pattern"
    assert board.metadata.ordering_confidence == "unresolved_within_window"
    assert "An earlier train could not be verified." in passenger_warning(board)
    assert board.diagnostics.incomplete_pattern_evidence.subreason_counts == {"missing_departure_sequence": 1}


def test_api_failures_consume_attempts_and_preserve_earlier_uncertainty():
    board, _ = execute("ptv_pattern_failures")
    assert board.metadata.pattern_requests == 12 and board.metadata.patterns_fetched == 10
    assert board.diagnostics.unknown_by_reason["pattern_unavailable"] == 2
    assert board.diagnostics.ordering.earlier == 2 and len(board.matches) == 3
    assert not board.diagnostics.pattern_budget.extension_time_limit_reached


def test_failure_in_additional_lookup_is_not_retried():
    def failure(fixture):
        fixture["responses"][11]["response"] = {"status_code": 503, "body": {"message": "Synthetic unavailable"}}
    board, transport = execute(modify=failure)
    assert len(board.matches) == 3 and board.metadata.pattern_requests == 15 and board.metadata.patterns_fetched == 14
    assert board.diagnostics.unknown_by_reason["pattern_unavailable"] == 1
    assert transport.pattern_calls.count("/v3/pattern/run/bench-10/route_type/0") == 1


def test_failed_departure_fetch_terminates_before_any_pattern_request():
    def unavailable(fixture):
        fixture["responses"][0]["response"] = {"status_code": 503, "body": {"message": "Synthetic unavailable"}}
    board, transport = execute(modify=unavailable)
    assert board.status == "unavailable" and not board.matches and not transport.pattern_calls
    assert board.diagnostics.pattern_budget.extension_decision_reason == "departure_unavailable"
    assert not board.diagnostics.pattern_budget.extension_triggered


def test_cancellation_propagates_without_starting_another_lookup(monkeypatch):
    original = service.get_stopping_pattern
    attempted = []
    def lookup(run_ref, **kwargs):
        attempted.append(run_ref)
        if len(attempted) == 11:
            raise KeyboardInterrupt()
        return original(run_ref, **kwargs)
    monkeypatch.setattr(service, "get_stopping_pattern", lookup)
    with pytest.raises(KeyboardInterrupt):
        execute()
    assert len(attempted) == len(set(attempted)) == 11


def test_exact_duplicates_preserve_cache_and_do_not_consume_extra_http_attempts():
    case = dict(case_id="duplicates", source_count=22, requested=3, nonmatching_first=20,
                record_ids=[0, 0, *range(1, 20), 10], pattern_outcomes={"1": "served", "5": "served", "10": "served"})
    board, transport = execute(case=case)
    assert runs(board) == ["bench-1", "bench-5", "bench-10"]
    assert board.metadata.pattern_requests == 11 and board.diagnostics.preselection.duplicate_excluded == 2
    assert len(transport.pattern_calls) == 11


@pytest.mark.parametrize("cached_value", [None, "parsed-pattern-placeholder"])
def test_cache_hit_does_not_consume_an_attempt_even_at_the_fifteen_request_cap(cached_value):
    metadata = DestinationSearchMetadata(candidate_limit=20, max_pattern_requests=15, pattern_requests=15)
    key = ("synthetic-run", 0, REFERENCE)
    load = Mock(side_effect=AssertionError("A cached lookup must not start HTTP"))
    assert service._load_cached_pattern({key: cached_value}, key, metadata, load) == cached_value
    assert metadata.pattern_requests == 15 and metadata.pattern_cache_hits == 1
    load.assert_not_called()


def test_failed_lookup_is_charged_once_and_cached_for_the_search():
    metadata = DestinationSearchMetadata(candidate_limit=20, max_pattern_requests=15)
    cache = {}
    load = Mock(return_value=None)
    key = ("synthetic-run", 0, REFERENCE)
    assert service._load_cached_pattern(cache, key, metadata, load) is None
    assert service._load_cached_pattern(cache, key, metadata, load) is None
    assert metadata.pattern_requests == metadata.pattern_cache_hits == 1 and load.call_count == 1


def test_conflicts_remain_unverifiable_not_extra_matches():
    case = dict(case_id="conflicts", source_count=21, record_ids=[*range(20), 1], conflict_index=20,
                requested=3, nonmatching_first=20, pattern_outcomes={"1": "served", "5": "served", "10": "served"})
    board, transport = execute(case=case)
    assert runs(board) == ["bench-5", "bench-10"]
    assert board.metadata.pattern_requests == 15
    assert board.diagnostics.outside_selection_unknown_by_reason == {"conflicting_duplicate_departures": 2}
    assert "/v3/pattern/run/bench-1/route_type/0" not in transport.pattern_calls


def test_final_freshness_filter_replenishes_using_remaining_extension_budget():
    calls_at_ten = 0
    def expire_first(timer, transport):
        nonlocal calls_at_ten
        if len(transport.pattern_calls) == 10:
            calls_at_ten += 1
            if calls_at_ten == 2:
                timer.elapsed += 0.2
    case = dict(case_id="final-expiry", source_count=20, requested=2, nonmatching_first=20,
        pattern_outcomes={"0": "served", "9": "served", "10": "served"},
        time_overrides={str(i): {"scheduled": 3.6 + i * 0.1} for i in range(20)})
    board, _ = execute(case=case, clock_hook=expire_first)
    assert runs(board) == ["bench-9", "bench-10"] and board.metadata.pattern_requests == 11
    assert board.metadata.freshness_restarts == board.metadata.matches_lost_to_freshness == 1
    assert board.diagnostics.pattern_budget.confirmed_matches_before_extension == 1


def test_freshness_can_reopen_unattempted_ties_without_retrying_checked_patterns():
    calls_at_ten = 0
    def expire_first_at_final_check(timer, transport):
        nonlocal calls_at_ten
        if len(transport.pattern_calls) == 10:
            calls_at_ten += 1
            if calls_at_ten == 12:  # after post-lookup refresh + ten deferred ties
                timer.elapsed += 0.2
    case = dict(case_id="deferred-tie-expiry", source_count=20, requested=2, nonmatching_first=20,
        pattern_outcomes={"0": "served", "9": "served", "10": "served"},
        time_overrides={str(i): {"scheduled": 3.6 if i == 0 else 6} for i in range(20)})
    board, _ = execute(case=case, clock_hook=expire_first_at_final_check)
    assert runs(board) == ["bench-9", "bench-10"]
    assert board.metadata.pattern_requests == 15 and board.metadata.matches_lost_to_freshness == 1
    assert board.metadata.pattern_budget_skips == 5 and board.diagnostics.ordering.tied == 5
    assert board.metadata.ordering_confidence == "unresolved_within_window"


def test_fulfilled_tie_group_does_not_extend_just_to_remove_unknowns():
    board, _ = execute("equal_time_twenty_candidates")
    assert board.metadata.pattern_requests == 10 and len(board.matches) == 1
    assert not board.diagnostics.pattern_budget.extension_triggered and board.diagnostics.ordering.tied == 10


def test_inflight_extension_preserves_tie_processing_up_to_fifteen():
    case = deepcopy(CASES["third_match_at_11"])
    case["time_overrides"] = {str(i): {"scheduled": 660} for i in range(10, 20)}
    board, _ = execute(case=case)
    assert len(board.matches) == 3 and board.metadata.pattern_requests == 15
    assert board.diagnostics.ordering.tied == 5 and board.metadata.ordering_confidence == "unresolved_within_window"


@pytest.mark.parametrize("allowance", [0.1, 3.5])
def test_no_request_begins_after_allowance_expires_before_extension(allowance):
    board, _ = execute(allowance=allowance)
    diag = board.diagnostics.pattern_budget
    assert board.metadata.pattern_requests == 10 and not diag.extension_triggered
    assert diag.extension_time_limit_reached and diag.extension_decision_reason == "time_allowance_exhausted"
    assert board.diagnostics.unknown_by_reason == {"pattern_time_limit": 10}
    assert "pattern_unavailable" not in diag.remaining_unknown_by_reason
    assert not board.metadata.pattern_request_limit_reached  # Stopped for time, not the fifteen-request cap.


def test_allowance_expires_during_extension_and_keeps_confirmed_services():
    board, _ = execute(allowance=4.1)
    assert board.metadata.pattern_requests == 13 and runs(board) == ["bench-1", "bench-5"]
    assert board.diagnostics.pattern_budget.additional_requests_attempted == 3
    assert board.diagnostics.pattern_budget.extension_time_limit_reached
    assert board.diagnostics.unknown_by_reason == {"pattern_time_limit": 7}
    assert board.status == "partial" and "Only 2 matching services" in passenger_warning(board)


def test_each_additional_http_timeout_is_capped_by_remaining_allowance():
    board, transport = execute()
    assert board.metadata.pattern_requests == 15
    assert transport.timeouts[:10] == [{name: 10.0 for name in ("connect", "read", "write", "pool")}] * 10
    for timeout, seconds in zip(transport.timeouts[10:], (1.5, 1.25, 1.0, 0.75, 0.5), strict=True):
        assert timeout == {name: seconds for name in ("connect", "read", "write", "pool")}


def test_timeout_in_extra_request_ends_extension_without_claiming_ptv_outage(caplog):
    board, transport = execute(timeout_at=11)
    assert board.metadata.pattern_requests == 11 and board.metadata.patterns_fetched == 10
    assert runs(board) == ["bench-1", "bench-5"]
    assert board.diagnostics.pattern_budget.extension_end_reason == "request_timeout"
    assert board.diagnostics.pattern_budget.extension_time_limit_reached
    assert board.diagnostics.unknown_by_reason == {"pattern_time_limit": 10}
    assert board.status == "partial" and len(transport.pattern_calls) == 11
    assert "private" not in caplog.text and "signature" not in caplog.text


def test_timeout_in_initial_ten_keeps_existing_unavailable_classification():
    board, _ = execute(timeout_at=1)
    assert board.candidates[0].verification.reason == "pattern_unavailable"
    assert board.metadata.pattern_requests == 10 and not board.diagnostics.pattern_budget.extension_triggered
    assert board.diagnostics.pattern_budget.extension_time_limit_reached


def test_http_phase_timeout_is_not_misrepresented_as_a_strict_search_deadline():
    board, transport = execute(overrun_at=11)
    assert board.metadata.pattern_requests == 11 and board.diagnostics.timings.total_seconds > 5
    assert board.diagnostics.pattern_budget.extension_time_limit_reached
    assert len(transport.pattern_calls) == 11 and board.status == "partial"


def test_slow_initial_requests_do_not_get_five_more_slow_attempts():
    board, _ = execute("freshness_during_slow_patterns")
    assert runs(board) == ["bench-1"] and board.metadata.pattern_requests == 10
    assert board.metadata.matches_lost_to_freshness == 1 and board.diagnostics.timings.total_seconds == 101
    assert board.diagnostics.pattern_budget.extension_time_limit_reached


@pytest.mark.parametrize("mode", ["", "fixed15", "CONDITIONAL15", "secret-invalid-policy"])
def test_invalid_policy_fails_without_echoing_input(mode, monkeypatch):
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", mode)
    with pytest.raises(ValueError) as error:
        DestinationRequestPolicy.from_env()
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("seconds", [0, -1, 10.1, True, "5", float("nan"), float("inf")])
def test_python_allowance_is_finite_bounded_and_strict(seconds):
    with pytest.raises(ValueError):
        DestinationRequestPolicy("conditional15", seconds)


@pytest.mark.parametrize("value", ["secret", "nan", "inf", "0", "11"])
def test_invalid_environment_allowance_fails_safely(value, monkeypatch):
    monkeypatch.setenv("HOPWISE_DESTINATION_EXTENSION_SECONDS", value)
    with pytest.raises(ValueError) as error:
        DestinationRequestPolicy.from_env()
    assert "secret" not in str(error.value)


def test_environment_defaults_and_opt_in(monkeypatch):
    assert DestinationRequestPolicy.from_env() == DestinationRequestPolicy("fixed10", 5)
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "conditional15")
    monkeypatch.setenv("HOPWISE_DESTINATION_EXTENSION_SECONDS", "7.5")
    policy = DestinationRequestPolicy.from_env()
    assert policy.maximum_requests == 15 and policy.time_allowance_seconds == 7.5
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "fixed10")
    assert DestinationRequestPolicy.from_env().maximum_requests == 10


@pytest.mark.parametrize("options", [{"max_pattern_requests": 11}, {"candidate_limit": 21}, {"request_policy": "conditional15"}])
def test_configured_policies_cannot_override_production_caps(options):
    args = {"request_policy": DestinationRequestPolicy("conditional15"), **options}
    with pytest.raises(ValueError):
        service.get_departures_to_destination(1162, 9002, **args)


def context_for(transport):
    context = agent_tools.ToolContext(config=transport.config, transport=transport)
    context.resolved_stations = {1162: {"stop_id": 1162, "stop_name": "Richmond"},
                                 9002: {"stop_id": 9002, "stop_name": "Blackburn"}}
    context.known_stop_ids = set(context.resolved_stations)
    return context


def test_agent_uses_server_policy_and_exports_sanitized_diagnostics_only(monkeypatch):
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "conditional15")
    timer = ControlledTimer()
    transport = ProbeTransport(benchmark.synthetic_fixture(CASES["third_match_at_11"], REFERENCE), timer)
    monkeypatch.setattr(service, "perf_counter", timer)
    context = context_for(transport)
    trace = AgentTrace()
    args = {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 3}
    def observe(arguments, result):
        diagnostics = deepcopy(context.destination_search_diagnostics)
        diagnostics["pattern_budget"]["remaining_unknown_by_reason"].update({"signature=secret": 99,
            "pattern_time_limit": "secret", "other": -1, "pattern_unavailable": True})
        diagnostics["pattern_budget"]["raw_payload"] = {"api_key": "secret"}
        trace.record_tool("get_departures_to_destination", "safe-call", arguments, result,
                          diagnostics=diagnostics)
    with transport.reference_time():
        result = agent_tools.execute_tool("get_departures_to_destination", json.dumps(args), context, on_result=observe)
    assert result["ok"] and len(result["board"]["departures"]) == 3
    assert "conditional15" not in json.dumps(result) and '"pattern_budget":' not in json.dumps(result)
    diag = context.destination_search_diagnostics["pattern_budget"]
    assert diag["configured_policy"] == "conditional15" and diag["additional_requests_attempted"] == 1
    assert diag["total_pattern_requests"] == 11 and diag["total_service_seconds"] == 3.75
    saved = capture_snapshot(trace, chat_turn=1)
    exported = saved["trace"]["tool_calls"][0]
    assert exported["diagnostics"]["pattern_budget"] == diag
    assert exported["diagnostics"]["pattern_budget"]["configured_policy"] == "conditional15"
    assert "pattern_budget" not in exported["result"]
    assert "secret" not in snapshot_json(saved) and "signature" not in snapshot_json(saved)


@pytest.mark.parametrize("field", ["request_policy", "policy", "time_allowance_seconds", "max_pattern_requests"])
def test_llm_cannot_choose_policy_or_request_budget(field):
    timer = ControlledTimer()
    transport = ProbeTransport(benchmark.synthetic_fixture(CASES["third_match_at_11"], REFERENCE), timer)
    context = context_for(transport)
    result = agent_tools.execute_tool("get_departures_to_destination", json.dumps({
        "origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 3, field: "conditional15"}), context)
    assert not result["ok"] and result["error"]["code"] == "invalid_arguments" and transport.paths == []
    schema = next(tool for tool in agent_tools.TOOL_DEFINITIONS if tool["name"] == "get_departures_to_destination")
    assert set(schema["parameters"]["properties"]) == {"origin_stop_id", "destination_stop_id", "limit"}


def test_invalid_policy_is_a_controlled_tool_error_without_any_departure_request(monkeypatch):
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "private-invalid")
    timer = ControlledTimer()
    transport = ProbeTransport(benchmark.synthetic_fixture(CASES["third_match_at_11"], REFERENCE), timer)
    result = agent_tools.execute_tool("get_departures_to_destination", json.dumps({
        "origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 3}), context_for(transport))
    assert not result["ok"] and result["error"]["code"] == "data_unavailable" and transport.paths == []
    assert "private" not in json.dumps(result)


def test_non_destination_tool_does_not_load_or_apply_destination_policy(monkeypatch):
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "invalid")
    fetch = Mock(return_value=DepartureBoard(stop_id=1162))
    monkeypatch.setattr(agent_tools.departure_service, "get_departures_with_disruptions", fetch)
    context = agent_tools.ToolContext(known_stop_ids={1162}, resolved_stations={1162: {"stop_id": 1162}})
    result = agent_tools.execute_tool("get_departures_with_disruptions", '{"stop_id":1162,"limit":5}', context)
    assert result["ok"] and fetch.call_count == 1 and context.destination_search_diagnostics is None


def test_unrelated_http_requests_retain_ten_second_timeouts():
    seen = []
    def respond(request):
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json={"route_types": []})
    for _ in range(2):
        assert get_route_types(PTVConfig("fake-dev", "fake-key", "https://ptv-fixture.invalid"),
                               transport=httpx.MockTransport(respond)) == {"route_types": []}
    assert seen == [{name: 10.0 for name in ("connect", "read", "write", "pool")}] * 2


def test_timeout_error_is_sanitized_and_backwards_compatible():
    def respond(request):
        raise httpx.ReadTimeout("https://private.invalid/?signature=private secret-key", request=request)
    with pytest.raises(PTVTimeoutError) as error:
        get_stopping_pattern("synthetic", config=PTVConfig("fake-dev", "fake-key", "https://ptv-fixture.invalid"),
                             transport=httpx.MockTransport(respond), timeout_seconds=0.5)
    assert isinstance(error.value, PTVRequestError) and error.value.__context__ is None
    assert "signature" not in "".join(traceback.format_exception(error.value))


def test_pattern_cache_is_request_scoped_across_opted_in_searches():
    first, one = execute("third_match_at_11")
    second, two = execute("third_match_at_11")
    assert first.metadata.pattern_requests == second.metadata.pattern_requests == 11
    assert one.pattern_calls == two.pattern_calls and one is not two


def test_runtime_benchmark_comparison_keeps_old_labels_and_reports_slow_safeguard(tmp_path):
    summary, _ = benchmark.run_suite(results_dir=tmp_path)
    assert summary["cases_passed"] == 17 and summary["comparison"]["conditional_10_to_15"]["pattern_attempts"] == 179
    rows = summary["runtime_comparison"]
    assert rows["fixed10"]["checks_passed"] == rows["conditional15"]["checks_passed"] == 17
    assert rows["fixed10"]["pattern_attempts"] == 141 and rows["conditional15"]["pattern_attempts"] == 174
    assert rows["conditional15"]["count_fulfilled"] == 12 and rows["conditional15"]["time_budget_terminations"] == 1
    assert rows["conditional15"]["controlled_seconds"] == 158
