"""Independent safety controls for chronological-prefix stopping, all offline."""

from datetime import datetime, timedelta
import json
import socket

import httpx
import httpx2
import pytest

import agent
from benchmarks import destination as benchmark
import destination_service as service
from ptv import PTVConfig


REFERENCE = datetime.fromisoformat("2026-11-28T04:00:00Z")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Prefix tests must not load credentials or call live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def run(*, modify=None, budget=10, clock_advances=None, **case):
    case = {"case_id": "prefix-test", "source_count": 4, "requested": 1, **case}
    fixture = benchmark.fixture_for(case, REFERENCE)
    if modify:
        modify(fixture)
    timer = benchmark.ControlledTimer()
    transport = benchmark.TimedFixtureTransport(fixture, timer)
    calls = 0

    def clock():
        nonlocal calls
        calls += 1
        timer.elapsed += (clock_advances or {}).get(calls, 0)
        return REFERENCE + timedelta(seconds=timer.elapsed)

    result = service.get_departures_to_destination(1162, 9002, limit=case["requested"],
        config=transport.config, transport=transport, clock=clock, timer=timer, max_pattern_requests=budget)
    assert transport.miss_count == 0
    return result, transport


def runs(result):
    return [row.departure.run_ref for row in result.matches]


@pytest.mark.parametrize("count", [1, 2, 3])
def test_only_requested_prefix_is_fetched_and_all_later_records_are_accounted_for(count):
    result, transport = run(source_count=20, requested=count)
    assert runs(result) == [f"bench-{index}" for index in range(count)]
    assert result.metadata.pattern_requests == result.metadata.patterns_verified == count
    assert result.metadata.intentionally_unchecked == 20 - count
    assert result.metadata.pattern_budget_skips == 0
    assert result.metadata.ordering_confidence == "resolved_within_window"
    assert result.diagnostics.unknown_by_reason == {"prefix_not_checked": 20 - count}
    assert result.diagnostics.ordering.relevant_unknowns == 0
    assert len(transport.paths) == count + 1
    warning = benchmark.passenger_warning(result)
    assert "earlier" not in warning and "limited set" in warning


def test_late_conflicting_duplicate_invalidates_the_early_record_before_stopping():
    def conflict(fixture):
        later = fixture["responses"][0]["response"]["body"]["departures"][2]
        later["estimated_departure_utc"] = "2026-11-28T04:04:00Z"
    result, transport = run(source_count=3, record_ids=[0, 1, 0], conflict_index=2, modify=conflict)
    assert runs(result) == ["bench-1"] and result.matches[0].departure.platform_number == "9"
    assert result.metadata.pattern_requests == 1
    assert transport.paths[1:] == ["/v3/pattern/run/bench-1/route_type/0"]
    assert result.diagnostics.preselection.conflicting_records == 2
    assert result.diagnostics.outside_selection_unknown_by_reason == {"conflicting_duplicate_departures": 2}
    assert (result.diagnostics.ordering.earlier, result.diagnostics.ordering.later) == (1, 1)
    assert result.metadata.ordering_confidence == "unresolved_within_window"


def test_exact_duplicates_never_fill_the_requested_count():
    result, _ = run(source_count=5, record_ids=[0, 0, 1, 1, 2], requested=3)
    assert runs(result) == ["bench-0", "bench-1", "bench-2"]
    assert result.metadata.pattern_requests == 3 and result.diagnostics.preselection.duplicate_excluded == 2
    assert result.diagnostics.preselection.duplicate_records == 2
    assert result.metadata.intentionally_unchecked == 0


@pytest.mark.parametrize("outcome,reason", [("unavailable", "pattern_unavailable"), ("incomplete", "incomplete_pattern")])
def test_earlier_unknown_is_preserved_when_a_later_confirmed_match_fills_the_count(outcome, reason):
    result, _ = run(pattern_outcomes={"0": outcome})
    assert runs(result) == ["bench-1"] and result.metadata.pattern_requests == 2
    assert result.diagnostics.unknown_by_reason == {reason: 1, "prefix_not_checked": 2}
    assert result.diagnostics.ordering.earlier == result.diagnostics.ordering.relevant_unknowns == 1
    assert result.metadata.ordering_confidence == "unresolved_within_window"
    assert "An earlier train could not be verified." in benchmark.passenger_warning(result)


def test_tie_group_is_checked_and_failed_tie_is_not_disguised_as_a_later_skip():
    result, _ = run(time_overrides={"1": {"scheduled": 60}}, pattern_outcomes={"1": "unavailable"})
    assert runs(result) == ["bench-0"] and result.metadata.pattern_requests == 2
    assert result.diagnostics.ordering.tied == 1 and result.diagnostics.ordering.earlier == 0
    assert result.metadata.ordering_confidence == "unresolved_within_window"
    assert "same departure time could not be verified" in benchmark.passenger_warning(result)


def test_untimed_record_at_end_of_window_remains_potentially_earlier():
    result, _ = run(time_overrides={"3": {"scheduled": None, "estimated": None}})
    assert result.metadata.pattern_requests == 1
    assert result.diagnostics.unknown_by_reason == {"prefix_not_checked": 2}
    assert result.diagnostics.outside_selection_unknown_by_reason == {"missing_departure_time": 1}
    assert result.diagnostics.ordering.untimed == 1 and result.diagnostics.ordering.relevant_unknowns == 1
    assert "their order could not be established" in benchmark.passenger_warning(result)


def test_estimate_order_is_preserved_with_raw_timestamps():
    result, _ = run(time_overrides={"0": {"scheduled": 60, "estimated": 300},
                                   "1": {"scheduled": 120, "estimated": 90}})
    assert runs(result) == ["bench-1"] and result.metadata.pattern_requests == 1
    row = result.matches[0]
    assert row.time_source == "estimated" and row.delay_seconds == -30
    assert row.departure.scheduled_departure_utc == REFERENCE + timedelta(seconds=120)
    assert row.departure.estimated_departure_utc == REFERENCE + timedelta(seconds=90)


def test_shared_run_labels_do_not_merge_services_or_prove_destination_service():
    result, _ = run(requested=2, pattern_outcomes={"1": "not_served"},
        run_labels={str(index): "Blackburn" for index in range(4)}, platforms={"0": "9", "2": "7"})
    assert runs(result) == ["bench-0", "bench-2"]
    assert [row.departure.platform_number for row in result.matches] == ["9", "7"]
    assert [row.departure.destination_name for row in result.matches] == ["Blackburn", "Blackburn"]
    assert result.candidates[1].verification.status == "not_served"
    assert result.metadata.pattern_requests == 3


def test_final_freshness_check_resumes_to_replace_a_selected_service():
    result, _ = run(source_count=3, clock_advances={3: 60})
    assert runs(result) == ["bench-1"] and result.metadata.pattern_requests == 2
    assert result.metadata.matches_lost_to_freshness == result.metadata.freshness_restarts == 1
    assert result.candidates[0].exclusion_reason == "past_departure"
    assert result.diagnostics.timings.initial_departure_retrieval_seconds == 1
    assert result.diagnostics.timings.pattern_processing_seconds == 0.5
    assert result.diagnostics.timings.final_processing_seconds == 60
    assert result.diagnostics.timings.total_seconds == 61.5


def test_partial_loss_of_two_service_prefix_keeps_survivor_and_replenishes_in_order():
    result, _ = run(requested=2, clock_advances={4: 60})
    assert runs(result) == ["bench-1", "bench-2"] and result.metadata.pattern_requests == 3
    assert result.metadata.matches_lost_to_freshness == result.metadata.freshness_restarts == 1
    assert all(row.best_departure_utc >= result.checked_at_utc for row in result.matches)


def test_repeated_final_expiry_resumes_without_repeating_pattern_requests():
    result, transport = run(clock_advances={3: 60, 5: 60})
    assert runs(result) == ["bench-2"]
    assert result.metadata.matches_lost_to_freshness == result.metadata.freshness_restarts == 2
    assert result.metadata.pattern_requests == 3 and len(set(transport.paths)) == len(transport.paths)


def test_replenishment_cannot_exceed_the_remaining_request_budget():
    result, _ = run(budget=1, clock_advances={3: 60})
    assert result.matches == [] and result.metadata.pattern_requests == 1
    assert result.metadata.matches_lost_to_freshness == result.metadata.freshness_restarts == 1
    assert result.diagnostics.unknown_by_reason == {"pattern_request_limit": 3}
    assert result.metadata.intentionally_unchecked == 0 and result.metadata.pattern_budget_skips == 3
    assert result.metadata.ordering_confidence == "insufficient_matches"


def test_count_shortfall_searches_to_budget_and_does_not_imply_global_absence():
    result, _ = run(source_count=20, requested=3, nonmatching_first=10)
    assert result.matches == [] and result.metadata.pattern_requests == 10
    assert result.metadata.confirmed_non_matches == 10 and result.metadata.pattern_budget_skips == 10
    assert result.diagnostics.ordering.cutoff_utc is None
    warning = benchmark.passenger_warning(result)
    assert "No confirmed matching services were found among the services checked." in warning
    assert "further matching trains may be available" in warning


def test_pattern_budget_exactly_reached_does_not_mean_requests_were_skipped():
    result, _ = run(source_count=10, nonmatching_first=9)
    assert runs(result) == ["bench-9"] and result.metadata.pattern_requests == 10
    assert result.metadata.pattern_request_limit_reached and not result.metadata.search_limit_reached
    assert result.metadata.pattern_budget_skips == result.metadata.intentionally_unchecked == 0
    assert result.diagnostics.unknown_by_reason == {} and result.status == "ok"


def test_zero_budget_does_not_use_terminus_labels_as_evidence():
    result, transport = run(budget=0, run_labels={str(i): "Blackburn" for i in range(4)})
    assert result.matches == [] and result.metadata.pattern_requests == 0
    assert result.diagnostics.unknown_by_reason == {"pattern_request_limit": 4}
    assert len(transport.paths) == 1


def test_source_slice_caveat_survives_a_fully_resolved_returned_prefix():
    result, _ = run(source_count=25)
    assert result.diagnostics.ordering.prefix_resolved_within_window
    assert result.diagnostics.candidate_window_excluded == 5
    assert result.metadata.source_coverage == "limited" and result.status == "partial"
    assert result.diagnostics.ordering.global_ordering_established is False
    assert "limited set" in benchmark.passenger_warning(result)
    assert "earlier" not in benchmark.passenger_warning(result)


def test_wider_source_coverage_remains_unknown_even_below_candidate_limit():
    result, _ = run(source_count=1)
    assert result.status == "ok" and result.metadata.ordering_confidence == "resolved_within_window"
    assert result.metadata.source_coverage == "unknown"
    assert "Wider timetable coverage is not established." in benchmark.passenger_warning(result)


def test_count_shortfall_keeps_later_unknowns_relevant():
    result, _ = run(source_count=12, requested=3, nonmatching_first=8)
    assert runs(result) == ["bench-8", "bench-9"]
    assert result.metadata.pattern_requests == 10 and result.metadata.intentionally_unchecked == 0
    assert result.diagnostics.ordering.later == result.diagnostics.ordering.relevant_unknowns == 2
    assert "Only 2 matching services could be confirmed" in benchmark.passenger_warning(result)
    assert "Some later services could not be verified." in benchmark.passenger_warning(result)


def test_baseline_labels_are_retained_and_comparison_is_independent(tmp_path):
    baseline = json.loads(benchmark.BASELINE_PATH.read_text())
    assert baseline["dataset_version"] == "0.1.0" and len(baseline["cases"]) == 14
    summary, _ = benchmark.run_suite(case_id="first_candidate_match", results_dir=tmp_path)
    row = summary["results"][0]
    assert row["baseline"]["pattern_requests"] == 10 and row["pattern_requests"] == 1
    assert row["comparison"] == {"pattern_requests_saved": 9, "virtual_seconds_saved": 2.25,
                                 "same_selected_identities": True}
