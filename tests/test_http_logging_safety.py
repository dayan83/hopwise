"""Overlapping synthetic requests; no environment credentials or network access."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import logging
import socket
from threading import Event
import traceback

import httpx
import pytest

from ptv import PTVConfig, PTVRequestError, PTVTimeoutError, _get_json
from safe_logging import install_http_log_safety


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Logging safety tests cannot use live HTTP or credentials")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)


def logger_state(loggers):
    return [(logger.level, logger.disabled, logger.propagate,
             tuple(logger.handlers), tuple(logger.filters)) for logger in loggers]


@pytest.mark.parametrize("outcome", ["success", "status", "timeout", "network", "json"])
def test_overlapping_requests_cannot_restore_unsafe_logging(outcome, caplog):
    first_entered, second_entered, first_finished = Event(), Event(), Event()
    config = PTVConfig("synthetic-dev-id", "synthetic-api-key", "https://ptv.example")
    signatures, errors = [], []

    def handler(request):
        assert logger_state(loggers) == before
        assert logging.getLogRecordFactory() is factory
        assert request.method == "GET" and request.url.path == "/v3/route_types"
        assert request.url.params.get_list("expand") == ["2", "3"]
        assert request.url.params["max_results"] == "3"
        unsigned = request.url.copy_remove_param("signature")
        expected = hmac.new(config.api_key.encode(), unsigned.raw_path, hashlib.sha1).hexdigest().upper()
        assert request.url.params["signature"] == expected
        assert request.url.params["devid"] == config.dev_id
        signatures.append(expected)
        if request.url.params["part"] == "first":
            first_entered.set()
            assert second_entered.wait(5)
            return httpx.Response(200, json={"first": True})
        second_entered.set()
        assert first_finished.wait(5)
        assert logger_state(loggers) == before
        # This child logger did not exist when protection was installed. Its own
        # handler is added later too: ancestor logger filters would miss it.
        child = logging.getLogger("httpcore.synthetic.late_child")
        child.addHandler(caplog.handler)
        try:
            child.warning("request headers=%r url=%s", {"api_key": config.api_key}, request.url)
            try:
                raise RuntimeError(f"{config.api_key} {request.url}")
            except RuntimeError:
                child.exception("transport failure", stack_info=True)
        finally:
            child.removeHandler(caplog.handler)
        if outcome == "status":
            return httpx.Response(503, json={"error": "Unavailable"})
        if outcome == "timeout":
            raise httpx.ReadTimeout(f"{config.api_key} {request.url}", request=request)
        if outcome == "network":
            raise httpx.ConnectError(f"{config.api_key} {request.url}", request=request)
        if outcome == "json":
            return httpx.Response(200, text="not json")
        return httpx.Response(200, json={"second": True})

    transport = httpx.MockTransport(handler)

    def fetch(part):
        try:
            return _get_json("/v3/route_types", config, transport=transport,
                             params={"part": part, "expand": ["2", "3"], "max_results": "3"})
        except PTVRequestError as error:
            errors.append(error)
            return None
        finally:
            if part == "first":
                first_finished.set()

    with caplog.at_level(logging.DEBUG):
        loggers = [logging.getLogger(name) for name in ("", "httpx", "httpcore", "httpcore.connection")]
        before, factory = logger_state(loggers), logging.getLogRecordFactory()
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(fetch, "first")
            assert first_entered.wait(5)
            second = workers.submit(fetch, "second")
            assert first.result(timeout=10) == {"first": True}
            assert second.result(timeout=10) == ({"second": True} if outcome == "success" else None)
        assert logger_state(loggers) == before
        assert logging.getLogRecordFactory() is factory
    assert len(signatures) == 2
    assert len(errors) == (0 if outcome == "success" else 1)
    if outcome == "timeout":
        assert isinstance(errors[0], PTVTimeoutError)
    rendered = caplog.text + "".join("".join(traceback.format_exception(error)) for error in errors)
    for private in (config.api_key, config.dev_id, config.base_url, "signature=", *signatures):
        assert private not in rendered
    for record in caplog.records:
        if record.name.startswith(("httpx", "httpcore")):
            assert record.args == () and record.exc_info is record.exc_text is record.stack_info is None
    if errors:
        assert "PTV request failed category=" in caplog.text
        if outcome == "status":
            assert "http_status=503" in caplog.text


def test_install_is_idempotent_and_unrelated_operational_logs_survive(caplog):
    factory = logging.getLogRecordFactory()
    install_http_log_safety()
    install_http_log_safety()
    assert logging.getLogRecordFactory() is factory
    with caplog.at_level(logging.INFO):
        logging.getLogger("hopwise.health").info("health=%s", "ready")
    assert "health=ready" in caplog.text


def test_existing_record_factory_is_preserved(monkeypatch):
    previous = logging.getLogRecordFactory()

    def custom_factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        record.custom_marker = "preserved"
        return record

    monkeypatch.setattr(logging, "_logRecordFactory", custom_factory)
    install_http_log_safety()
    factory = logging.getLogRecordFactory()
    normal = factory("hopwise.health", logging.INFO, __file__, 1, "health=%s", ("ready",), None)
    private = factory("httpcore.future", logging.INFO, __file__, 1, "signature=private", (), None)
    assert normal.custom_marker == private.custom_marker == "preserved"
    assert normal.getMessage() == "health=ready"
    assert private.getMessage() == "HTTP transport details omitted"
