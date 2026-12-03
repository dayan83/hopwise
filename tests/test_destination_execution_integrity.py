"""Execution pins must survive Git EOL conversion without accepting changed facts."""

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from evals import destination_execution


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    source = destination_execution.CONTRACT_PATH.parent
    contract = source / "destination_execution_v0_2.json"
    dataset = source / "destination_dataset.json"
    spec = json.loads(dataset.read_text(encoding="utf-8"))["scenarios"][0]["turns"][0]
    fixture = source / spec["fixture"]
    originals = {"contract": contract.read_bytes().replace(b"\r\n", b"\n"),
                 "dataset": dataset.read_bytes().replace(b"\r\n", b"\n"),
                 "fixture": fixture.read_bytes().replace(b"\r\n", b"\n")}
    paths = {"contract": tmp_path / contract.name, "dataset": tmp_path / dataset.name,
             "fixture": tmp_path / spec["fixture"]}
    paths["fixture"].parent.mkdir()
    for name, path in paths.items():
        path.write_bytes(originals[name])
    monkeypatch.setattr(destination_execution, "CONTRACT_PATH", paths["contract"])
    record = {"fixture_sha256": sha256(originals["fixture"]).hexdigest(), "execution_trace": {"tool_calls": [{
        "tool_name": "get_departures_to_destination", "arguments": {"limit": 1},
        "result": {"search_metadata": {"algorithm_version": "chronological_prefix_v1"}},
    }]}}
    return spec, record, paths, originals


@pytest.mark.parametrize("dataset_eol", [b"\n", b"\r\n"], ids=["dataset-LF", "dataset-CRLF"])
@pytest.mark.parametrize("fixture_eol", [b"\n", b"\r\n"], ids=["fixture-LF", "fixture-CRLF"])
@pytest.mark.parametrize("record_eol", [b"\n", b"\r\n"], ids=["record-LF", "record-CRLF"])
def test_frozen_pins_accept_only_equivalent_checkout_line_endings(bundle, dataset_eol, fixture_eol, record_eol):
    spec, record, paths, originals = bundle
    paths["dataset"].write_bytes(originals["dataset"].replace(b"\n", dataset_eol))
    paths["fixture"].write_bytes(originals["fixture"].replace(b"\n", fixture_eol))
    record["fixture_sha256"] = sha256(originals["fixture"].replace(b"\n", record_eol)).hexdigest()
    before = deepcopy(spec)
    source_bytes = {name: path.read_bytes() for name, path in paths.items()}

    adjusted, evidence = destination_execution.execution_spec(spec, record)

    assert evidence["integrity"] is True and evidence["profile"] == "chronological_prefix_v1"
    assert evidence["sha256"] == sha256(paths["contract"].read_bytes()).hexdigest()
    assert spec == before
    assert adjusted["expected_http_counts"] == [1, 1, 1, 1, 0, 0]
    assert adjusted["expected_facts"]["search_metadata"]["pattern_requests"] == 1
    restored = deepcopy(adjusted)
    restored["expected_http_counts"] = before["expected_http_counts"]
    restored["expected_facts"]["search_metadata"] = before["expected_facts"]["search_metadata"]
    assert restored == before  # All facts, station roles, budgets and tool arguments stay pinned.
    assert all(path.read_bytes() == source_bytes[name] for name, path in paths.items())


@pytest.mark.parametrize("mutation", ["dataset_fact", "fixture_fact", "dataset_whitespace", "fixture_whitespace",
                                      "record_hash", "missing_record_hash", "malformed_record_hash",
                                      "wrong_limit", "missing_dataset", "missing_fixture"])
def test_changed_or_missing_execution_evidence_still_fails_closed(bundle, mutation):
    spec, record, paths, originals = bundle
    if mutation in {"dataset_fact", "fixture_fact"}:
        name = mutation.split("_")[0]
        changed = originals[name].replace(b"Richmond", b"Other Station", 1)
        assert changed != originals[name]
        paths[name].write_bytes(changed)
        if name == "fixture":
            # Even a self-consistent recorded hash cannot authorize changed fixture facts.
            record["fixture_sha256"] = sha256(changed).hexdigest()
    elif mutation.endswith("_whitespace"):
        name = mutation.split("_")[0]
        changed = originals[name] + b" "
        paths[name].write_bytes(changed)
        if name == "fixture":
            record["fixture_sha256"] = sha256(changed).hexdigest()
    elif mutation == "record_hash":
        record["fixture_sha256"] = "0" * 64
    elif mutation == "missing_record_hash":
        record.pop("fixture_sha256")
    elif mutation == "malformed_record_hash":
        record["fixture_sha256"] = []
    elif mutation == "wrong_limit":
        record["execution_trace"]["tool_calls"][0]["arguments"]["limit"] = 2
    else:
        paths[mutation.removeprefix("missing_")].unlink()

    adjusted, evidence = destination_execution.execution_spec(spec, record)

    assert evidence["integrity"] is False
    assert adjusted is spec  # No relaxed execution expectations on failed integrity.


def test_json_escape_changes_are_not_treated_as_line_endings(tmp_path):
    path = tmp_path / "source.json"
    original = b'{"value": "first\\nsecond"}\n'
    path.write_bytes(original.replace(b"\\n", b"\\r\\n"))
    assert not destination_execution._matches_source_hashes(path, sha256(original).hexdigest())
