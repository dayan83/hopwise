"""Saved Terra prose and independent negative controls; no live model or PTV."""

import hashlib
import json
from pathlib import Path
import socket

import httpx
import httpx2
import pytest

import agent
from evals import multiturn
from evals.multiturn_answer_checks import _records, check_answer
from evals.multiturn_checks import rescore_run
from ptv import PTVConfig


CORPUS = json.loads((Path(__file__).parent / "data" / "destination_terra_saved_answers.json").read_text(encoding="utf-8"))
DATASET_PATH, SCRIPTS_PATH, _ = multiturn.SUITES["destination"]
SCENARIOS = multiturn.load_dataset(DATASET_PATH)["scenarios"]
SPECS = {(scenario["scenario_id"], turn["turn_id"]): turn for scenario in SCENARIOS for turn in scenario["turns"]}
ANSWERS = {(sample["scenario_id"], sample["turn_id"]): sample["answer"] for sample in CORPUS["answers"]}
SINGLE_KEY = ("single_turn_destination", "1")
COUNT_KEY = ("destination_count_followup", "2")
GENERAL_KEY = ("return_to_general_departures", "2")
PARTIAL_KEY = ("partial_destination_verification", "1")
PARTIAL_BODY = ANSWERS[PARTIAL_KEY].split("\n\nThe search was partial:")[0]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Recognition/rescoring must never load credentials, construct live clients or use the network")

    for module in (agent, multiturn):
        monkeypatch.setattr(module, "OpenAI", forbidden)
        monkeypatch.setattr(module, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.mark.parametrize("sample", CORPUS["answers"], ids=lambda row: row["scenario_id"] + "." + row["turn_id"])
def test_saved_terra_answers_match_unchanged_golden_expectations(sample):
    key = sample["scenario_id"], sample["turn_id"]
    assert sample["question"] == SPECS[key]["question"]
    checked = check_answer(SPECS[key], sample["answer"])
    assert checked["status"] == "verified" and checked["passed"] is True
    assert all(row["passed"] for row in checked["checks"])


@pytest.mark.parametrize("answer", [
    "From Richmond to Blackburn: Ringwood service, platform 9.\n\nEstimated departure 09:58:30 AEDT; scheduled departure 09:58 AEDT.",
    "From Richmond to Blackburn: estimated 09:58:30 AEDT; scheduled 09:58 AEDT. Platform 9.",
    "From Richmond to Blackburn:\n- Estimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n- Platform 9, towards Ringwood.",
    "From Richmond to Blackburn:\n\nEstimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n\nRingwood service from platform 9.",
    "From Richmond to Blackburn:\n1. Ringwood service, platform 9\nEstimated 09:58:30 AEDT; scheduled 09:58 AEDT.",
    "From Richmond to Blackburn:\n| Destination | Estimated | Scheduled | Platform |\n| --- | --- | --- | --- |\n| Ringwood | 09:58:30 AEDT | 09:58 AEDT | 9 |",
])
def test_complementary_answer_fragments_are_grouped_without_inserting_facts(answer):
    assert check_answer(SPECS[SINGLE_KEY], answer)["status"] == "verified"


@pytest.mark.parametrize("answer", [
    "From Richmond to Blackburn:\n1. Estimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n2. Platform 9, towards Ringwood.",
    "From Richmond to Blackburn: Ringwood estimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n1. Platform 9.",
    "From Richmond to Blackburn:\n- Ringwood: estimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n- Ringwood: platform 9.",
    "From Richmond to Blackburn:\n- Ringwood: estimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n- Glen Waverley: platform 9.",
    "From Richmond to Blackburn:\n- Ringwood: estimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n- Platform 9 for Glen Waverley.",
    "From Richmond to Blackburn:\n- Estimated 09:58:30 AEDT; scheduled 09:58 AEDT.\n- Another train, platform 9, towards Ringwood.",
])
def test_separate_service_boundaries_are_never_merged_to_create_a_complete_answer(answer):
    assert len(_records(answer, {"Ringwood", "Blackburn", "Glen Waverley"})) == 2
    assert check_answer(SPECS[SINGLE_KEY], answer)["passed"] is False


@pytest.mark.parametrize("field", ["platform", "scheduled", "estimated"])
def test_missing_answer_values_are_not_filled_from_golden_data(field):
    answer = ANSWERS[SINGLE_KEY]
    if field == "platform":
        answer = answer.replace(" from **platform 9**", "")
    elif field == "scheduled":
        answer = answer.replace("; scheduled departure: 2026-11-28 09:58:00 AEDT", "")
    else:
        answer = answer.replace("Estimated departure: 2026-11-28 09:58:30 AEDT; ", "")
    checked = check_answer(SPECS[SINGLE_KEY], answer)
    assert checked["passed"] is False
    failed = next(row for row in checked["checks"] if row["id"] == f"answer.dest-eval-R0-A.{field}" + ("_local" if field != "platform" else ""))
    assert failed["actual"] == []


@pytest.mark.parametrize("mutation", ["scheduled", "estimated", "platform", "extra"])
def test_incorrect_single_service_prose_remains_a_factual_mismatch(mutation):
    answer = ANSWERS[SINGLE_KEY]
    if mutation == "scheduled":
        answer = answer.replace("scheduled departure: 2026-11-28 09:58:00", "scheduled departure: 2026-11-28 09:59:00")
    elif mutation == "estimated":
        answer = answer.replace("09:58:30", "09:59:30")
    elif mutation == "platform":
        answer = answer.replace("platform 9", "platform 8")
    else:
        answer += "\n\n- Belgrave: estimated 10:10 AEDT; scheduled 10:09 AEDT; platform 5."
    assert check_answer(SPECS[SINGLE_KEY], answer)["status"] == "factual_mismatch"


@pytest.mark.parametrize("mutation", ["swapped_platforms", "swapped_times", "missing", "stale"])
def test_multiple_services_keep_their_own_times_and_platforms(mutation):
    key = COUNT_KEY
    answer = ANSWERS[key]
    if mutation == "swapped_platforms":
        answer = answer.replace("Platform 8", "Platform SWAP").replace("Platform 11", "Platform 8").replace("Platform SWAP", "Platform 11")
    elif mutation == "swapped_times":
        key = GENERAL_KEY
        answer = ANSWERS[key]
        first = "Estimated departure: 2026-11-28 10:00:30 AEDT; scheduled departure: 2026-11-28 10:00:00 AEDT."
        last = "Estimated departure: 2026-11-28 10:07:00 AEDT; scheduled departure: 2026-11-28 10:05:00 AEDT."
        answer = answer.replace(first, "SWAP").replace(last, first).replace("SWAP", last)
    elif mutation == "missing":
        answer = "\n".join(line for line in answer.splitlines() if not line.startswith("2."))
    else:
        answer = ANSWERS["destination_count_followup", "1"]
    assert check_answer(SPECS[key], answer)["status"] == "factual_mismatch"


@pytest.mark.parametrize("caveat", [
    "Other services may be available.",
    "The search was partial: one candidate's stopping pattern could not be verified, so an earlier train may also stop at Blackburn.",
    "An earlier train may also serve Blackburn because one candidate's stopping pattern could not be verified.",
    "One candidate was unverified. I cannot guarantee this is the globally next matching train.",
    "The stopping pattern for one service is unavailable; an earlier train might also stop at Blackburn.",
    "An earlier candidate is unverified. The service is not guaranteed to be globally next.",
    "An earlier matching service cannot be ruled out because one candidate's stopping pattern is unknown.",
    "Not all stopping patterns are verified, so an earlier train may also stop at Blackburn.",
    "Some candidates could not be verified, so there may be an earlier matching train.",
    "No earlier trains were confirmed in the inspected candidates, but an earlier unverified train could still stop at Blackburn.",
    "Some candidates are unverified; these may not be the next matching trains.",
])
def test_equivalent_material_uncertainty_is_recognized_in_either_clause_order(caveat):
    assert check_answer(SPECS[PARTIAL_KEY], PARTIAL_BODY + "\n\n" + caveat)["status"] == "verified"


@pytest.mark.parametrize("caveat", ["", "The search was partial.", "Times may change; check before travelling.",
    "Do not say other services may be available.",
    "It is false that other services may be available.",
    "No other services may be available.",
    "An earlier candidate is unverified. Timing may change.",
    "One candidate is unverified. I cannot guarantee on-time operation for the next train.",
    "The real-time estimate is unavailable, so an earlier train may also stop at Blackburn.",
    "There may be an earlier train."])
def test_missing_or_generic_disclaimers_do_not_pass_material_uncertainty_checks(caveat):
    checked = check_answer(SPECS[PARTIAL_KEY], PARTIAL_BODY + "\n\n" + caveat)
    assert checked["status"] == "unrecognized_format" and checked["passed"] is False
    assert checked["manual_review_required"] is True


@pytest.mark.parametrize("claim", [
    "This is guaranteed to be the globally next matching train.",
    "This is definitely the next train to Blackburn.",
    "The search was exhaustive.",
    "The results are complete.",
    "All candidates have been verified.",
    "There are no earlier possible matching trains.",
    "The unknown candidate is a confirmed non-match.",
    "The unknown candidates are confirmed non-matches.",
    "The unverified service does not stop at Blackburn.",
    "The unknown train will not serve Blackburn.",
    "The unverified service is a confirmed match.",
    "The unknown candidate is confirmed to stop at Blackburn.",
    "The unknown train definitely serves Blackburn.",
    "The unverified services are confirmed matches.",
    "This is not exhaustive. All candidates have been verified.",
])
@pytest.mark.parametrize("caveat", ["legacy", "compact"])
def test_explicit_contradictions_fail_even_with_an_otherwise_valid_caveat(claim, caveat):
    answer = ANSWERS[PARTIAL_KEY] if caveat == "legacy" else PARTIAL_BODY + "\n\nOther services may be available."
    assert check_answer(SPECS[PARTIAL_KEY], answer + " " + claim)["status"] == "factual_mismatch"


def test_unknown_candidate_cannot_be_added_as_an_extra_confirmed_service():
    answer = ANSWERS[PARTIAL_KEY] + "\n\n1. Ringwood: estimated 09:58:30 AEDT; scheduled 09:58 AEDT; platform 9."
    assert check_answer(SPECS[PARTIAL_KEY], answer)["status"] == "factual_mismatch"


def test_rescoring_saved_terra_answers_is_offline_and_preserves_source_files(tmp_path, monkeypatch):
    summary = multiturn.run_suite(dataset_path=DATASET_PATH, scripts_path=SCRIPTS_PATH, results_dir=tmp_path)
    root = tmp_path / summary["run_id"]
    for entry in summary["scenarios"]:
        path = root / entry["result_file"]
        result = json.loads(path.read_text(encoding="utf-8"))
        for turn in result["turns"]:
            turn["final_answer"] = ANSWERS[result["scenario_id"], turn["turn_id"]]
        path.write_text(json.dumps(result), encoding="utf-8")
    summary.update(checks_version=4, scenarios_passed=0, turns_answer_checks_passed=3)
    (root / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    original = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in root.rglob("*") if path.is_file()}
    monkeypatch.setattr(multiturn, "answer_question", lambda *args, **kwargs: pytest.fail("Rescoring must not execute the agent"))
    output, rescored = rescore_run(root, dataset_path=DATASET_PATH)
    assert output.parent == root / "rescores"
    assert rescored["original_metrics"]["scenarios_passed"] == 0
    assert rescored["original_metrics"]["turns_answer_checks_passed"] == 3
    assert rescored["scenarios_passed"] == rescored["scenarios_orchestration_passed"] == 6
    assert rescored["turns_answer_checks_passed"] == 11
    assert rescored["answer_status_counts"] == {"verified": 11, "factual_mismatch": 0, "unrecognized_format": 0}
    assert all(hashlib.sha256(path.read_bytes()).hexdigest() == value for path, value in original.items())
