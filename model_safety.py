"""Paid-call boundaries, shared by the application and opt-in evaluations."""

from dataclasses import dataclass, field
import os
import re
from threading import Lock
from uuid import uuid4

from openai import OpenAI


class ModelSafetyError(ValueError):
    """Static messages only: never include provider diagnostics or input values."""

    def __init__(self, message, code="configuration_error"):
        super().__init__(message)
        self.code = code


def validate_model(model):
    configured = os.environ.get("HOPWISE_ALLOWED_MODELS", "gpt-6.1-terra")
    allowed = [value.strip() for value in configured.split(",")]
    if not allowed or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", value)
                          or value.startswith("sk-") for value in allowed):
        raise ModelSafetyError("Invalid HOPWISE_ALLOWED_MODELS: use explicit comma-separated model identifiers.")
    if not isinstance(model, str) or not model.strip():
        raise ModelSafetyError("An explicit model identifier is required.")
    if model.strip() not in allowed:
        raise ModelSafetyError("Requested model is not approved by HOPWISE_ALLOWED_MODELS.")
    return model.strip()


def evaluation_limit(value=None):
    value = os.environ.get("HOPWISE_EVAL_MAX_MODEL_REQUESTS", "100") if value is None else str(value)
    if not re.fullmatch(r"[0-9]+", value) or not 1 <= int(value) <= 10000:
        raise ModelSafetyError("HOPWISE_EVAL_MAX_MODEL_REQUESTS / --max-model-requests must be an integer from 1 to 10000.")
    return int(value)


@dataclass
class EvaluationBudget:
    limit: int
    run_id: str = field(default_factory=lambda: uuid4().hex)
    requests: int = 0
    _lock: Lock = field(default_factory=Lock, repr=False)

    def check(self):
        if self.requests >= self.limit:
            raise ModelSafetyError("Evaluation paid-model request limit reached.", "evaluation_request_limit")

    def reserve(self):
        # Failed requests also consume the budget; never retry here.
        with self._lock:
            self.check()
            self.requests += 1


class PaidClient:
    """Wrap an SDK client without changing responses or adding retries."""

    def __init__(self, client, *, budget=None):
        self._client = client
        self.budget = budget
        self.responses = self

    @property
    def api_key(self):
        return getattr(self._client, "api_key", None)

    def check(self, model):
        validate_model(model)
        if self.budget is not None:
            self.budget.check()

    def create(self, **kwargs):
        self.check(kwargs.get("model"))
        if self.budget is not None:
            self.budget.reserve()
        return self._client.responses.create(**kwargs)


def paid_boundary(client):
    """Find the SDK behind the evaluation recording adapters, not fake clients."""
    for _ in range(8):
        if isinstance(client, (PaidClient, OpenAI)):
            return client
        client = getattr(client, "_client", None)
        if client is None:
            break
    return None


def protect_client(client):
    boundary = paid_boundary(client)
    # Explicit wrappers protect fake SDKs in tests too. Injected scripted clients
    # have no paid boundary and never need credentials or model configuration.
    return PaidClient(client) if isinstance(boundary, OpenAI) else client


def authorize_request(client, model):
    boundary = paid_boundary(client)
    if isinstance(boundary, PaidClient):
        boundary.check(model)
    elif boundary is not None:
        validate_model(model)
