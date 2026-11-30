"""Keep operational records from offline tests in temporary storage."""

import pytest


@pytest.fixture(autouse=True)
def isolated_usage_log(monkeypatch, tmp_path):
    monkeypatch.setenv("HOPWISE_USAGE_LOG_PATH", str(tmp_path / "usage.jsonl"))
    monkeypatch.delenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", raising=False)


@pytest.fixture
def force_fixture_miss(monkeypatch):
    """Keep genuine query-mismatch coverage when passenger limits are server-owned."""
    from copy import deepcopy
    from evals.fixture_transport import FixtureTransport
    original = FixtureTransport.__init__

    def install(scenario_id):
        def mismatched(self, fixture):
            fixture = deepcopy(fixture)
            if fixture["scenario_id"] == scenario_id:
                for entry in fixture["responses"]:
                    if "/departures/" in entry["request"]["path"]:
                        entry["request"]["query"]["max_results"] = "99"
            original(self, fixture)  # Exercise the real matcher; no live fallback.
        monkeypatch.setattr(FixtureTransport, "__init__", mismatched)
    return install
