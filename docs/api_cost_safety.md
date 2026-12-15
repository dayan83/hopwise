# API cost and model safety (20F.1)

These local safeguards reduce accidental use. They do not identify the source
of historical dashboard requests and are not an account-wide spending cap.

## Owner configuration

Keep credentials in local `.env` or host-managed environment variables. The
existing environment takes precedence over `.env` (`override=False`). Restart
Streamlit after changing configuration; an existing process can retain its old
environment. Never commit credentials.

```dotenv
OPENAI_MODEL=gpt-6.1-terra
HOPWISE_ALLOWED_MODELS=gpt-6.1-terra
HOPWISE_EVAL_MAX_MODEL_REQUESTS=100
HOPWISE_USAGE_LOG_PATH=logs/usage.jsonl
```

`OPENAI_API_KEY` is still required for paid operation. The application has no
fallback model. Allowed identifiers are exact and case-sensitive. To authorize
another model deliberately, add its exact identifier to the comma-separated
`HOPWISE_ALLOWED_MODELS` list and configure the requested model separately.
Empty lists, wildcards and malformed identifiers fail closed. The allowlist is
checked at startup and again before every paid request, including subsequent
tool rounds. A change never substitutes a different model automatically.

Protected entry points are Streamlit, `ask_hopwise.py`, environment-configured
agent calls, direct agent calls with a real OpenAI SDK client (including the
evaluation recording adapters), and the real single-/multi-turn evaluation CLIs.
Injected scripted clients remain offline and need no approved paid model.
Other programs using the same key are outside these safeguards.

## Evaluations

Scripted evaluation commands remain offline by default:

```sh
uv run --offline --frozen python -m evals.multiturn --all
uv run --offline --frozen python -m evals.multiturn --suite destination --all
uv run --offline --frozen python -m evals.answer_quality
```

`evals.run` has no built-in scripted answer source. Without explicit paid opt-in
it exits before loading credentials or creating an SDK client and points to the
scripted suites. Its injected-client unit-test interface remains available.
Scoring, rescoring and benchmark CLIs stay offline.

The following commands **make paid OpenAI requests**. They have not been run as
part of this increment. Both flags are mandatory; `OPENAI_MODEL` cannot supply
an omitted evaluation model:

```sh
uv run --frozen python -m evals.run --all --real-llm --model gpt-6.1-terra --max-model-requests 100
uv run --frozen python -m evals.multiturn --suite destination --all --real-llm --model gpt-6.1-terra --max-model-requests 50
```

Real mode announces the approved model and budget before execution. Every PTV
request still goes through `FixtureTransport`; misses never reach live PTV.
The request budget is shared across all cases, scenarios, turns and tool rounds
of that invocation. Failed API attempts consume budget too. Exhaustion records
`evaluation_request_limit`; remaining cases/turns cannot make more paid requests.
The CLI cap overrides the environment cap. Range: 1–10,000; default: 100.

## Limits and their scopes

| Scope | Control | What it does not bound |
| --- | --- | --- |
| Model request | `HOPWISE_MAX_OUTPUT_TOKENS=8192` (2,048–32,768), includes reasoning; SDK timeout 30 seconds; retries disabled | Input/context tokens, aggregate dollars |
| Passenger question | Input length 2,000 characters by default; five tool-execution rounds, at most six model requests | Total questions or concurrent sessions |
| Destination lookup | Existing candidate/pattern bounds and `fixed10` default, unchanged | Other requests/questions |
| Real evaluation invocation | Shared paid-request cap, default 100; failed attempts count | Separate CLI invocations/processes |
| Streamlit session | One active submission and short duplicate-question suppression | Global usage, other sessions, other applications |

No new cumulative session quota or global limiter is introduced. A long history
of tool results within one question can still increase input tokens. Use a
dedicated API project/key, provider-side usage alerts/available spending controls
and dashboard monitoring. Rotate an unexplained shared key as an owner action.
These are operational recommendations, not actions performed by this change.

## Local usage records

One JSON line is appended per paid agent question (per evaluation turn/case),
including failures; existing nested Streamlit instrumentation emits only once.
`logs/` is ignored by Git. A custom log path must also be kept outside release
content. The default path is rooted beside the application, independent of the
working directory; a configured relative path is relative to the launch directory.

An abbreviated record:

```json
{
  "schema_version": 1,
  "event": "hopwise_question",
  "timestamp_utc": "2026-11-30T01:00:00+00:00",
  "request_id": "0123456789abcdef0123456789abcdef",
  "run_id": null,
  "requested_model": "gpt-6.1-terra",
  "returned_model": "gpt-6.1-terra",
  "models_returned": ["gpt-6.1-terra"],
  "openai_requests": 3,
  "input_tokens": 1200,
  "cached_input_tokens": 400,
  "output_tokens": 150,
  "reasoning_tokens": 50,
  "usage_complete": true,
  "usage_response_coverage": {"input_tokens": 3, "cached_input_tokens": 3, "output_tokens": 3, "reasoning_tokens": 3},
  "elapsed_seconds": 2.5,
  "completed": true,
  "success": true,
  "failure_category": null,
  "llm_error": null,
  "estimated_cost_usd": null,
  "pricing_version": null
}
```

Illustrative counts only, not measurements or prices. Existing `model`,
`models_returned`, PTV/tool counts and elapsed-time fields remain compatible.
If responses report different model identifiers, `returned_model` is null and
`models_returned` retains the distinct identifiers. A missing usage field makes
that question's total for that field null, not zero or a partial sum. Coverage
records how many attempts reported each field; `usage_complete` requires all
four fields on every attempt. With zero attempts, usage is known zero.
Cached input is included in input tokens; reasoning is included in output tokens.

Evaluation records and summaries include `paid_usage.usage_run_id`, matching the
JSONL `run_id`, plus the cap and reserved attempt count. This distinguishes a
whole paid evaluation from its separate question request IDs. Rejected calls do
not increment the paid API count. API errors retain unknown usage if none arrived.

Only allowlisted operational fields are serialized: no question, answer, tool
arguments, credentials, authenticated URLs, exception text or user identifiers.
The writer uses an in-process lock. File/console logging failures are best-effort
and do not fail passenger requests. Logs are local, append-only, not durable
billing records; separate processes/hosts and restarts need owner-managed
collection/retention. Inspect locally with PowerShell:

```powershell
Get-Content logs/usage.jsonl -Tail 10 | ForEach-Object { $_ | ConvertFrom-Json } |
  Select-Object timestamp_utc, request_id, requested_model, returned_model, openai_requests, input_tokens, output_tokens, failure_category
```

USD cost estimation remains disabled until verified price data is supplied.
No prices are assumed and no provider usage/billing API is called.

## Safe OpenAI failure diagnostics (20F.2)

`model_request()` now captures validated metadata from the original SDK exception
before the agent wraps it. Each existing JSONL event adds `llm_error`, consistently
null when no model request failed. An illustrative failure (not an observed incident):

```json
{
  "exception_class": "PermissionDeniedError",
  "http_status": 403,
  "provider_error_code": null,
  "provider_request_id": "req_example"
}
```

The outer event's random `request_id` remains Hopwise's support reference.
`provider_request_id` identifies the provider request and never replaces it.
Only the latest failed model request within a question is retained; earlier
successful rounds still contribute to the existing request/token accounting.
Missing usage remains unknown, not zero. No new logging framework or retry is added.

Accepted classes are exact installed SDK types: `APIError`, `APIStatusError`,
`APIResponseValidationError`, `APIConnectionError`, `APITimeoutError`,
`BadRequestError`, `AuthenticationError`, `OAuthError`, `PermissionDeniedError`,
`NotFoundError`, `ConflictError`, `UnprocessableEntityError`, `RateLimitError`
and `InternalServerError`. Unknown types, including custom subclasses with familiar
names, produce an object with four null fields. This does not change propagation
of the original exception; unknown failures retain the generic passenger fallback.

HTTP status must be an integer from 100 to 599; strings and booleans are not coerced.
Provider codes are an explicit diagnostic allowlist, not a complete provider catalog:
`invalid_api_key`, `insufficient_quota`, `model_not_found`, `rate_limit_exceeded`,
`permission_denied`, `invalid_request_error`, `context_length_exceeded`,
`unsupported_parameter`, `unsupported_value`, `invalid_value`, `server_error`,
`billing_hard_limit_reached`, `api_key_spend_limit_exceeded`,
`project_spend_limit_exceeded`, `credit_balance_exhausted`. Anything else becomes null.

Provider request IDs must start with `req_`, contain only ASCII letters/digits,
underscores or hyphens after that prefix, and be at most 128 characters. IDs
containing key-like `sk-` text or failing the existing credential redaction check
are omitted. Legitimate alternative provider ID formats may therefore be omitted.
No values are inferred from request/response bodies, exception messages or URLs.
All strings come from fixed class/code allowlists or the restricted ID validator.
Extraction errors fall back to null and never replace the original SDK failure.

Logs still contain no raw exception text/objects, request URLs, authorization
headers, request/response bodies, questions, tool arguments or results. Existing
saved events remain unchanged and have no recoverable SDK details retroactively.
An API connection failure can have no HTTP status or provider request ID; missing
fields cannot establish a cause. These records are diagnostic evidence, not proof
of provider receipt, token consumption or billing.

### Public-launch failure classification and messages

Known SDK failures now use provider codes where available, rather than treating
all HTTP 429 responses as transient. JSONL event fields and the `llm_error` shape
are unchanged; `failure_category` additionally distinguishes the cases below.
Historical records are not rewritten. Agent/evaluation traces retain the existing
`llm_api_error` wrapper code; a validated category on `AgentError` selects the UI
message without forwarding provider payloads.

| Evidence | Operational category | Passenger response |
| --- | --- | --- |
| `rate_limit_exceeded`, or HTTP 429 without a code | `llm_rate_limit` | Hopwise is currently busy. Please try again shortly. |
| `api_key_spend_limit_exceeded` | `llm_key_spending_limit` | Unavailable, with the official journey-planner link |
| `project_spend_limit_exceeded` | `llm_project_spending_limit` | Unavailable, with the official journey-planner link |
| `credit_balance_exhausted` | `llm_credit_exhausted` | Unavailable, with the official journey-planner link |
| `insufficient_quota` or legacy `billing_hard_limit_reached` | `llm_insufficient_quota` | Unavailable, with the official journey-planner link |
| Authentication / HTTP 401 / `invalid_api_key` | `llm_authentication_error` | Unavailable, with the official journey-planner link |
| Permission denial / HTTP 403 / `permission_denied` | `llm_permission_error` | Unavailable, with the official journey-planner link |
| SDK timeout | `llm_timeout` | Existing generic retry-later message |
| SDK connection failure | `llm_connection_error` | Existing generic retry-later message |
| Temporary server failure / HTTP 5xx | `llm_provider_error` | Existing generic retry-later message |
| Other failures, including an explicit unrecognized HTTP 429 code | `llm_api_error` | Existing generic retry-later message |

The unavailable message is: "Hopwise is temporarily unavailable. Please use the
[official public transport journey planner](https://transport.vic.gov.au/journey)."
Messages never disclose billing, authentication or configuration details. SDK
retries remain disabled (`max_retries=0`), with the existing 30-second timeout,
request limits, session guards and failed-turn state/snapshot rollback unchanged.
No failure triggers automatic resubmission. Missing usage still remains unknown.

The owner reports having verified a dedicated Hopwise project, separate hosted
and development keys, $5 monthly project and hosted-key hard limits, alerts at
50%/80%/100%, model access restricted to `gpt-6.1-terra`, 30 RPM / 100,000 TPM,
Responses-write-only hosted-key permissions, and prepaid billing with automatic
recharge disabled. These are **owner-verified dashboard settings**, not settings
inspected or configured by this implementation. Limits can take time to enforce;
they are not an exact instantaneous spending ceiling. Project/key limits overlap,
rather than adding together. No application-wide spending system has been added.

### One controlled live verification, only when the owner chooses

No live verification was performed while implementing this increment.

1. Restart the application/process so it imports the new code. Confirm privately
   that the intended project key, explicit model and allowlist are configured.
   Do not enable SDK debug logging or print credentials.
2. For **at most one paid OpenAI attempt**, run the existing fixture-backed CLI:

   ```sh
   uv run --frozen python -m evals.run --case richmond_30_seconds_late --real-llm --model gpt-6.1-terra --max-model-requests 1
   ```

   PTV remains fixture-only. This is a diagnostic attempt, not a complete quality
   evaluation: if the first model request succeeds and asks for tools, a later
   model round is intentionally blocked with `evaluation_request_limit`. That
   budget stop is not an OpenAI API failure and has no `llm_error`. If the SDK
   request fails instead, inspect its structured `llm_error`.
3. Inspect only the sanitized record, including its Hopwise support reference:

   ```powershell
   Get-Content logs/usage.jsonl -Tail 1 | ConvertFrom-Json |
     Select-Object timestamp_utc, request_id, requested_model, openai_requests, failure_category, llm_error
   ```

   Use `HOPWISE_USAGE_LOG_PATH` if customized. Stop after this attempt; review its
   metadata before considering another call. Usage can remain unknown on failure.
