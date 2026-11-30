"""Configuration and passenger error behavior, with synthetic credentials only."""

import json
import logging
from pathlib import Path
import re
import socket
import tomllib
from unittest.mock import Mock

import httpx
import httpx2
import pytest
from streamlit import config as streamlit_config
from streamlit.testing.v1 import AppTest

import agent
import app_safety
import ptv
from departure_presentation import service_description
from models import Departure
from safe_logging import report_failure
from streamlit_diagnostics import CAPTURES_KEY, snapshot_json


ROOT = Path(__file__).resolve().parents[1]
PRIVATE = "synthetic-private-key https://ptv.example/v3/test?devid=private-id&signature=private-signature"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", "synthetic-model")
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "0")
    def forbidden(*args, **kwargs):
        pytest.fail("Release checks cannot construct provider clients or use live HTTP")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    # No local .env is inspected; every value below is synthetic.
    monkeypatch.setattr(app_safety, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(ptv, "load_dotenv", lambda *args, **kwargs: None)
    for name, value in {
        "PTV_DEV_ID": "synthetic-developer", "PTV_API_KEY": "synthetic-key",
        "PTV_BASE_URL": "https://ptv.example", "OPENAI_API_KEY": "synthetic-openai-key",
        "OPENAI_MODEL": "synthetic-model",
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("HOPWISE_DESTINATION_PATTERN_POLICY", "HOPWISE_DESTINATION_EXTENSION_SECONDS"):
        monkeypatch.delenv(name, raising=False)


def app():
    return AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()


@pytest.mark.parametrize("url", [
    "http://ptv.example", "http://localhost:8000", "ftp://ptv.example", "not a URL", "",
    "https://ptv.example/v3", "https://ptv.example?signature=private-signature",
    "https://private-key@ptv.example", "https://ptv.example#private-fragment", None,
])
@pytest.mark.parametrize("from_env", [False, True])
def test_insecure_or_invalid_origin_is_rejected_without_echo(monkeypatch, url, from_env):
    if from_env:
        monkeypatch.setenv("PTV_BASE_URL", url or "")
    with pytest.raises(ValueError) as caught:
        ptv.PTVConfig.from_env() if from_env else ptv.PTVConfig("synthetic-id", "synthetic-key", url)
    assert "PTV_BASE_URL" in str(caught.value)
    assert not any(private in str(caught.value) for private in
                   ("private-signature", "private-key", "private-fragment", "ptv.example", "synthetic-key"))


@pytest.mark.parametrize("url", ["https://ptv.example", "https://ptv.example/", "https://ptv.example:8443"])
def test_https_origin_and_existing_environment_interface_work(monkeypatch, url):
    monkeypatch.setenv("PTV_BASE_URL", url)
    config = ptv.PTVConfig.from_env()
    assert config.base_url == url
    assert config.api_key == "synthetic-key" and config.dev_id == "synthetic-developer"
    assert "synthetic-key" not in repr(config) and "synthetic-developer" not in repr(config)
    assert app_safety.validate_startup() is None  # No client construction or HTTP.


@pytest.mark.parametrize("name", ["PTV_DEV_ID", "PTV_API_KEY", "PTV_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL"])
def test_missing_startup_configuration_is_safe_and_does_not_call_agent(monkeypatch, name, caplog):
    monkeypatch.delenv(name)
    answer = Mock()
    monkeypatch.setattr(agent, "answer_question_from_env", answer)
    application = app()
    assert not application.exception and not application.chat_input
    assert "temporarily unavailable" in application.error[0].value
    assert "Reference:" in application.error[0].value
    assert name not in application.error[0].value
    assert "category=startup_configuration_error" in caplog.text
    assert "synthetic-key" not in caplog.text and "synthetic-openai-key" not in caplog.text
    assert len(application.main.caption) == 1  # Disclosure remains visible on failure.
    answer.assert_not_called()


def test_bad_policy_is_not_echoed_to_passengers_or_logs(monkeypatch, caplog):
    monkeypatch.setenv("HOPWISE_DESTINATION_PATTERN_POLICY", PRIVATE)
    application = app()
    assert not application.exception and not application.chat_input
    assert PRIVATE not in caplog.text + application.error[0].value
    assert "temporarily unavailable" in application.error[0].value


def test_missing_runtime_asset_fails_startup_safely(monkeypatch, tmp_path):
    monkeypatch.setattr(app_safety, "__file__", str(tmp_path / "app_safety.py"))
    application = app()
    assert not application.exception and not application.chat_input
    assert "temporarily unavailable" in application.error[0].value
    assert str(tmp_path) not in application.error[0].value


@pytest.mark.parametrize("capture", [False, True])
@pytest.mark.parametrize("error_type", [RuntimeError, KeyError, OSError])
def test_unexpected_agent_failure_is_safe_diagnosable_and_not_replayed(monkeypatch, caplog, capture, error_type):
    if capture:
        monkeypatch.setenv("HOPWISE_SHOW_DEV_DIAGNOSTICS", "true")
    error = error_type(PRIVATE)
    answer = Mock(side_effect=[error, "Recovered answer"])
    monkeypatch.setattr(agent, "answer_question_from_env", answer)
    application = app()
    if capture:
        application.checkbox(key="capture_agent_diagnostics").check().run()
    application.chat_input[0].set_value("Next trains from Richmond?").run()
    assert not application.exception and not application.tabs
    message = application.chat_message[1].error[0].value
    assert "couldn't retrieve train information" in message
    reference = re.search(r"Reference: ([0-9a-f]{32})", message).group(1)
    assert f"reference={reference}" in caplog.text
    assert "category=unexpected_error" in caplog.text
    assert f"exception_type={error_type.__name__}" in caplog.text and "location=" in caplog.text
    for private in (PRIVATE, "synthetic-private-key", "private-signature", "signature=", "https://ptv.example"):
        assert private not in message + caplog.text
    captures = application.session_state[CAPTURES_KEY]
    assert len(captures) == int(capture)
    if capture:
        assert captures[0]["error_category"] == captures[0]["trace"]["error_code"] == "unexpected_error"
        assert PRIVATE not in snapshot_json(captures[0])
    application.run()
    assert answer.call_count == 1
    application.chat_input[0].set_value("Try again").run()
    assert answer.call_count == 2 and not application.exception
    assert application.session_state["chat_messages"][-1]["content"] == "Recovered answer"
    assert ("trace" in answer.call_args.kwargs) is capture


def test_unexpected_rendering_error_uses_outer_safe_boundary(monkeypatch, caplog):
    monkeypatch.setattr(agent, "answer_question_from_env", Mock(return_value="Answer"))
    application = app()
    application.session_state["chat_messages"] = [{"role": "assistant"}]
    application.run()
    assert not application.exception
    assert "Something went wrong" in application.error[0].value
    assert "category=unexpected_error" in caplog.text


def test_failure_logger_keeps_source_location_but_not_exception_details(caplog):
    try:
        raise RuntimeError(PRIVATE)
    except RuntimeError as error:
        reference = report_failure("unexpected_error", error)
    assert reference in caplog.text and "test_release_safety.py:" in caplog.text
    assert "RuntimeError" in caplog.text
    assert PRIVATE not in caplog.text and "private-signature" not in caplog.text
    assert all(record.exc_info is None and record.stack_info is None for record in caplog.records)


def test_footer_attribution_disclosure_and_no_requests(monkeypatch):
    answer = Mock()
    monkeypatch.setattr(agent, "answer_question_from_env", answer)
    application = app()
    footer = application.main.caption[-1].value
    assert "Source: Licensed from Public Transport Victoria" in footer
    assert "Creative Commons Attribution 4.0 International Licence" in footer
    assert "https://creativecommons.org/licenses/by/4.0/" in footer
    assert "independent project, not endorsed by Transport Victoria" in footer
    assert "Train information may change" in footer and "Questions are processed using OpenAI" in footer
    assert "no data" not in footer.lower() and "accurate" not in footer.lower()
    application.run()
    answer.assert_not_called()


def test_streamlit_hides_exception_details_and_config_has_no_secrets():
    config = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config == {"client": {"showErrorDetails": "none"}}
    assert streamlit_config.get_option("client.showErrorDetails") == "none"


def test_required_asset_is_readable_independently_of_working_directory(monkeypatch, tmp_path):
    asset = ROOT / "data" / "city_direction_reference.json"
    data = json.loads(asset.read_text(encoding="utf-8"))
    assert data["version"] and data["city_stations"] and data["out_of_scope_stations"]
    assert len(data["city_stations"]) == len(set(data["city_stations"]))
    monkeypatch.chdir(tmp_path)
    assert service_description(Departure(destination_name="Belgrave"))["service_label"] == "Belgrave service"
    assert app_safety.validate_startup() is None
