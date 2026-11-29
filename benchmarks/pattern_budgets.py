"""Offline request-budget counterfactuals; production defaults remain 20/10."""

import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from benchmarks.destination import ControlledTimer, TimedFixtureTransport, fixture_for, summarize
from destination_service import get_departures_to_destination
from destination_policy import DestinationRequestPolicy


CASES_PATH = Path(__file__).with_name("pattern_budget_cases.json")
RESULTS_DIR = CASES_PATH.parent.parent / "evals/results/pattern_budgets"
RUNTIME_EXPECTATIONS = CASES_PATH.with_name("conditional_budget_expectations.json")
POLICIES = {"fixed_10": 10, "fixed_15": 15, "conditional_10_to_15": None, "fixed_12": 12}


def synthetic_fixture(case, reference):
    """Reuse PTV fixture structures; busy-route variation changes no stop evidence."""
    fixture = fixture_for(case, reference)
    if case.get("busy_routes"):
        board = fixture["responses"][0]["response"]["body"]
        board["routes"] = {}
        for row in board["departures"]:
            identity = int(row["run_ref"].split("-")[-1])
            route, direction = 2101 + identity % 12, 4101 + identity % 2
            row.update(route_id=route, direction_id=direction)
            board["runs"][row["run_ref"]].update(route_id=route, direction_id=direction)
            board["routes"][str(route)] = {"route_id": route, "route_name": f"Synthetic route {route}"}
        for entry in fixture["responses"][1:]:
            body = entry["response"]["body"]
            if "departures" not in body:
                continue
            for row in body["departures"]:
                identity = int(row["run_ref"].split("-")[-1])
                row.update(route_id=2101 + identity % 12, direction_id=4101 + identity % 2)
            for run, details in body["runs"].items():
                details.update(route_id=board["runs"][run]["route_id"], direction_id=board["runs"][run]["direction_id"])
    return fixture


def _execute(case, fixture, reference, budget, *, request_policy=None):
    timer = ControlledTimer()
    transport = TimedFixtureTransport(deepcopy(fixture), timer, case.get("seconds_per_pattern", 0.25))
    result = get_departures_to_destination(1162, 9002, limit=case["requested"], candidate_limit=20,
        max_pattern_requests=budget, config=transport.config, transport=transport,
        clock=lambda: reference + timedelta(seconds=timer.elapsed), timer=timer, request_policy=request_policy)
    record = summarize(case, result)
    record["pattern_order"] = [path.split("/run/")[1].split("/")[0] for path in transport.paths if "/pattern/" in path]
    record["fixture_misses"] = transport.miss_count
    record["http_requests"] = len(transport.paths)
    record["incomplete_pattern_evidence"] = (result.diagnostics.incomplete_pattern_evidence.model_dump()
                                               if result.diagnostics.incomplete_pattern_evidence else None)
    record["lookup_failures"] = result.metadata.pattern_requests - result.metadata.patterns_fetched
    record["incomplete_outcomes"] = sum(row.verification.reason == "incomplete_pattern" for row in result.candidates)
    record["verification_unknown_outcomes"] = sum(
        row.verification.status == "unknown" and row.verification.reason not in {"pattern_request_limit", "prefix_not_checked"}
        for row in result.candidates)
    record["checked_at_utc"] = result.checked_at_utc.isoformat()
    record["pattern_budget"] = result.diagnostics.pattern_budget.model_dump()
    return record


def run_case(case, reference):
    fixture = synthetic_fixture(case, reference)
    fixture_hash = sha256(json.dumps(fixture, sort_keys=True).encode()).hexdigest()
    # Independent runs use the identical immutable HTTP script and elapsed-time clock.
    runs = {f"fixed_{budget}": _execute(case, fixture, reference, budget) for budget in (10, 15, 12)}
    baseline = runs["fixed_10"]
    extend = not baseline["fulfilled"] and baseline["budget_skips"] > 0
    source = "fixed_15" if extend else "fixed_10"
    if extend and (runs[source]["pattern_order"][:len(baseline["pattern_order"])] != baseline["pattern_order"]):
        raise ValueError("Conditional counterfactual requires an identical shared request prefix")
    # This is continuation-equivalent analysis, NOT a production retry implementation.
    # A future implementation must retain its cursor/cache; do not charge 10 + 15.
    runs["conditional_10_to_15"] = deepcopy(runs[source])
    runs["conditional_10_to_15"].update(extended=extend, continuation_source=source,
                                       shared_prefix_verified=True)
    for policy, record in runs.items():
        expected = case["expected"][source if policy == "conditional_10_to_15" else policy]
        record["expected"] = deepcopy(expected)
        record["failed_checks"] = [key for key, value in expected.items() if record.get(key) != value]
        if policy == "conditional_10_to_15" and source != case["conditional_expected_source"]:
            record["failed_checks"].append("conditional_expected_source")
        oracle = case["oracle_upcoming_runs"].get(policy, case["oracle_upcoming_runs"]["default"])
        record["oracle_prefix_matches"] = bool(record["returned"]) and record["returned"] == oracle[:len(record["returned"])]
        record["earliest_match_verified_within_buffer"] = record["oracle_prefix_matches"] and record["prefix_resolved"] is True
        if record["prefix_resolved"] and record["returned"] and not record["oracle_prefix_matches"]:
            record["failed_checks"].append("unsafe_ordering_claim")
        record["passed"] = not record["failed_checks"] and record["fixture_misses"] == 0
        record["qualified_fulfilment"] = record["fulfilled"] and not record["earliest_match_verified_within_buffer"]
        record["uncertainty_remains"] = record["relevant_unknowns"] > 0 or record["source_coverage"] != "complete"
        record["additional_pattern_requests"] = record["pattern_requests"] - baseline["pattern_requests"]
        record["additional_controlled_seconds"] = round(record["elapsed_seconds"] - baseline["elapsed_seconds"], 6)
        record["fixture_sha256"] = fixture_hash
    return {"case_id": case["case_id"], "notes": case["notes"], "policies": {key: runs[key] for key in POLICIES}}


def runtime_comparison(case, reference, historical):
    """Exercise the actual in-flight policy, separately from frozen 19C.8 labels."""
    fixture = synthetic_fixture(case, reference)
    goldens = json.loads(RUNTIME_EXPECTATIONS.read_text(encoding="utf-8"))
    policies = {}
    for mode in ("fixed10", "conditional15"):
        row = _execute(case, fixture, reference, 10, request_policy=DestinationRequestPolicy(mode))
        source = "fixed_10" if mode == "fixed10" else case["conditional_expected_source"]
        expected = deepcopy(case["expected"][source])
        override = goldens["case_overrides"].get(case["case_id"], {}).get(mode, {})
        expected.update(override.get("expected", {}))
        row["expected"] = expected
        row["failed_checks"] = [key for key, value in expected.items() if row.get(key) != value]
        wanted_time_limit = override.get("time_limit_reached", False)
        if row["pattern_budget"]["extension_time_limit_reached"] != wanted_time_limit:
            row["failed_checks"].append("extension_time_limit_reached")
        # Unknown reason counts may change under time limits; identities and
        # every ordinary historical expectation remain exact checks.
        baseline = historical["policies"]["fixed_10"]
        old = historical["policies"]["fixed_10" if mode == "fixed10" else "conditional_10_to_15"]
        row["additional_pattern_requests"] = row["pattern_requests"] - baseline["pattern_requests"]
        row["additional_controlled_seconds"] = row["elapsed_seconds"] - baseline["elapsed_seconds"]
        row["versus_19c8"] = {"same_identities": row["returned"] == old["returned"],
            "pattern_attempt_delta": row["pattern_requests"] - old["pattern_requests"],
            "controlled_seconds_delta": row["elapsed_seconds"] - old["elapsed_seconds"]}
        oracle_mode = override.get("oracle_policy", "fixed_10" if mode == "fixed10" else "conditional_10_to_15")
        oracle = case["oracle_upcoming_runs"].get(oracle_mode, case["oracle_upcoming_runs"]["default"])
        row["oracle_prefix_matches"] = bool(row["returned"]) and row["returned"] == oracle[:len(row["returned"])]
        row["earliest_match_verified_within_buffer"] = row["oracle_prefix_matches"] and row["prefix_resolved"] is True
        if row["returned"] and row["prefix_resolved"] and not row["oracle_prefix_matches"]:
            row["failed_checks"].append("unsafe_ordering_claim")
        row["passed"] = not row["failed_checks"] and row["fixture_misses"] == 0
        policies[mode] = row
    return policies


def run_suite(*, case_id=None, results_dir=RESULTS_DIR):
    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = [case for case in data["cases"] if case_id is None or case["case_id"] == case_id]
    if not cases:
        raise ValueError("Unknown pattern-budget benchmark case")
    results = [run_case(case, datetime.fromisoformat(data["reference_time_utc"])) for case in cases]
    for case, result in zip(cases, results):
        result["runtime_policies"] = runtime_comparison(case, datetime.fromisoformat(data["reference_time_utc"]), result)
    comparison = {}
    for policy in POLICIES:
        rows = [case["policies"][policy] for case in results]
        comparison[policy] = {
            "cases": len(rows), "checks_passed": sum(row["passed"] for row in rows),
            "count_fulfilled": sum(row["fulfilled"] for row in rows),
            "qualified_fulfilment": sum(row["qualified_fulfilment"] for row in rows),
            "earliest_match_verified_within_buffer": sum(row["earliest_match_verified_within_buffer"] for row in rows),
            "returned_services": sum(len(row["returned"]) for row in rows),
            "pattern_attempts": sum(row["pattern_requests"] for row in rows),
            "lookup_failures": sum(row["lookup_failures"] for row in rows),
            "incomplete_outcomes": sum(row["incomplete_outcomes"] for row in rows),
            "controlled_seconds": sum(row["elapsed_seconds"] for row in rows),
            "additional_requests": sum(row["additional_pattern_requests"] for row in rows),
            "additional_controlled_seconds": sum(row["additional_controlled_seconds"] for row in rows),
        }
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:12]
    directory = Path(results_dir) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    summary = {"schema_version": 1, "run_id": run_id, "mode": "offline-synthetic-controlled-time",
        "dataset_version": data["dataset_version"], "dataset_sha256": sha256(CASES_PATH.read_bytes()).hexdigest(),
        "conditional_method": "same-prefix continuation-equivalent counterfactual; no repeated-prefix cost",
        "latency_model": data["latency_model"], "scope": "received synthetic buffer, not all PTV services",
        "cases_attempted": len(results), "cases_passed": sum(all(row["passed"] for row in item["policies"].values()) for item in results),
        "fixture_misses": sum(row["fixture_misses"] for item in results for row in item["policies"].values()),
        "comparison": comparison, "results": results}
    summary["runtime_expectations_sha256"] = sha256(RUNTIME_EXPECTATIONS.read_bytes()).hexdigest()
    summary["runtime_comparison"] = {}
    for mode in ("fixed10", "conditional15"):
        rows = [result["runtime_policies"][mode] for result in results]
        summary["runtime_comparison"][mode] = {
            "cases": len(rows), "checks_passed": sum(row["passed"] for row in rows),
            "count_fulfilled": sum(row["fulfilled"] for row in rows),
            "fulfilled_and_order_verified": sum(row["fulfilled"] and row["earliest_match_verified_within_buffer"] for row in rows),
            "returned_services": sum(len(row["returned"]) for row in rows),
            "pattern_attempts": sum(row["pattern_requests"] for row in rows),
            "extra_requests": sum(row["additional_pattern_requests"] for row in rows),
            "controlled_seconds": sum(row["elapsed_seconds"] for row in rows),
            "time_budget_terminations": sum(row["pattern_budget"]["extension_time_limit_reached"] for row in rows),
            "freshness_exclusions": sum(row["past_excluded"] for row in rows),
            "unresolved_unknowns": sum(row["unknown_count"] + row["outside_unknown_count"] for row in rows),
            "fixture_misses": sum(row["fixture_misses"] for row in rows),
        }
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary, directory


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)
    summary, directory = run_suite(case_id=args.case, results_dir=args.results_dir)
    for policy, row in summary["comparison"].items():
        print(f"{policy}: fulfilled={row['count_fulfilled']}/{row['cases']}; patterns={row['pattern_attempts']}; virtual={row['controlled_seconds']:g}s")
    for policy, row in summary["runtime_comparison"].items():
        print(f"Runtime {policy}: fulfilled={row['count_fulfilled']}/{row['cases']}; patterns={row['pattern_attempts']}; "
              f"virtual={row['controlled_seconds']:g}s; time limits={row['time_budget_terminations']}")
    print(f"Checks: {summary['cases_passed']}/{summary['cases_attempted']}; fixture misses: {summary['fixture_misses']}")
    print("Results: " + str(directory / "summary.json"))
    return 0 if (summary["cases_passed"] == summary["cases_attempted"]
                 and all(row["checks_passed"] == row["cases"] and row["fixture_misses"] == 0
                         for row in summary["runtime_comparison"].values())) else 1


if __name__ == "__main__":
    raise SystemExit(main())
