# Release safety and local validation

**Current deployment (owner-confirmed):** [Hopwise is public](https://hopwise-demo.streamlit.app/).
The owner verified signed-out access and API expenditure attribution to the
intended hosted key. This documentation update did not independently probe the live app.

Historical implementation context: Increment 20C.2 hardened the application;
20C.3 added local usage safeguards and operational metrics. Neither configured
hosting or access controls. Access and spending controls remain owner-managed;
see the [hosting, usage and private-mode checklist](private_demo.md). The dated
validation records below describe those earlier increments, not pending deployment.

## Configuration

Use Python 3.11 (`.python-version`) and the existing `uv.lock`. From the project
root, install with `uv sync --locked` (or `uv sync --offline --frozen` when every
locked dependency is already cached), then run:

```sh
uv run --frozen streamlit run streamlit_app.py
```

The chat application requires all five variables in `.env.example`. Existing
environment variables take precedence over the local `.env`. Startup validates
their presence, the PTV origin, the destination policy and the availability of
the city-reference asset without constructing an API client or making requests.
This does not verify provider authentication, model access or account balance.
Missing/invalid configuration produces a generic passenger error and a sanitized
server-log reference. Correct configuration and rerun/restart the application.

`PTV_BASE_URL` must be an **HTTPS origin**: no path other than `/`, userinfo,
query or fragment. There is no insecure-localhost exception. Offline tests use
HTTPS fixture URLs with `httpx.MockTransport`; they need no real HTTP server.
The configured origin is operator-controlled, never a passenger/tool argument.

Keep credentials outside Git. `.env` and local `.streamlit/secrets.toml` /
`.streamlit/secrets.*.toml` are ignored; `.env.example` has placeholders only.
The tracked `.streamlit/config.toml` contains no secrets. If using Streamlit
host-managed secrets later, root-level entries expose the same environment
variables; nested tables do not. Do not upload the development `.env`.

## Logging and passenger errors

The old per-request disabling/restoring of HTTP loggers was unsafe under
concurrent requests. `safe_logging.py` now installs an idempotent process-wide
LogRecord factory wrapper once, before requests. It preserves the existing
factory and unrelated application records. HTTPX/httpcore message arguments,
exception details and stack text are omitted, including records from child
loggers created later. No logger levels, disabled flags or handlers are changed
around requests. Application-controlled PTV failure records retain only a fixed
category and HTTP status, never authenticated URLs, signatures or headers.

If future logging integrations replace the record factory, retain this wrapper
or install it again during startup, before concurrent work. Do not enable raw
SDK/HTTP wire diagnostics or add code that logs arbitrary requests, exception
messages or credentials. This policy covers standard Python logging; it cannot
protect an unrelated component that directly prints sensitive values.

Expected passenger errors retain their existing friendly wording. Unexpected
errors are also caught, discarded presentation snapshots are not published, and
a support reference is shown. Server logs contain the reference, fixed failure
category, exception type and source filename/line. They contain no traceback,
exception message, question, local variables or SDK objects. Optional sanitized
session diagnostics remain available; unexpected failures use `unexpected_error`.

With the locked Streamlit 1.67.0, `client.showErrorDetails = "none"` hides
exception details in the browser. The deprecated `false` option still allows
stack traces. Streamlit's fallback may still write uncaught errors to its own
server console: normal startup, request and rendering errors are handled by the
application boundary. Do not override the setting with an unsafe environment or
CLI option. Run from the project root so Streamlit loads this configuration.

## Attribution and disclosure

The footer uses the attribution requested by the
[PTV Timetable API licence](https://www.vic.gov.au/public-transport-timetable-api),
with a link to CC BY 4.0. It identifies Hopwise as independent and not endorsed
by Transport Victoria, warns that train information may change and explains
that questions are processed using OpenAI. It makes no zero-retention or
accuracy guarantee.

## Release contents

A working directory is not a published release. Review and stage the intended
source changes and tests together, including:

- `data/city_direction_reference.json`: required by the shared service-description
  helper, located relative to its Python module, not the shell working directory.
- `safe_logging.py`, `app_safety.py` and `.streamlit/config.toml`.
- `pyproject.toml`, `uv.lock`, `.python-version`, the existing production modules
  and the remaining runtime assets.
- Safe example configuration, ignore rules, documentation and regression tests.

Do not stage `.env`, local secrets, virtual environments or generated evaluation
results. No commit, push, history rewrite or deployment is part of this increment.
The runtime asset is already present locally but must be included when staging
the release. A source-only offline smoke check cannot prove that an uncommitted
asset is present in a future Git checkout: check the staged file list before
creating the release.

## Offline checks

```sh
uv run --offline --frozen pytest -q
uv run --offline --frozen python -m benchmarks.destination --all
uv run --offline --frozen python -m benchmarks.pattern_budgets
uv run --offline --frozen python -m evals.multiturn --suite destination --all
uv run --offline --frozen python -m evals.multiturn --all
uv run --offline --frozen python -m evals.answer_quality
git diff --check
git ls-files -- .env '.env.*' '.streamlit/*' '*secrets*' 'data/*'
git check-ignore .env .streamlit/secrets.toml .streamlit/secrets.local.toml
```

Only `.env.example` should be tracked among the environment files. The safe
Streamlit config and required data asset should be in the intended release.
Evaluation/benchmark commands create new ignored result directories; they do
not overwrite saved historical model outputs. Do not use `--real-llm` or a live
smoke-test opt-in for these checks.

At the 20C.2/20C.3 review, remaining demo prerequisites were host access controls,
deliberate spending/usage controls, secure host configuration and a reviewed,
complete release. Passing offline tests alone did not establish those settings;
the current owner-confirmed public status is recorded above.

### Increment 20C.2 validation (29 November 2026)

- Full offline pytest: **1,624 passed** (48 additional cases).
- Destination benchmark: **26/26**, including previous-selection checks.
- Pattern-budget benchmark: **17/17**; production policy remains fixed10.
- Scripted destination evaluation: **6/6 scenarios, 11/11 answers**.
- Scripted basic multi-turn evaluation: **5/5 scenarios**.
- Scripted answer-quality evaluation: **10/10 cases**.
- All benchmark/evaluation fixture-miss counts: **zero**.
- `uv lock --check --offline` and `git diff --check`: passed.
- An isolated source-only copy installed all 47 runtime packages from the lock
  entirely offline, using Python 3.11.14 and Streamlit 1.67.0. Its landing screen
  opened through AppTest with synthetic configuration and network/client
  construction blocked. No `.env`, local secrets or Git directory was copied.

This validates local runtime completeness, not a committed checkout, provider
credentials, a hosted browser, concurrent capacity or spending controls. No real
OpenAI/PTV requests, commits, pushes or deployments were performed. Historical
evaluation outputs were preserved; offline commands created new ignored runs.
