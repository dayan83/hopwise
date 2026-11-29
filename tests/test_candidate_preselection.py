"""Full-buffer chronological expectations, independent of production selection."""

from copy import deepcopy
from datetime import datetime, timedelta
import json
import socket

import httpx
import httpx2
import pytest

import agent
from agent_trace import AgentTrace
from benchmarks.destination import ControlledTimer, TimedFixtureTransport, fixture_for
from destination_service import get_departures_to_destination
from ptv import PTVConfig, PTVRequestError, get_departures_response


REF = datetime.fromisoformat("2026-11-28T04:00:00Z")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Candidate tests must not load credentials or contact real APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def data(**kwargs):
    return fixture_for({"case_id": "preselection", "source_count": 40, "requested": 1, **kwargs}, REF)


def rows(fixture):
    return fixture["responses"][0]["response"]["body"]["departures"]


def execute(fixture, *, limit=1):
    timer = ControlledTimer()
    transport = TimedFixtureTransport(fixture, timer)
    board = get_departures_to_destination(1162, 9002, limit=limit, config=transport.config,
        transport=transport, clock=lambda: REF + timedelta(seconds=timer.elapsed), timer=timer)
    assert transport.miss_count == 0 and board.metadata.pattern_requests <= 10
    assert transport.paths.count("/v3/departures/route_type/0/stop/1162") == 1
    stats = board.diagnostics.preselection
    assert stats.raw_records == stats.parsed_records + stats.malformed_records
    assert stats.raw_records == stats.timed_records + stats.unorderable_records
    assert stats.raw_records == sum(getattr(stats, field) for field in (
        "past_excluded", "duplicate_excluded", "malformed_excluded", "unverifiable_excluded",
        "unorderable_excluded", "selected_candidates", "timed_window_excluded"))
    assert stats.selected_candidates <= 20 and stats.upstream_complete is False
    assert board.diagnostics.ordering.global_ordering_established is False
    assert all(row.best_departure_utc >= board.checked_at_utc for row in board.matches)
    return board, transport


@pytest.mark.parametrize("count", [25, 240, 321])
def test_reverse_provider_order_returns_full_buffer_earliest_services(count):
    board, transport = execute(data(source_count=count, record_ids=list(reversed(range(count)))), limit=3)
    assert [row.departure.run_ref for row in board.matches] == ["bench-0", "bench-1", "bench-2"]
    assert board.metadata.pattern_requests == 3
    assert board.diagnostics.preselection.selected_candidates == 20
    assert board.diagnostics.preselection.timed_window_excluded == count - 20
    assert board.diagnostics.ordering.later == count - 3
    assert board.metadata.ordering_confidence == "resolved_within_window"
    assert board.metadata.source_coverage == "limited"
    assert transport.paths[1:] == [f"/v3/pattern/run/bench-{i}/route_type/0" for i in range(3)]


def test_provider_grouping_and_earlier_matches_beyond_original_prefix():
    fixture = data(source_count=240,
        record_ids=list(range(40, 60)) + list(range(40)) + list(range(60, 240)))
    board, _ = execute(fixture, limit=3)
    assert [row.departure.run_ref for row in board.matches] == ["bench-0", "bench-1", "bench-2"]
    assert board.matches[0].departure.scheduled_departure_utc == REF + timedelta(minutes=1)


def test_twenty_past_records_do_not_consume_suitable_candidate_slots():
    fixture = data(time_overrides={str(i): {"scheduled": -60 * (20 - i)} for i in range(20)})
    board, _ = execute(fixture, limit=3)
    assert [row.departure.run_ref for row in board.matches] == ["bench-20", "bench-21", "bench-22"]
    assert board.diagnostics.preselection.past_excluded == 20
    assert board.metadata.past_excluded == 0  # A different, final selected-record stage.
    assert board.diagnostics.preselection.selected_candidates == 20


def test_twenty_missing_run_ids_do_not_hide_later_services_or_earlier_uncertainty():
    fixture = data()
    for row in rows(fixture)[:20]:
        row["run_ref"] = None
    board, _ = execute(fixture, limit=3)
    assert [row.departure.run_ref for row in board.matches] == ["bench-20", "bench-21", "bench-22"]
    assert board.diagnostics.preselection.unverifiable_excluded == 20
    assert board.diagnostics.outside_selection_unknown_by_reason == {"missing_boarding_details": 20}
    assert board.diagnostics.ordering.earlier == 20
    assert board.metadata.ordering_confidence == "unresolved_within_window"
    assert board.metadata.pattern_requests == 3


def test_untimed_outside_records_remain_unknown_without_consuming_verification_slots():
    fixture = data(time_overrides={"39": {"scheduled": None, "estimated": None}})
    board, _ = execute(fixture)
    stats = board.diagnostics.preselection
    assert stats.unorderable_records == stats.unorderable_outside_selection == 1
    assert board.diagnostics.outside_selection_unknown_by_reason == {
        "candidate_window_limit": 19, "missing_departure_time": 1}
    assert board.diagnostics.ordering.untimed == board.diagnostics.ordering.relevant_unknowns == 1
    assert board.metadata.ordering_confidence == "unresolved_within_window"


@pytest.mark.parametrize("bad", [None, "bad record", [], {"stop_id": True},
                                  {"run_ref": "bad", "estimated_departure_utc": "bad time"}])
def test_malformed_prefix_is_inspected_without_hiding_good_records_or_inventing_times(bad):
    fixture = data()
    rows(fixture)[:20] = [deepcopy(bad) for _ in range(20)]
    board, _ = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-20"
    assert board.diagnostics.preselection.malformed_records == 20
    assert board.diagnostics.outside_selection_unknown_by_reason == {"malformed_departure_record": 20}
    assert board.diagnostics.ordering.untimed == 20 and board.status == "partial"


def test_malformed_estimate_never_falls_back_to_a_known_schedule():
    fixture = data(source_count=2)
    rows(fixture)[0]["estimated_departure_utc"] = "not a timestamp"
    board, _ = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-1"
    assert board.diagnostics.ordering.untimed == 1
    assert board.diagnostics.preselection.malformed_records == 1


def test_missing_estimate_and_earlier_estimate_keep_existing_timing_semantics():
    fixture = data(source_count=3, time_overrides={"2": {"estimated": 30}})
    board, _ = execute(fixture, limit=2)
    assert [row.departure.run_ref for row in board.matches] == ["bench-2", "bench-0"]
    assert board.matches[0].time_source == "estimated" and board.matches[0].delay_seconds == -150
    assert board.matches[1].time_source == "scheduled" and board.matches[1].departure.estimated_departure_utc is None


def test_identical_duplicate_outside_old_prefix_is_removed_before_counting_slots():
    fixture = data(source_count=26, record_ids=[0] + list(range(1, 25)) + [0])
    board, _ = execute(fixture, limit=3)
    stats = board.diagnostics.preselection
    assert stats.duplicate_records == stats.duplicate_excluded == 1
    assert board.metadata.pattern_requests == 3
    assert [row.departure.run_ref for row in board.matches] == ["bench-0", "bench-1", "bench-2"]


@pytest.mark.parametrize("conflict", ["platform", "estimate", "malformed_platform", "malformed_estimate"])
def test_outside_conflicts_cannot_validate_an_early_selected_record(conflict):
    fixture = data(source_count=26, record_ids=list(range(25)) + [0])
    last = rows(fixture)[-1]
    if conflict == "platform":
        last["platform_number"] = "99"
    elif conflict == "estimate":
        last["estimated_departure_utc"] = "2026-11-28T04:40:00Z"
    elif conflict == "malformed_platform":
        last["platform_number"] = True
    else:
        last["estimated_departure_utc"] = "invalid"
    board, transport = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-1"
    assert board.diagnostics.preselection.conflicting_records == 2
    assert board.metadata.ordering_confidence == "unresolved_within_window"
    assert "/v3/pattern/run/bench-0/route_type/0" not in transport.paths


def test_cutoff_ties_remain_stable_and_are_unknown_outside_selection():
    fixture = data(source_count=25, time_overrides={str(i): {"scheduled": 60} for i in range(25)})
    board, _ = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-0"
    assert board.metadata.pattern_requests == 10 and board.metadata.pattern_budget_skips == 10
    assert board.diagnostics.preselection.tied_window_excluded == 5
    assert board.diagnostics.ordering.tied == 15 and not board.diagnostics.ordering.prefix_resolved_within_window


def test_ties_at_selection_boundary_do_not_invalidate_a_strictly_earlier_returned_prefix():
    fixture = data(source_count=25, time_overrides={str(i): {"scheduled": 1200} for i in range(19, 25)})
    board, _ = execute(fixture)
    assert board.diagnostics.preselection.tied_window_excluded == 5
    assert board.diagnostics.ordering.tied == 0 and board.diagnostics.ordering.prefix_resolved_within_window
    assert board.metadata.pattern_requests == 1


def test_small_and_empty_buffers_do_not_invent_extra_candidates():
    for count in (0, 1, 3, 19):
        board, _ = execute(data(source_count=count))
        assert board.diagnostics.preselection.selected_candidates == count
        assert board.diagnostics.preselection.timed_window_excluded == 0
        assert len(board.matches) == (1 if count else 0)


def test_freshness_is_rechecked_after_preselection_and_lost_matches_are_replenished():
    fixture = data(source_count=3, time_overrides={"0": {"scheduled": 1.1}})
    board, _ = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-1"
    assert board.metadata.matches_lost_to_freshness == board.metadata.past_excluded == 1
    assert board.diagnostics.preselection.past_excluded == 0
    assert board.metadata.pattern_requests == 2


def test_exhausted_pattern_budget_does_not_expand_selection_or_source_requests():
    fixture = data(source_count=240, nonmatching_first=10)
    board, transport = execute(fixture, limit=3)
    assert board.matches == [] and board.metadata.pattern_requests == 10
    assert board.metadata.pattern_budget_skips == 10
    assert board.diagnostics.preselection.selected_candidates == 20
    assert board.diagnostics.outside_selection_unknown_by_reason == {"candidate_window_limit": 220}
    assert board.diagnostics.ordering.timed_without_cutoff == 230
    assert len(transport.paths) == 11


def test_discarded_records_do_not_trigger_route_disruption_enrichment():
    fixture = data(record_ids=list(reversed(range(40))))
    rows(fixture)[0].update(disruption_ids=[9876], route_id=2999)
    board, transport = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-0"
    assert transport.paths == ["/v3/departures/route_type/0/stop/1162", "/v3/pattern/run/bench-0/route_type/0"]


def test_ordinary_departure_board_still_uses_original_prefix_and_rejects_bad_prefix_records():
    fixture = data(record_ids=list(reversed(range(40))))
    timer = ControlledTimer()
    transport = TimedFixtureTransport(fixture, timer)
    response = get_departures_response(1162, max_results=20, config=transport.config, transport=transport)
    assert [row.run_ref for row in response.departures] == [f"bench-{i}" for i in range(39, 19, -1)]
    assert response.source_departure_count == 40
    rows(fixture)[0] = None
    transport = TimedFixtureTransport(fixture, ControlledTimer())
    with pytest.raises(PTVRequestError):
        get_departures_response(1162, max_results=20, config=transport.config, transport=transport)


def test_raw_data_does_not_enter_diagnostics_or_sanitized_trace():
    fixture = data(source_count=2)
    rows(fixture)[0] = {"estimated_departure_utc": "signature=private https://private.invalid", "api_key": "private"}
    board, _ = execute(fixture)
    trace = AgentTrace()
    trace.record_tool("get_departures_to_destination", "call", {"limit": 1}, {"ok": True},
                      diagnostics=board.diagnostics.model_dump(mode="json"))
    snapshot = trace.as_dict()["tool_calls"][0]["diagnostics"]
    assert snapshot["preselection"]["malformed_records"] == 1
    assert snapshot["outside_selection_unknown_by_reason"] == {"malformed_departure_record": 1}
    assert "private" not in json.dumps(snapshot) and "raw_payload" not in json.dumps(snapshot)


def test_all_malformed_records_are_inconclusive_not_a_successful_empty_source():
    fixture = data(source_count=3)
    rows(fixture)[:] = [None, "malformed", {"estimated_departure_utc": "bad"}]
    board, transport = execute(fixture)
    assert board.status == "partial" and board.reason == "no_confirmed_matches_unverifiable"
    assert board.matches == [] and board.metadata.pattern_requests == 0
    assert board.diagnostics.preselection.raw_records == board.diagnostics.preselection.malformed_records == 3
    assert board.diagnostics.ordering.cutoff_utc is None and board.diagnostics.ordering.untimed == 3
    assert len(transport.paths) == 1


def test_outside_unknowns_that_become_past_are_not_reported_as_current_earlier_gaps():
    fixture = data(source_count=2)
    rows(fixture)[0].update(platform_number=True, scheduled_departure_utc="2026-11-28T04:00:00.8Z")
    board, _ = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-1"
    assert board.diagnostics.preselection.malformed_excluded == 1
    assert board.diagnostics.outside_selection_became_past == 1
    assert board.diagnostics.outside_selection_unknown_by_reason == {}
    assert board.diagnostics.ordering.relevant_unknowns == 0


def test_equal_times_keep_source_order_instead_of_sorting_by_run_label():
    fixture = data(source_count=3, record_ids=[2, 0, 1],
                   time_overrides={str(i): {"scheduled": 60} for i in range(3)})
    board, _ = execute(fixture)
    assert [row.departure.run_ref for row in board.candidates] == ["bench-2", "bench-0", "bench-1"]
    assert board.matches[0].departure.run_ref == "bench-2"


def test_benchmark_compares_identical_buffers_and_restores_previous_selection_adapter(tmp_path):
    import destination_service
    from benchmarks import destination as benchmark

    original = destination_service.get_departures_with_disruptions
    summary, _ = benchmark.run_suite(case_id="provider_grouped_240", results_dir=tmp_path)
    current = summary["results"][0]
    previous = current["previous_selection"]
    assert summary["cases_passed"] == summary["previous_selection_cases_passed"] == 1
    assert current["received"] == previous["received"] == 240
    assert current["returned"] == ["bench-0", "bench-1", "bench-2"]
    assert previous["returned"] == ["bench-40", "bench-41", "bench-42"]
    assert current["pattern_requests"] == previous["pattern_requests"] == 3
    assert current["earliest_correct"] is True and previous["earliest_correct"] is False
    assert current["elapsed_seconds"] == previous["elapsed_seconds"] == 1.75
    assert destination_service.get_departures_with_disruptions is original


def test_previous_benchmark_versions_remain_separate_from_current_labels():
    from benchmarks import destination as benchmark

    previous = json.loads(benchmark.SELECTION_BASELINE_PATH.read_text())
    assert previous["dataset_version"] == "0.2.0" and len(previous["cases"]) == 20
    current = json.loads(benchmark.CASES_PATH.read_text())
    assert current["dataset_version"] == "0.3.0" and len(current["cases"]) == 26


def test_identical_malformed_records_are_deduplicated_without_becoming_confirmed():
    fixture = data(source_count=3)
    invalid = deepcopy(rows(fixture)[0])
    invalid["platform_number"] = True
    rows(fixture)[0] = deepcopy(invalid)
    rows(fixture)[2] = deepcopy(invalid)
    board, _ = execute(fixture)
    assert board.matches[0].departure.run_ref == "bench-1"
    stats = board.diagnostics.preselection
    assert stats.malformed_records == 2 and stats.duplicate_records == stats.duplicate_excluded == 1
    assert stats.conflicting_records == 0 and stats.malformed_excluded == 1
    assert board.diagnostics.outside_selection_unknown_by_reason == {"malformed_departure_record": 1}
