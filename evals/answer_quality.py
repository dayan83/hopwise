"""Small scripted passenger-answer regression suite; no live API entry point."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from unittest.mock import patch
from uuid import uuid4

import agent
from agent_trace import AgentTrace
from benchmarks.destination import fixture_for
from conversation import ConversationState
from evals.destination_checks import _positive_assertion
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
from evals.multiturn_answer_checks import check_answer


DATASET = Path(__file__).with_name("answer_quality_dataset.json")
SCRIPTS = Path(__file__).with_name("answer_quality_scripts.json")
RESULTS = DATASET.parent / "results/answer_quality"


def build_fixture(case, dataset):
    """Build fixed PTV responses from versioned synthetic inputs, not goldens."""
    fixture = fixture_for(case["fixture_input"], datetime.fromisoformat(dataset["reference_time_utc"]))
    body = fixture["responses"][0]["response"]["body"]
    ids = case["fixture_input"].get("associated_ids", [])
    available = list(dict.fromkeys(ids + case["fixture_input"].get("contextual_ids", [])))
    body["disruptions"] = {str(key): deepcopy(dataset["notices"][str(key)]) for key in available}
    for row in body["departures"]:
        row["disruption_ids"] = list(ids)
    destination = case["mode"] == "destination"
    if not destination:
        fixture["responses"] = fixture["responses"][:1]
        fixture["responses"][0]["request"]["query"]["max_results"] = str(case["limit"])
    stations = [("Richmond", 1162)] + ([("Blackburn", 9002)] if destination else [])
    fixture["responses"][:0] = [{"request": {"method": "GET", "path": f"/v3/search/{name}", "query": {
        "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
        "response": {"status_code": 200, "body": {"stops": [{"stop_id": stop_id, "stop_name": name,
            "stop_suburb": name, "route_type": 0}]}}} for name, stop_id in stations]
    return fixture


def assess_answer(case, answer):
    """Narrow checks only; never assign subjective factual/grounding scores."""
    factual = check_answer(case["answer_spec"], answer)
    requirements = case["answer_requirements"]
    checks = []
    def add(name, passed):
        checks.append({"id": name, "passed": bool(passed)})
    for index, pattern in enumerate(requirements.get("required_patterns", [])):
        add(f"required_content.{index}", re.search(pattern, answer, re.I | re.S) is not None)
    for index, pattern in enumerate(requirements.get("omitted_topics", [])):
        add(f"default_notice_relevance.{index}", re.search(pattern, answer, re.I) is None)
    for index, pattern in enumerate(requirements.get("prohibited_assertions", [])):
        add(f"unsupported_claim.{index}", not _positive_assertion(pattern, answer))
    add("no_unsupported_arrival", not _positive_assertion(r"\barriv(?:es?|ing)\s+at\s+\d", answer))
    add("no_unsupported_all_clear", not _positive_assertion(
        r"\b(?:no disruptions? (?:affect|on)|all trains (?:are running|run) normally|no service impacts?)\b", answer))
    # The historical recognizer deliberately skips unknown-platform comparisons.
    # Add an opt-in safeguard here; do not change historical scoring semantics.
    if all(row.get("platform_number") is None for row in case["answer_spec"]["expected_facts"]["departures"]):
        add("no_invented_platform", re.search(
            r"\bplatform\s*[:#]?\s*(?!(?:n/?a|tba|tbc|unknown|unavailable)\b)(?:\d|[A-Z]\b)", answer, re.I) is None)
    words = len(answer.split())
    add("word_budget", words <= requirements["max_words"])
    return {"automated_passed": factual["passed"] and all(item["passed"] for item in checks),
        "factual_checks": factual, "presentation_checks": checks, "word_count": words,
        "scope": "Narrow source-fact, explicit-claim, topic and length checks; keyword matches do not prove complete grounding or relevance.",
        "manual_review": {"factual_accuracy": None, "grounding": None, "response_relevance": None,
                          "conciseness": None, "reviewer_notes": ""}}


class CapturingScript(ScriptedClient):
    def __init__(self, replies):
        super().__init__(replies)
        self.inputs = []

    def create(self, **kwargs):
        self.inputs.append(deepcopy(kwargs["input"]))
        return super().create(**kwargs)


def run_case(case, dataset, script):
    fixture = build_fixture(case, dataset)
    transport, trace = FixtureTransport(fixture), AgentTrace()
    client = CapturingScript([*script["calls"], {"answer": script["answer"]}])
    # Each case has its own state/transport; pin only this offline execution's
    # server policy, and restore the caller's environment on exit.
    with patch.dict("os.environ", {"HOPWISE_DESTINATION_PATTERN_POLICY": "fixed10",
                                  "HOPWISE_DESTINATION_EXTENSION_SECONDS": "5"}), transport.reference_time():
        final = agent.answer_question(case["question"], client=client, model="scripted-offline",
            ptv_config=transport.config, ptv_transport=transport, trace=trace, conversation=ConversationState())
    transport.assert_all_used()
    outputs = [json.loads(item["output"]) for item in client.inputs[-1]
               if isinstance(item, dict) and item.get("type") == "function_call_output"]
    tool = outputs[-1]
    selection = tool["board"]["passenger_notice_selection"]
    actual_selection = {group: {str(row["disruption_id"]): row["category"] for row in selection[group]}
                        for group in ("main", "on_request")}
    actual = [{"name": call["tool_name"], "arguments": call["arguments"]} for call in trace.tool_calls]
    source_checks = [{"id": "departure_count", "passed": len(tool["board"]["departures"])
                     == len(case["answer_spec"]["expected_facts"]["departures"])}]
    for index, (row, golden) in enumerate(zip(tool["board"]["departures"],
            case["answer_spec"]["expected_facts"]["departures"])):
        for field, value in golden.items():
            source_checks.append({"id": f"departure.{index}.{field}",
                "passed": field in row["departure"] and row["departure"][field] == value})
    assessed = assess_answer(case, final)
    passed = (assessed["automated_passed"] and actual == case["expected_calls"]
              and actual_selection == case["expected_selection"] and all(row["passed"] for row in source_checks)
              and selection["all_clear_supported"] is False and transport.miss_count == 0)
    return {"case_id": case["case_id"], "question": case["question"], "answer": final,
        "passed": passed, "tool_calls": actual, "selection": selection, "source_checks": source_checks,
        "answer_checks": assessed, "execution_trace": trace.as_dict(), "fixture_misses": transport.miss_count,
        "fixture_match_counts": list(transport.match_counts),
        "fixture_sha256": sha256(json.dumps(fixture, sort_keys=True).encode()).hexdigest()}


def run_suite(*, results_dir=RESULTS):
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    scripts = json.loads(SCRIPTS.read_text(encoding="utf-8"))
    rows = [run_case(case, dataset, {"calls": scripts["calls"][case["case_id"]],
                                   "answer": scripts["answers"][case["case_id"]]}) for case in dataset["cases"]]
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:12]
    directory = Path(results_dir) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    summary = {"run_id": run_id, "mode": "scripted-offline", "dataset_version": dataset["dataset_version"],
        "dataset_sha256": sha256(DATASET.read_bytes()).hexdigest(), "scripts_sha256": sha256(SCRIPTS.read_bytes()).hexdigest(),
        "agent_instruction_sha256": sha256(agent.INSTRUCTIONS.encode()).hexdigest(),
        "cases_attempted": len(rows), "cases_passed": sum(row["passed"] for row in rows),
        "fixture_misses": sum(row["fixture_misses"] for row in rows), "manual_reviews_completed": 0,
        "results": rows}
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary, directory


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=RESULTS)
    args = parser.parse_args(argv)
    summary, directory = run_suite(results_dir=args.results_dir)
    print(f"Scripted answer quality: {summary['cases_passed']}/{summary['cases_attempted']}; fixture misses: {summary['fixture_misses']}")
    print("Manual semantic review remains required; no real-model quality claim.")
    print("Results: " + str(directory / "summary.json"))
    return 0 if summary["cases_passed"] == summary["cases_attempted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
