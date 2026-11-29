from copy import deepcopy
from datetime import datetime
import json
import socket

import httpx
import httpx2
import pytest

import agent
from benchmarks import pattern_budgets as budgets
from evals.fixture_transport import FixtureMiss
from ptv import PTVConfig


DATA = json.loads(budgets.CASES_PATH.read_text(encoding="utf-8"))
REFERENCE = datetime.fromisoformat(DATA["reference_time_utc"])
CASES = {case["case_id"]: case for case in DATA["cases"]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Budget comparisons must not use credentials, live HTTP or OpenAI")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda case: case["case_id"])
def test_manual_goldens_for_all_policies(case):
    before = deepcopy(case)
    result = budgets.run_case(case, REFERENCE)
    assert case == before
    hashes = set()
    for policy, row in result["policies"].items():
        assert row["passed"], {key: (row.get(key), row["expected"].get(key)) for key in row["failed_checks"]}
        assert row["fixture_misses"] == 0
        assert row["http_requests"] == row["pattern_requests"] + 1
        assert row["selected"] <= 20
        assert row["pattern_requests"] <= (15 if policy == "conditional_10_to_15" else budgets.POLICIES[policy])
        assert row["global_ordering_established"] is False
        assert row["unknown_count"] == sum(row["unknown_by_reason"].values())
        assert row["lookup_failures"] + row["patterns_fetched"] == row["pattern_requests"]
        hashes.add(row["fixture_sha256"])
    assert len(hashes) == 1


def test_every_fixture_preserves_run_route_stop_and_service_time_identity():
    for case in DATA["cases"]:
        fixture = budgets.synthetic_fixture(case, REFERENCE)
        board = fixture["responses"][0]["response"]["body"]
        departures = {row["run_ref"]: row for row in board["departures"]}
        for entry in fixture["responses"][1:]:
            body = entry["response"]["body"]
            if entry["response"]["status_code"] != 200:
                assert entry["response"]["status_code"] == 503
                continue
            boarding = body["departures"][0]
            source = departures[boarding["run_ref"]]
            assert boarding["stop_id"] == source["stop_id"] == 1162
            assert boarding["scheduled_departure_utc"] == source["scheduled_departure_utc"]
            assert boarding["route_id"] == source["route_id"]
            assert boarding["direction_id"] == source["direction_id"]
            assert body["runs"][boarding["run_ref"]]["route_id"] == source["route_id"]
            assert all(row["run_ref"] == source["run_ref"] for row in body["departures"])
        serialized = json.dumps(fixture)
        assert "signature" not in serialized and "api_key" not in serialized and "https://" not in serialized


@pytest.mark.parametrize("case_id", ["first_matching_candidate", "early_count_fulfilment",
    "incomplete_earlier_count_fulfilled", "equal_time_twelve_candidates", "small_buffer_exhausted"])
def test_conditional_policy_does_not_extend_after_fulfilment_or_without_work(case_id):
    policies = budgets.run_case(CASES[case_id], REFERENCE)["policies"]
    conditional = policies["conditional_10_to_15"]
    assert conditional["extended"] is False
    assert conditional["additional_pattern_requests"] == 0
    assert conditional["pattern_order"] == policies["fixed_10"]["pattern_order"]


def test_extension_counts_continued_work_not_a_second_ten_request_prefix():
    policies = budgets.run_case(CASES["third_match_at_15"], REFERENCE)["policies"]
    conditional = policies["conditional_10_to_15"]
    assert conditional["extended"] and conditional["shared_prefix_verified"]
    assert conditional["pattern_order"][:10] == policies["fixed_10"]["pattern_order"]
    assert conditional["pattern_requests"] == 15 and conditional["additional_pattern_requests"] == 5
    assert conditional["elapsed_seconds"] == 4.75 and conditional["additional_controlled_seconds"] == 1.25


def test_counterfactual_rejects_different_request_prefix(monkeypatch):
    ordinary = budgets._execute
    def execute(case, fixture, reference, budget):
        row = ordinary(case, fixture, reference, budget)
        if budget == 15:
            row["pattern_order"][0] = "different-service"
        return row
    monkeypatch.setattr(budgets, "_execute", execute)
    with pytest.raises(ValueError, match="identical shared request prefix"):
        budgets.run_case(CASES["third_match_at_15"], REFERENCE)


def test_incomplete_evidence_is_not_an_http_failure_or_ordering_success():
    policies = budgets.run_case(CASES["incomplete_earlier_count_fulfilled"], REFERENCE)["policies"]
    for row in policies.values():
        assert row["fulfilled"] and row["qualified_fulfilment"]
        assert row["incomplete_outcomes"] == 1 and row["lookup_failures"] == 0
        assert row["earlier"] == 1 and row["earliest_match_verified_within_buffer"] is False
        assert row["incomplete_pattern_evidence"]["subreason_counts"] == {"missing_departure_sequence": 1}


def test_equal_times_can_benefit_from_fixed_but_not_count_conditional_extension():
    policies = budgets.run_case(CASES["equal_time_twelve_candidates"], REFERENCE)["policies"]
    assert policies["fixed_10"]["tied"] == policies["conditional_10_to_15"]["tied"] == 2
    assert policies["fixed_15"]["tied"] == policies["fixed_12"]["tied"] == 0
    assert policies["fixed_15"]["earliest_match_verified_within_buffer"]
    assert not policies["conditional_10_to_15"]["earliest_match_verified_within_buffer"]


def test_freshness_loss_and_candidate_window_cannot_be_hidden_by_larger_budgets():
    fresh = budgets.run_case(CASES["freshness_during_slow_patterns"], REFERENCE)["policies"]
    assert fresh["fixed_10"]["returned"] == ["bench-1"]
    assert fresh["fixed_12"]["returned"] == []
    assert fresh["fixed_15"]["returned"] == ["bench-14"]
    assert fresh["fixed_15"]["elapsed_seconds"] == 151 and fresh["fixed_15"]["matches_lost"] == 2
    window = budgets.run_case(CASES["matches_outside_candidate_window"], REFERENCE)["policies"]
    assert all(not row["returned"] and row["window_excluded"] == 220 for row in window.values())


def test_missing_fixture_never_falls_back_to_live_network(monkeypatch):
    ordinary = budgets.synthetic_fixture
    def missing(case, reference):
        fixture = ordinary(case, reference)
        fixture["responses"] = fixture["responses"][:1]
        return fixture
    monkeypatch.setattr(budgets, "synthetic_fixture", missing)
    with pytest.raises(FixtureMiss, match="fixture_miss"):
        budgets.run_case(CASES["first_matching_candidate"], REFERENCE)


def test_new_cli_is_offline_saves_comparisons_and_preserves_prior_runs(tmp_path, capsys):
    assert budgets.main(["--results-dir", str(tmp_path)]) == 0
    saved = next(tmp_path.glob("*/summary.json"))
    before = saved.read_bytes()
    summary = json.loads(before)
    assert summary["cases_passed"] == summary["cases_attempted"] == 17
    assert summary["fixture_misses"] == 0
    assert summary["comparison"]["fixed_10"]["count_fulfilled"] == 5
    assert summary["comparison"]["conditional_10_to_15"]["count_fulfilled"] == 12
    assert budgets.main(["--case", "first_matching_candidate", "--results-dir", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("*/summary.json"))) == 2 and saved.read_bytes() == before
    assert "Checks: 17/17" in capsys.readouterr().out
    with pytest.raises(ValueError, match="Unknown"):
        budgets.run_suite(case_id="not-a-case", results_dir=tmp_path)
