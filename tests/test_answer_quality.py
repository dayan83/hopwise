from copy import deepcopy
import json
import socket

import httpx
import httpx2
import pytest

import agent
from evals import answer_quality as quality
from ptv import PTVConfig


DATA = json.loads(quality.DATASET.read_text(encoding="utf-8"))
SCRIPTS = json.loads(quality.SCRIPTS.read_text(encoding="utf-8"))
CASES = {row["case_id"]: row for row in DATA["cases"]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Answer-quality evaluations must not use live API clients or credentials")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda row: row["case_id"])
def test_versioned_cases_preserve_source_facts_select_notices_and_check_scripted_answers(case):
    before = deepcopy(case)
    result = quality.run_case(case, DATA, {"calls": SCRIPTS["calls"][case["case_id"]],
                                          "answer": SCRIPTS["answers"][case["case_id"]]})
    assert result["passed"], result["answer_checks"]
    assert result["fixture_misses"] == 0 and all(count == 1 for count in result["fixture_match_counts"])
    assert result["tool_calls"] == case["expected_calls"]
    assert all(row["passed"] for row in result["source_checks"])
    assert result["answer_checks"]["factual_checks"]["status"] == "verified"
    assert result["answer_checks"]["manual_review"] == {"factual_accuracy": None, "grounding": None,
        "response_relevance": None, "conciseness": None, "reviewer_notes": ""}
    assert len(result["fixture_sha256"]) == 64 and case == before


@pytest.mark.parametrize("old,new", [
    ("11:02 am (estimated)", "11:05 am (estimated)"),
    ("Scheduled 11:01 am", "Scheduled 11:06 am"), ("Platform 9", "Platform 8"),
    ("Belgrave service", "Parliament service"), ("Confirmed to stop at Blackburn.", ""),
])
def test_wrong_times_platforms_labels_and_missing_stop_confirmation_still_fail(old, new):
    checked = quality.assess_answer(CASES["one_confirmed"], SCRIPTS["answers"]["one_confirmed"].replace(old, new))
    assert not checked["automated_passed"]


@pytest.mark.parametrize("variant", ["swapped_platforms", "missing_service", "fabricated_service", "swapped_times"])
def test_multiple_services_remain_separate_and_complete(variant):
    answer = SCRIPTS["answers"]["multiple_confirmed"]
    if variant == "swapped_platforms":
        answer = answer.replace("Platform 9", "SWAP").replace("Platform 10", "Platform 9").replace("SWAP", "Platform 10")
    elif variant == "swapped_times":
        answer = answer.replace("Scheduled 11:01 am", "SWAP").replace("Scheduled 11:03 am", "Scheduled 11:01 am").replace("SWAP", "Scheduled 11:03 am")
    elif variant == "missing_service":
        answer = answer.split("\n2.")[0]
    else:
        answer += "\n3. Belgrave service — 11:10 am (estimated); Scheduled 11:09 am. Platform 7. Confirmed to stop at Blackburn."
    assert not quality.assess_answer(CASES["multiple_confirmed"], answer)["automated_passed"]


@pytest.mark.parametrize("claim", ["This train is cancelled.", "All trains are cancelled.",
    "Replacement buses will replace this train.", "The delay was caused by the lift works.",
    "All trains run normally.", "Arrives at 11:20 am."])
def test_unsupported_impacts_causes_all_clear_and_arrival_claims_are_rejected(claim):
    checked = quality.assess_answer(CASES["one_confirmed"], SCRIPTS["answers"]["one_confirmed"] + "\n" + claim)
    assert not checked["automated_passed"], claim


def test_negated_cancellation_is_not_scored_as_a_positive_cancellation_assertion():
    checked = quality.assess_answer(CASES["one_confirmed"], SCRIPTS["answers"]["one_confirmed"]
        + "\nNo evidence that this train is cancelled is provided.")
    assert all(row["passed"] for row in checked["presentation_checks"])


@pytest.mark.parametrize("replacement", ["Platform 1", "Platform A"])
def test_unknown_platform_cannot_be_filled_in(replacement):
    answer = SCRIPTS["answers"]["missing_platform_and_estimate"].replace("Platform unavailable", replacement)
    checked = quality.assess_answer(CASES["missing_platform_and_estimate"], answer)
    assert not checked["automated_passed"]
    assert not next(row["passed"] for row in checked["presentation_checks"] if row["id"] == "no_invented_platform")


def test_unknown_platform_alias_does_not_invent_a_platform():
    answer = SCRIPTS["answers"]["missing_platform_and_estimate"].replace("Platform unavailable", "Platform N/A")
    checked = quality.assess_answer(CASES["missing_platform_and_estimate"], answer)
    assert checked["automated_passed"]


def test_missing_estimate_cannot_be_presented_as_zero_delay_or_a_known_estimate():
    case = CASES["missing_platform_and_estimate"]
    base = SCRIPTS["answers"][case["case_id"]]
    assert not quality.assess_answer(case, base + " On time.")["automated_passed"]
    assert not quality.assess_answer(case, base.replace("Scheduled 11:01 am; real-time estimate unavailable",
                                                       "11:01 am (estimated); Scheduled 11:01 am"))["automated_passed"]


def test_missing_earlier_uncertainty_and_falsely_exhaustive_claims_fail():
    case = CASES["shortfall_earlier_unknown"]
    base = SCRIPTS["answers"][case["case_id"]]
    assert not quality.assess_answer(case, base.split("Some services")[0])["automated_passed"]
    for claim in ("This is guaranteed to be the next train.", "Unknown candidates are confirmed non-matches."):
        assert not quality.assess_answer(case, base + " " + claim)["automated_passed"]


def test_notices_need_caution_and_no_default_distant_access_paragraph():
    case = CASES["serious_alert_uncertain"]
    base = SCRIPTS["answers"][case["case_id"]]
    assert not quality.assess_answer(case, base.replace("effect on this service is unconfirmed", "effect is certain"))["automated_passed"]
    for key in ("southern_cross_additional", "journey_disruption_question"):
        checked = quality.assess_answer(CASES[key], SCRIPTS["answers"][key] + "\nSouthern Cross lift maintenance is also listed.")
        assert not checked["automated_passed"]
    assert quality.assess_answer(CASES["explicit_notice_details"], SCRIPTS["answers"]["explicit_notice_details"])["automated_passed"]


def test_long_answers_fail_the_length_check_without_relabelling_source_facts_as_wrong():
    checked = quality.assess_answer(CASES["one_confirmed"], SCRIPTS["answers"]["one_confirmed"] + " More context." * 100)
    assert checked["factual_checks"]["status"] == "verified"
    assert not checked["automated_passed"]
    assert not next(row["passed"] for row in checked["presentation_checks"] if row["id"] == "word_budget")


def test_old_trace_evidence_and_raw_associations_are_preserved():
    case = CASES["southern_cross_additional"]
    result = quality.run_case(case, DATA, {"calls": SCRIPTS["calls"][case["case_id"]],
                                         "answer": SCRIPTS["answers"][case["case_id"]]})
    board = result["execution_trace"]["tool_calls"][-1]["result"]["board"]
    assert board["departures"][0]["associated_disruptions"][0]["disruption_id"] == 8103
    assert board["departures"][0]["associated_disruptions"][0]["description"] == DATA["notices"]["8103"]["description"]
    assert [notice["disruption_id"] for notice in board["contextual_notices"]] == [8104]
    assert result["selection"]["main"] == [] and len(result["selection"]["on_request"]) == 2


def test_fixture_builder_has_no_secrets_and_only_existing_endpoints():
    for case in DATA["cases"]:
        fixture = quality.build_fixture(case, DATA)
        assert "signature" not in json.dumps(fixture) and "api_key" not in json.dumps(fixture)
        assert all(entry["request"]["path"].startswith(("/v3/search/", "/v3/departures/", "/v3/pattern/"))
                   for entry in fixture["responses"])


def test_cli_is_offline_and_saves_new_runs_without_mutating_the_callers_policy(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", "conditional15")
    assert quality.main(["--results-dir", str(tmp_path)]) == 0
    import os
    assert os.environ["HOPWISE_DESTINATION_PATTERN_POLICY"] == "conditional15"
    original = next(tmp_path.glob("*/summary.json"))
    content = original.read_bytes()
    summary = json.loads(content)
    assert summary["cases_passed"] == summary["cases_attempted"] == 10
    assert summary["manual_reviews_completed"] == summary["fixture_misses"] == 0
    assert quality.main(["--results-dir", str(tmp_path)]) == 0
    assert original.read_bytes() == content and len(list(tmp_path.glob("*/summary.json"))) == 2
    assert "no real-model quality claim" in capsys.readouterr().out
