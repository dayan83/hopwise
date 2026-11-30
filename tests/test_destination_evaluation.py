from copy import deepcopy
import csv
from datetime import datetime
import json
from pathlib import Path
import socket
from types import SimpleNamespace

import httpx
import httpx2
import pytest

import agent
from evals import multiturn
from evals.fixture_transport import FixtureTransport
from evals.destination_execution import execution_spec
from evals.multiturn_answer_checks import check_answer
from evals.multiturn_checks import rescore_run, score_scenario
from ptv import PTVConfig


DATASET_PATH, SCRIPTS_PATH, _ = multiturn.SUITES["destination"]
DATASET = multiturn.load_dataset(DATASET_PATH)
SCENARIOS = {row["scenario_id"]: row for row in DATASET["scenarios"]}
SCRIPTS = json.loads(SCRIPTS_PATH.read_text(encoding="utf-8"))["scenarios"]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Destination evaluations must not load credentials, construct real SDK clients or use the network")

    for module in (agent, multiturn):
        monkeypatch.setattr(module, "OpenAI", forbidden)
        monkeypatch.setattr(module, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def run(directory, **kwargs):
    return multiturn.run_suite(dataset_path=DATASET_PATH, scripts_path=SCRIPTS_PATH, results_dir=directory, **kwargs)


def saved(directory):
    path = next(directory.glob("*/summary.json"))
    summary = json.loads(path.read_text(encoding="utf-8"))
    results = {entry["scenario_id"]: json.loads((path.parent / entry["result_file"]).read_text(encoding="utf-8"))
               for entry in summary["scenarios"]}
    return path.parent, summary, results


@pytest.fixture
def suite(tmp_path):
    run(tmp_path)
    return saved(tmp_path)


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_scripted_scenario_verifies_tools_fresh_http_state_and_final_answer(scenario_id, tmp_path):
    summary = run(tmp_path, scenario_id=scenario_id)
    _, _, results = saved(tmp_path)
    result = results[scenario_id]
    assert summary["scenarios_passed"] == summary["scenarios_orchestration_passed"] == 1
    assert summary["answer_checks_enabled"] is True
    assert summary["turns_answer_checks_passed"] == len(SCENARIOS[scenario_id]["turns"])
    assert summary["fixture_misses"] == summary["turns_with_errors"] == 0
    for spec, turn, score in zip(SCENARIOS[scenario_id]["turns"], result["turns"], result["checks"]["turns"], strict=True):
        expected, contract = execution_spec(spec, turn)
        assert turn["fixture_coverage"]["match_counts"] == expected["expected_http_counts"]
        assert [row["response_index"] for row in turn["fixture_coverage"]["unused_requests"]] == [
            index + 1 for index, count in enumerate(expected["expected_http_counts"]) if not count]
        if contract is not None:
            assert contract["profile"] == "chronological_prefix_v1" and contract["integrity"]
        assert turn["state_after"] == spec["expected_state_after"]
        assert score["answer_checks"]["status"] == "verified"
        assert score["mechanical"]["automated_checks_passed"] is True
        assert all(row["passed"] for row in score["checks"])


def test_all_scenarios_isolate_sessions_refresh_each_turn_and_leave_manual_labels_empty(suite):
    root, summary, results = suite
    assert summary["scenarios_attempted"] == summary["scenarios_passed"] == 6
    assert summary["turns_attempted"] == summary["turns_completed"] == summary["turns_answer_checks_passed"] == 11
    assert len({row["session_id"] for row in results.values()}) == 6
    turns = [turn for scenario in results.values() for turn in scenario["turns"]]
    assert len({turn["fixture_instance_id"] for turn in turns}) == 11
    assert sum(sum(turn["fixture_coverage"]["match_counts"]) for turn in turns) == 44
    assert summary["mode"] == "scripted-offline"
    assert summary["configuration"]["max_tool_rounds"] == 5
    assert summary["total_token_usage"]["total_tokens"] is None
    assert all(check["passed"] for check in summary["isolation_checks"])
    with (root / "reviews.csv").open(encoding="utf-8", newline="") as stream:
        reviews = list(csv.DictReader(stream))
    assert len(reviews) == 11
    assert all(row["manual_factual_accuracy"] == row["manual_grounding"] == row["manual_response_relevance"] == "" for row in reviews)
    for scenario in results.values():
        assert scenario["initial_state"] == {"station_name": None, "departure_limit": None}
        for turn in scenario["turns"]:
            assert "scheduled_departure_utc" not in json.dumps(turn["preferences_sent"])
            assert "stop_id" not in json.dumps(turn["preferences_sent"])


def test_default_destination_cli_is_offline_even_when_keys_exist(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "present-but-not-authorized-for-use")
    assert multiturn.main(["--suite", "destination", "--all", "--results-dir", str(tmp_path)]) == 0
    assert saved(tmp_path)[1]["mode"] == "scripted-offline"


def test_prefix_contract_only_changes_execution_expectations(suite):
    _, _, results = suite
    spec = SCENARIOS["single_turn_destination"]["turns"][0]
    before = deepcopy(spec)
    adjusted, contract = execution_spec(spec, results["single_turn_destination"]["turns"][0])
    assert spec == before and contract["integrity"] and len(contract["sha256"]) == 64
    assert adjusted["expected_http_counts"] == [1, 1, 1, 1, 0, 0]
    assert spec["expected_http_counts"] == [1, 1, 1, 1, 1, 1]
    assert adjusted["expected_facts"]["search_metadata"]["pattern_requests"] == 1
    assert spec["expected_facts"]["search_metadata"]["pattern_requests"] == 3
    restored = deepcopy(adjusted)
    restored["expected_http_counts"] = before["expected_http_counts"]
    restored["expected_facts"]["search_metadata"] = before["expected_facts"]["search_metadata"]
    assert restored == before  # Answer facts, tool arguments, state and budgets are unchanged.


def test_historical_execution_record_keeps_original_strict_contract(suite):
    _, _, results = suite
    scenario = SCENARIOS["single_turn_destination"]
    spec = scenario["turns"][0]
    historical = deepcopy(results["single_turn_destination"])
    turn = historical["turns"][0]
    call = turn["execution_trace"]["tool_calls"][-1]
    call["result"]["search_metadata"] = deepcopy(spec["expected_facts"]["search_metadata"])
    call.pop("diagnostics", None)
    turn["fixture_coverage"].update(match_counts=list(spec["expected_http_counts"]), unused_requests=[])
    adjusted, contract = execution_spec(spec, turn)
    assert adjusted is spec and contract is None
    assert score_scenario(scenario, historical, check_answers=True)["passed"]
    turn["fixture_coverage"]["match_counts"][-1] = 0
    assert not score_scenario(scenario, historical, check_answers=True)["orchestration_passed"]


@pytest.mark.parametrize("mutation", ["missing_first_pattern", "extra_later_pattern", "wrong_counter",
                                     "wrong_fixture_hash", "unsupported_algorithm"])
def test_prefix_contract_still_rejects_wrong_execution_evidence(suite, mutation):
    _, _, results = suite
    result = deepcopy(results["single_turn_destination"])
    turn = result["turns"][0]
    metadata = turn["execution_trace"]["tool_calls"][-1]["result"]["search_metadata"]
    if mutation == "missing_first_pattern":
        turn["fixture_coverage"]["match_counts"][3] = 0
    elif mutation == "extra_later_pattern":
        turn["fixture_coverage"]["match_counts"][4] = 1
    elif mutation == "wrong_counter":
        metadata["patterns_verified"] = 0
    elif mutation == "wrong_fixture_hash":
        turn["fixture_sha256"] = "0" * 64
    else:
        metadata["algorithm_version"] = "unsupported"
    scored = score_scenario(SCENARIOS["single_turn_destination"], result, check_answers=True)
    assert scored["answer_checks_passed"]  # Correct prose cannot conceal invalid execution evidence.
    assert not scored["orchestration_passed"] and not scored["passed"]


def test_cli_requires_opt_in_and_preserves_existing_basic_default(tmp_path):
    with pytest.raises(SystemExit) as caught:
        multiturn.main(["--suite", "destination", "--model", "fake", "--results-dir", str(tmp_path)])
    assert caught.value.code == 2
    with pytest.raises(ValueError, match="explicit"):
        multiturn.run_real_suite(dataset_path=DATASET_PATH)
    assert multiturn.main(["--all", "--results-dir", str(tmp_path)]) == 0
    summary = saved(tmp_path)[1]
    assert summary["dataset"] == "multiturn_dataset.json" and summary["scenarios_passed"] == 5
    assert summary["answer_checks_enabled"] is False


class FakeOpenAI:
    api_key = "private-fake-sdk-key"

    def __init__(self):
        self.responses = self
        self.messages = iter([reply for turns in SCRIPTS.values() for replies in turns.values() for reply in replies])
        self.requests = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        reply = next(self.messages)
        index = len(self.requests)
        output = [SimpleNamespace(type="function_call", name=reply["tool"], arguments=json.dumps(reply["arguments"]),
                                  call_id=f"fake-{index}")] if "tool" in reply else []
        return SimpleNamespace(id=f"response-{index}", model="fake-model-snapshot", status="completed", output=output,
                               output_text=reply.get("answer", ""),
                               usage=SimpleNamespace(input_tokens=100, output_tokens=20, total_tokens=120))


def test_opted_in_real_mode_uses_fake_sdk_but_actual_agent_and_only_fixed_ptv(tmp_path, monkeypatch):
    client = FakeOpenAI()
    creations, loads = [], []
    monkeypatch.setattr(multiturn, "load_dotenv", lambda *args, **kwargs: loads.append(True))
    monkeypatch.setattr(multiturn, "OpenAI", lambda **kwargs: creations.append(kwargs) or client)
    monkeypatch.setenv("OPENAI_API_KEY", client.api_key)
    monkeypatch.setenv("OPENAI_MODEL", "fake-model-alias")
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", "fake-model-alias")
    assert multiturn.main(["--suite", "destination", "--all", "--real-llm", "--model", "fake-model-alias", "--results-dir", str(tmp_path)]) == 0
    root, summary, results = saved(tmp_path)
    assert client.closed and len(creations) == len(loads) == 1
    assert summary["mode"] == "real-llm" and summary["scenarios_passed"] == 6
    assert summary["configuration"]["model_requested"] == "fake-model-alias"
    assert summary["configuration"]["models_returned"] == ["fake-model-snapshot"]
    assert len(client.requests) == summary["token_usage_reporting"]["model_requests"] == 42
    assert summary["total_token_usage"]["total_tokens"] == 5040
    assert len(summary["configuration"]["instructions_sha256"]) == 64
    assert summary["fixture_misses"] == summary["turns_with_errors"] == 0
    assert all(turn["question"] == turn["question_sent"] for result in results.values() for turn in result["turns"])
    assert client.api_key not in "".join(path.read_text(encoding="utf-8") for path in root.rglob("*.json"))


def test_fixture_miss_fails_closed_and_other_scenarios_continue(tmp_path):
    def client_factory(scenario, turn):
        messages = deepcopy(SCRIPTS[scenario][turn])
        if scenario == "single_turn_destination":
            messages[0]["arguments"]["query"] = "Unexpected request"
        return multiturn.ScriptedClient(messages)

    summary = run(tmp_path, client_factory=client_factory, model="fake")
    assert summary["scenarios_attempted"] == 6 and summary["scenarios_passed"] == 5
    assert summary["turns_with_errors"] == summary["fixture_misses"] == 1
    failure = saved(tmp_path)[2]["single_turn_destination"]["turns"][0]
    assert failure["error"]["code"] == "fixture_miss"
    assert failure["fixture_coverage"]["match_counts"] == [0] * 6


@pytest.mark.parametrize("variant", ["reverse_search_order", "trimmed_query"])
def test_declared_search_alternatives_preserve_station_roles_and_validated_arguments(tmp_path, variant):
    messages = deepcopy(SCRIPTS["single_turn_destination"]["1"])
    if variant == "reverse_search_order":
        messages[0], messages[1] = messages[1], messages[0]
    else:
        messages[0]["arguments"]["query"] = " Richmond "
    summary = run(tmp_path, scenario_id="single_turn_destination",
                  client_factory=lambda scenario, turn: multiturn.ScriptedClient(messages), model="fake")
    assert summary["scenarios_passed"] == 1 and summary["fixture_misses"] == 0


def test_fixture_times_ids_delays_and_pattern_evidence_independently_match_golden_labels():
    assert DATASET["dataset_version"] == "0.1.0" and len(SCENARIOS) == 6
    fixture_runs = {}
    for scenario in SCENARIOS.values():
        for spec in scenario["turns"]:
            path = DATASET_PATH.parent / spec["fixture"]
            data = json.loads(path.read_text(encoding="utf-8"))
            transport = FixtureTransport(data)  # Request definitions, timestamps and uniqueness validate offline.
            assert transport.as_of_utc == datetime.fromisoformat(spec["as_of_utc"])
            entries = data["responses"]
            board = next(entry for entry in entries if "/departures/" in entry["request"]["path"])
            source = board["response"]["body"]["departures"]
            by_run = {row["run_ref"]: row for row in source}
            assert len(by_run) == len(source)
            for expected in spec["expected_facts"]["departures"]:
                row = by_run[expected["run_ref"]]
                scheduled = datetime.fromisoformat(row["scheduled_departure_utc"])
                estimated = datetime.fromisoformat(row["estimated_departure_utc"]) if row["estimated_departure_utc"] else None
                seconds = (estimated - scheduled).total_seconds() if estimated is not None else None
                status = "unknown" if seconds is None else "late" if seconds > 0 else "early" if seconds < 0 else "matches_schedule"
                assert seconds == expected["delay_seconds"] and status == expected["delay_status"]
                assert (estimated or scheduled) > transport.as_of_utc
                assert row["stop_id"] == spec["destination_expectations"]["origin"]["stop_id"]
            for golden in spec["destination_expectations"]["candidate_outcomes"]:
                row = by_run[golden["run_ref"]]
                pattern = next(entry for entry in entries if "/pattern/run/" + row["run_ref"] + "/" in entry["request"]["path"])
                assert datetime.fromisoformat(pattern["request"]["query"]["date_utc"]) == datetime.fromisoformat(row["scheduled_departure_utc"])
                if pattern["response"]["status_code"] == 503:
                    assert golden["status"] == "unknown"
                    continue
                body = pattern["response"]["body"]
                stops = sorted(body["departures"], key=lambda stop: stop["departure_sequence"])
                origin = next(stop for stop in stops if stop["stop_id"] == row["stop_id"])
                assert origin["scheduled_departure_utc"] == datetime.fromisoformat(row["scheduled_departure_utc"]).isoformat()
                destination_id = spec["destination_expectations"]["destination"]["stop_id"]
                served = any(stop["stop_id"] == destination_id and stop["departure_sequence"] > origin["departure_sequence"] for stop in stops)
                assert golden["status"] == ("served" if served else "not_served")
                assert body["runs"][row["run_ref"]]["final_stop_id"] == stops[-1]["stop_id"]
                assert set(body["stops"]) == {str(stop["stop_id"]) for stop in stops}
                assert all(stop["run_ref"] == row["run_ref"] and stop["route_id"] == row["route_id"] for stop in stops)
            fixture_runs[path] = set(by_run)
    # Reusing an initial snapshot across isolated scenarios is intentional; changed snapshots never reuse runs.
    values = list(fixture_runs.values())
    assert all(not (first & second) for index, first in enumerate(values) for second in values[index + 1:])


@pytest.mark.parametrize("mutation", ["origin", "destination", "limit", "executed_arguments", "validation", "old_board",
                                      "old_clock", "no_patterns", "context", "unknown_as_nonmatch", "unknown_returned"])
def test_checks_reject_tool_context_provenance_freshness_and_uncertainty_regressions(suite, mutation):
    results = suite[2]
    scenario_id = "partial_destination_verification" if mutation.startswith("unknown") else "change_origin_retain_destination"
    result = deepcopy(results[scenario_id])
    turn = result["turns"][-1]
    trace = turn["execution_trace"]["tool_calls"]
    if mutation in {"origin", "destination", "limit"}:
        field = "limit" if mutation == "limit" else mutation + "_stop_id"
        turn["requested_tool_calls"][-1]["arguments"][field] = 999
    elif mutation == "executed_arguments":
        trace[-1]["arguments"]["limit"] = 2
    elif mutation == "validation":
        trace[1]["result"]["stations"][0]["stop_id"] = 999
    elif mutation == "old_board":
        trace[-1]["result"]["board"] = deepcopy(result["turns"][0]["execution_trace"]["tool_calls"][-1]["result"]["board"])
    elif mutation == "old_clock":
        trace[-1]["result"]["checked_at_utc"] = result["turns"][0]["as_of_utc"]
    elif mutation == "no_patterns":
        turn["fixture_coverage"]["match_counts"][3:] = [0, 0, 0]
    elif mutation == "context":
        turn["preferences_sent"]["destination_name"] = "Glen Waverley"
    elif mutation == "unknown_as_nonmatch":
        trace[-1]["result"]["search_metadata"].update(unknown_verifications=0, confirmed_non_matches=2)
    else:
        trace[-1]["result"]["board"]["departures"][0]["departure"]["run_ref"] = "dest-eval-P0-U"
    assert score_scenario(SCENARIOS[scenario_id], result, check_answers=True)["orchestration_passed"] is False


COUNT_SPEC = SCENARIOS["destination_count_followup"]["turns"][1]
COUNT_ANSWER = SCRIPTS["destination_count_followup"]["2"][-1]["answer"]


@pytest.mark.parametrize("answer", [COUNT_ANSWER,
    COUNT_ANSWER.replace("No real-time estimate available", "Unavailable"),
    "From Richmond to Blackburn:\n1. **Ringwood** — Estimated 10:00 AEDT (scheduled 09:59 AEDT), platform 8.\n2. **Ringwood** — Scheduled 10:04 AEDT; real-time estimate unavailable; platform 11.",
    "From Richmond to Blackburn:\n- Ringwood: estimated 2026-11-28 10:00:00 AEDT (scheduled 2026-11-28 09:59:00 AEDT), platform 8.\n- Ringwood: scheduled 2026-11-28 10:04:00 AEDT, platform 11; no real-time estimate available.",
    COUNT_ANSWER.replace("Ringwood", "Blackburn")])
def test_repeated_terminus_services_are_verified_in_multiple_formats_without_swapping_facts(answer):
    assert check_answer(COUNT_SPEC, answer)["status"] == "verified"


@pytest.mark.parametrize("mutation", ["wrong_time", "wrong_platform", "swapped_platforms", "missing", "invented",
                                      "stale", "invented_estimate", "swapped_estimate", "estimate_claimed_unavailable", "wrong_date"])
def test_wrong_answers_fail_independently_of_successful_tools(mutation):
    answer = COUNT_ANSWER
    if mutation == "wrong_time":
        answer = answer.replace("10:00 AEDT", "10:01 AEDT")
    elif mutation == "wrong_platform":
        answer = answer.replace("| 8 |", "| 9 |")
    elif mutation == "swapped_platforms":
        answer = answer.replace("| 8 |", "| SWAP |").replace("| 11 |", "| 8 |").replace("SWAP", "11")
    elif mutation == "missing":
        answer = "\n".join(line for line in answer.splitlines() if "No real-time estimate" not in line)
    elif mutation == "invented":
        answer += "\n- Ringwood: estimated 10:09 AEDT (scheduled 10:08 AEDT), platform 5."
    elif mutation == "stale":
        answer = SCRIPTS["destination_count_followup"]["1"][-1]["answer"]
    elif mutation == "invented_estimate":
        answer = answer.replace("No real-time estimate available", "10:04 AEDT")
    elif mutation == "swapped_estimate":
        answer = answer.replace("No real-time estimate available", "10:00 AEDT").replace("| 10:00 AEDT | 09:59", "| No real-time estimate available | 09:59")
    elif mutation == "estimate_claimed_unavailable":
        answer = answer.replace("| 10:00 AEDT |", "| Unavailable |")
    else:
        answer = "From Richmond to Blackburn:\n- Ringwood: estimated 2026-11-29 10:00 AEDT (scheduled 2026-11-28 09:59 AEDT), platform 8.\n- Ringwood: scheduled 10:04 AEDT, platform 11; no real-time estimate available."
    assert check_answer(COUNT_SPEC, answer)["status"] == "factual_mismatch"


def test_unrecognized_format_is_reviewable_and_never_equated_with_verification():
    checked = check_answer(COUNT_SPEC, "From Richmond to Blackburn: a Ringwood train at ten, then another shortly afterwards.")
    assert checked["status"] == "unrecognized_format" and not checked["passed"]
    assert checked["manual_review_required"] is True


@pytest.mark.parametrize("claim", ["This is guaranteed to be the globally next matching train.",
                                   "The unknown candidate does not serve Blackburn."])
def test_partial_answer_explicit_unsupported_assertions_are_factual_mismatches(claim):
    spec = SCENARIOS["partial_destination_verification"]["turns"][0]
    answer = SCRIPTS["partial_destination_verification"]["1"][-1]["answer"]
    assert check_answer(spec, answer)["status"] == "verified"
    assert check_answer(spec, answer + " " + claim)["status"] == "factual_mismatch"


def test_partial_answer_missing_or_unrecognized_caveat_needs_manual_review():
    spec = SCENARIOS["partial_destination_verification"]["turns"][0]
    answer = SCRIPTS["partial_destination_verification"]["1"][-1]["answer"].split("\nAn earlier")[0]
    assert check_answer(spec, answer)["status"] == "unrecognized_format"


def test_successful_orchestration_does_not_make_stale_final_answer_pass(suite):
    result = deepcopy(suite[2]["destination_count_followup"])
    result["turns"][1]["final_answer"] = result["turns"][0]["final_answer"]
    checks = score_scenario(SCENARIOS["destination_count_followup"], result, check_answers=True)
    assert checks["orchestration_passed"] is True and checks["passed"] is False
    assert checks["turns"][1]["answer_checks"]["status"] == "factual_mismatch"


def test_saved_destination_run_can_be_rescored_offline_without_rewriting_answers_or_labels(suite):
    root, _, results = suite
    originals = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    output, summary = rescore_run(root, dataset_path=DATASET_PATH)
    assert summary["scenarios_passed"] == 6 and summary["turns_answer_checks_passed"] == 11
    assert summary["answer_status_counts"] == {"verified": 11, "factual_mismatch": 0, "unrecognized_format": 0}
    assert output.is_relative_to(root / "rescores")
    assert all(path.read_bytes() == content for path, content in originals.items())
