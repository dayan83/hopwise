"""Versioned performance expectations; historical facts/answer contracts stay frozen."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path


CONTRACT_PATH = Path(__file__).with_name("destination_execution_v0_2.json")


def _matches_source_hashes(path, *expected):
    """Bind every digest to the same source, allowing only LF/CRLF conversion.

    The frozen contract was hashed from a CRLF checkout. Keep those pins and
    raw saved-run hashes intact; Git may check out the same source with LF.
    Do not parse/reserialize JSON or normalize any other bytes.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    lf = raw.replace(b"\r\n", b"\n")
    hashes = {sha256(content).hexdigest() for content in (raw, lf, lf.replace(b"\n", b"\r\n"))}
    return all(isinstance(digest, str) and digest in hashes for digest in expected)


def execution_spec(spec, record):
    """Apply exact independent HTTP/counter expectations to prefix-v1 runs only.

    Old records without this algorithm marker keep every original expectation.
    Overrides cannot change answer facts, selected identities, budgets, state or
    tool arguments. Changed fixtures fail integrity checks, rather than acquiring
    permissive coverage rules for arbitrary unused requests.
    """
    calls = record.get("execution_trace", {}).get("tool_calls", [])
    destination = [call for call in calls if call.get("tool_name") == "get_departures_to_destination"]
    if (len(destination) != 1 or destination[0].get("result", {}).get("search_metadata", {}).get("algorithm_version")
            != "chronological_prefix_v1"):
        return spec, None
    data = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    item = data["fixtures"].get(spec.get("fixture"))
    if item is None:
        return spec, None
    integrity = (_matches_source_hashes(CONTRACT_PATH.with_name("destination_dataset.json"),
                                       data["base_dataset_sha256"])
                 and _matches_source_hashes(CONTRACT_PATH.parent / spec["fixture"],
                                            item["fixture_sha256"], record.get("fixture_sha256"))
                 and (destination[0].get("arguments") or {}).get("limit") == item["limit"])
    evidence = {"profile": data["profile"], "sha256": sha256(CONTRACT_PATH.read_bytes()).hexdigest(),
                "integrity": integrity}
    if not integrity:
        return spec, evidence
    expected = deepcopy(spec)
    expected["expected_http_counts"] = item["expected_http_counts"]
    # Only execution-cost/outcome counters have a versioned replacement.
    expected["expected_facts"]["search_metadata"].update(item["search_metadata"])
    return expected, evidence
