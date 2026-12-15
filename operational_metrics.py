"""Request-scoped counters only. Never retain prompts, answers or tool payloads."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
from threading import Lock
from time import perf_counter
from uuid import uuid4

import httpx
import openai

from agent_trace import redact_text
from model_safety import authorize_request


LOGGER = logging.getLogger("hopwise.metrics")
if not LOGGER.handlers:
    LOGGER.addHandler(logging.StreamHandler())
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False
CURRENT = ContextVar("hopwise_request_metrics", default=None)
FILE_LOCK = Lock()
DEFAULT_LOG_PATH = Path(__file__).with_name("logs") / "usage.jsonl"
FAILURES = frozenset("""invalid_input missing_configuration configuration_error
    llm_api_error llm_timeout llm_rate_limit ptv_api_error ptv_timeout
    llm_key_spending_limit llm_project_spending_limit llm_credit_exhausted
    llm_insufficient_quota llm_authentication_error llm_permission_error
    llm_connection_error llm_provider_error
    incomplete_response empty_response fresh_data_required tool_round_limit
    multiple_tool_calls invalid_call_id tool_error interrupted conversation_reset
    unexpected_error duplicate_submission request_in_progress evaluation_request_limit""".split())
SDK_ERROR_CLASSES = {kind: kind.__name__ for kind in (
    openai.APIError, openai.APIStatusError, openai.APIResponseValidationError,
    openai.APIConnectionError, openai.APITimeoutError, openai.BadRequestError,
    openai.AuthenticationError, openai.OAuthError, openai.PermissionDeniedError,
    openai.NotFoundError, openai.ConflictError, openai.UnprocessableEntityError,
    openai.RateLimitError, openai.InternalServerError,
)}
PROVIDER_ERROR_CODES = frozenset("""invalid_api_key insufficient_quota model_not_found
    rate_limit_exceeded permission_denied invalid_request_error context_length_exceeded
    unsupported_parameter unsupported_value invalid_value server_error
    billing_hard_limit_reached api_key_spend_limit_exceeded
    project_spend_limit_exceeded credit_balance_exhausted""".split())
_PROVIDER_FAILURES = {
    "rate_limit_exceeded": "llm_rate_limit",
    "api_key_spend_limit_exceeded": "llm_key_spending_limit",
    "project_spend_limit_exceeded": "llm_project_spending_limit",
    "credit_balance_exhausted": "llm_credit_exhausted",
    "insufficient_quota": "llm_insufficient_quota",
    "billing_hard_limit_reached": "llm_insufficient_quota",
    "invalid_api_key": "llm_authentication_error",
    "permission_denied": "llm_permission_error",
}
LLM_UNAVAILABLE_FAILURES = frozenset("""llm_key_spending_limit llm_project_spending_limit
    llm_credit_exhausted llm_insufficient_quota llm_authentication_error
    llm_permission_error""".split())


def _error_field(error, name):
    try:
        return getattr(error, name, None)
    except Exception:
        return None


def llm_failure_category(error):
    """Classify trusted SDK failures using fixed codes, never free-text payloads."""
    kind = type(error)
    if kind not in SDK_ERROR_CLASSES:
        return "llm_api_error"
    if kind is openai.APITimeoutError:
        return "llm_timeout"
    status = _error_field(error, "status_code")
    if kind in (openai.AuthenticationError, openai.OAuthError) or type(status) is int and status == 401:
        return "llm_authentication_error"
    if kind is openai.PermissionDeniedError or type(status) is int and status == 403:
        return "llm_permission_error"
    code = _error_field(error, "code")
    if type(code) is str and code in _PROVIDER_FAILURES:
        return _PROVIDER_FAILURES[code]
    if kind is openai.APIConnectionError:
        return "llm_connection_error"
    if kind is openai.InternalServerError or type(status) is int and 500 <= status <= 599:
        return "llm_provider_error"
    # Keep the legacy status-only rate-limit path. An explicit unknown code must
    # not be assumed transient merely because billing failures also use HTTP 429.
    if type(status) is int and status == 429 and code is None:
        return "llm_rate_limit"
    return "llm_api_error"


def _llm_error(error):
    """Copy only bounded, validated SDK metadata; never inspect bodies or messages."""
    detail = {"exception_class": None, "http_status": None,
              "provider_error_code": None, "provider_request_id": None}
    # Exact SDK types prevent arbitrary subclass names/attributes entering logs.
    name = SDK_ERROR_CLASSES.get(type(error))
    if name is None:
        return detail
    detail["exception_class"] = name
    status = _error_field(error, "status_code")
    if type(status) is int and 100 <= status <= 599:
        detail["http_status"] = status
    code = _error_field(error, "code")
    if type(code) is str and len(code) <= 64 and code in PROVIDER_ERROR_CODES:
        detail["provider_error_code"] = code
    request_id = _error_field(error, "request_id")
    if (type(request_id) is str and len(request_id) <= 128
            and re.fullmatch(r"req_[A-Za-z0-9_-]{1,124}", request_id)
            and "sk-" not in request_id and redact_text(request_id) == request_id):
        detail["provider_request_id"] = request_id
    return detail


def _field(value, name):
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def _model(value):
    if (isinstance(value, str) and len(value) <= 96
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value)
            and redact_text(value) == value):
        return value
    return None


@dataclass
class RequestMetrics:
    request_id: str = field(default_factory=lambda: uuid4().hex)
    timestamp_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    run_id: str | None = None
    started: float = field(default_factory=perf_counter)
    model: str | None = None
    models_returned: list = field(default_factory=list)
    openai_requests: int = 0
    ptv_requests: int = 0
    tool_calls: int = 0
    tool_failures: int = 0
    model_request_seconds: float = 0.0
    ptv_request_seconds: float = 0.0
    failure_category: str | None = None
    llm_error: dict | None = None
    fatal: bool = False
    completed: bool = False
    _usage: list = field(default_factory=list, repr=False)

    def fail(self, category, *, fatal=True):
        category = category if category in FAILURES else "unexpected_error"
        generic = category in {"llm_api_error", "ptv_api_error", "configuration_error"}
        if not (generic and self.failure_category is not None and self.fatal):
            if fatal or self.failure_category is None:
                self.failure_category = category
        self.fatal |= fatal

    def observe_response(self, response):
        model = _model(_field(response, "model"))
        if model and model not in self.models_returned:
            self.models_returned.append(model)
        usage = _field(response, "usage")
        values = {"input_tokens": _field(usage, "input_tokens"),
                  "output_tokens": _field(usage, "output_tokens"),
                  "cached_input_tokens": _field(_field(usage, "input_tokens_details"), "cached_tokens"),
                  "reasoning_tokens": _field(_field(usage, "output_tokens_details"), "reasoning_tokens")}
        values = {key: value if type(value) is int and value >= 0 else None for key, value in values.items()}
        if (values["cached_input_tokens"] is not None and values["input_tokens"] is not None
                and values["cached_input_tokens"] > values["input_tokens"]):
            values["cached_input_tokens"] = None
        if (values["reasoning_tokens"] is not None and values["output_tokens"] is not None
                and values["reasoning_tokens"] > values["output_tokens"]):
            values["reasoning_tokens"] = None
        self._usage.append(values)

    def as_dict(self):
        tokens, coverage = {}, {}
        for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens"):
            values = [row[key] for row in self._usage if row[key] is not None]
            coverage[key] = len(values)
            tokens[key] = sum(values) if len(values) == self.openai_requests else None
        return {"schema_version": 1, "event": "hopwise_question",
                "timestamp_utc": self.timestamp_utc, "run_id": self.run_id,
                "request_id": self.request_id, "elapsed_seconds": round(perf_counter() - self.started, 6),
                "completed": self.completed, "success": self.completed and not self.failure_category,
                "failure_category": self.failure_category, "model": self.model,
                "llm_error": self.llm_error,
                "requested_model": self.model,
                "returned_model": self.models_returned[0] if len(self.models_returned) == 1 else None,
                "models_returned": list(self.models_returned), "openai_requests": self.openai_requests,
                "ptv_requests": self.ptv_requests, "tool_calls": self.tool_calls,
                "tool_failures": self.tool_failures,
                "model_request_seconds": round(self.model_request_seconds, 6),
                "ptv_request_seconds": round(self.ptv_request_seconds, 6),
                **tokens, "usage_response_coverage": coverage,
                "usage_complete": all(count == self.openai_requests for count in coverage.values()),
                "estimated_cost_usd": None, "pricing_version": None}


def mark_failure(category, *, fatal=True):
    if (metrics := CURRENT.get()) is not None:
        metrics.fail(category, fatal=fatal)


@contextmanager
def question_metrics(*, model=None, request_id=None, run_id=None, console=True):
    """Nested entry points share one record; contexts never cross threads/sessions."""
    if (existing := CURRENT.get()) is not None:
        if existing.model is None:
            existing.model = _model(model)
        if isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id):
            existing.run_id = run_id
        yield existing
        return
    metrics = RequestMetrics(model=_model(model))
    if isinstance(run_id, str) and re.fullmatch(r"[0-9a-f]{32}", run_id):
        metrics.run_id = run_id
    if isinstance(request_id, str) and re.fullmatch(r"[0-9a-f]{32}", request_id):
        metrics.request_id = request_id
    token = CURRENT.set(metrics)
    try:
        yield metrics
        metrics.completed = not metrics.fatal
    except BaseException as error:
        if not metrics.fatal:
            metrics.fail("unexpected_error" if isinstance(error, Exception) else "interrupted")
        raise
    finally:
        try:
            line = json.dumps(metrics.as_dict(), allow_nan=False, separators=(",", ":"))
            # Neither a full disk nor a broken console handler may fail a question.
            try:
                if console:
                    LOGGER.info(line)
            except Exception:
                pass
            try:
                path = Path(os.environ.get("HOPWISE_USAGE_LOG_PATH", DEFAULT_LOG_PATH))
                with FILE_LOCK:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("a", encoding="utf-8") as stream:
                        stream.write(line + "\n")
            except (OSError, ValueError):
                pass
        finally:
            CURRENT.reset(token)


def model_request(create, *, client=None, **kwargs):
    authorize_request(client, kwargs.get("model"))
    metrics = CURRENT.get()
    if metrics is None:
        return create(**kwargs)
    metrics.openai_requests += 1
    metrics.model = _model(kwargs.get("model"))
    started = perf_counter()
    try:
        response = create(**kwargs)
    except Exception as error:
        try:
            metrics.llm_error = _llm_error(error)
        except Exception:
            # Diagnostic extraction must never replace the original SDK failure.
            metrics.llm_error = None
        metrics.fail(llm_failure_category(error))
        raise
    else:
        metrics.observe_response(response)
        return response
    finally:
        metrics.model_request_seconds += perf_counter() - started


@contextmanager
def ptv_request():
    metrics = CURRENT.get()
    if metrics is None:
        yield
        return
    metrics.ptv_requests += 1
    started = perf_counter()
    try:
        yield
    except Exception as error:
        metrics.fail("ptv_timeout" if isinstance(error, httpx.TimeoutException) else "ptv_api_error", fatal=False)
        raise
    finally:
        metrics.ptv_request_seconds += perf_counter() - started


def tool_started():
    if (metrics := CURRENT.get()) is not None:
        metrics.tool_calls += 1


def tool_result(result):
    if (metrics := CURRENT.get()) is not None:
        if result.get("ok") is not True:
            metrics.tool_failures += 1
            metrics.fail("tool_error", fatal=False)
