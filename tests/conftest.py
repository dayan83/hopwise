"""Keep operational records from offline tests in temporary storage."""

import pytest


@pytest.fixture(autouse=True)
def isolated_usage_log(monkeypatch, tmp_path):
    monkeypatch.setenv("HOPWISE_USAGE_LOG_PATH", str(tmp_path / "usage.jsonl"))
    monkeypatch.delenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", raising=False)
