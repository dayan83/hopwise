# Hopwise

**A Melbourne train assistant built with Python, the PTV Timetable API and OpenAI tool calling.**

Hopwise answers questions such as **"What are the next trains from Richmond,
and are there any disruptions?"** It resolves the station, retrieves upcoming
services and their associated notices, then presents the evidence in a Streamlit
interface or a terminal answer.

This is an independent AI engineering portfolio project focused on reliable
API integration, bounded tool calling and reproducible evaluation. The transport
logic also works without an LLM.

[Architecture](docs/architecture.md) | [Evaluation and results](docs/evaluation.md) | [Golden dataset](evals/dataset.json)

## Current status

**Project snapshot: 4 December 2026.** Deployment milestones below are dated
evidence, not a live service-status indicator.

| Area | Evidence |
| --- | --- |
| Automated verification | Offline tests cover the assistant, synthetic GTFS collection, infrastructure invariants and deployment preparation; paid providers are mocked |
| AWS historical collection | Bronze collector deployed and live-validated in Sydney; two 10-minute benchmarks each archived 19/20 paired cycles with 38 successful feed requests; a finite 24-hour horizon was activated and verified on 3 December |
| Agent evaluation | **14 single-turn golden cases**, dataset **v0.3.0**, with a fully reviewed real-LLM baseline |
| Conversation continuity | Origin/destination/count follow-ups; validated Melbourne departure-time windows now retain context and retime PTV searches, with offline coverage |
| Multi-turn evaluation | Five scripted offline scenarios covering eight turns, including reset and session-isolation checks |
| Destination evaluation | Suite v0.1.0: six scenarios and eleven turns; saved Terra answers pass offline rescore after checker corrections; original reports retained |
| Destination search | Full-buffer chronological preselection; 20 candidates and 10 pattern requests by default; opt-in conditional extension to 15 with latency safeguards |
| Streamlit diagnostics | Opt-in, session-local sanitized trace capture; latest five requests can be downloaded as JSON |
| Destination-aware agent tool | Origin/destination queries and follow-ups use fresh station searches and a bounded Python service |
| Train-line disruptions | 19B live validation completed; query-time windows and conservative notice-focus hints preserve uncertainty |
| Latest passenger presentation | 20A adds deterministic main/additional notice selection and ten scripted answer-quality cases; real-model wording review remains pending |
| Structured departure display | Per-turn immutable snapshots render directly as cards without duplicate narratives; compact dated headers, uncertainty and important notices stay visible |
| Train direction labels | Verified cityward/outbound descriptions reuse fetched stop evidence; ordinary or uncertain cases use familiar advertised service names, with attribution for central-city destinations; no extra requests or City Loop classification |

The passenger assistant remains a prototype. The collector is a separate research
workload; successful bounded tests do not establish production reliability or
general model accuracy.

## Historical train-data collection

A standalone collector captures Transport Victoria GTFS-Realtime Trip Updates and
Vehicle Positions, with reviewed static-GTFS provenance for the Belgrave/Lilydale
pilot. It does not call OpenAI or run inside Streamlit.

- **AWS Bronze:** compressed original protobuf snapshots and immutable manifests
  in private S3; Scheduler, SQS and short-lived Lambda workers target 30-second
  sampling. DynamoDB keeps permanent slot claims, attempt receipts, a global
  lease, rate gate and persistent stop controls.
- **Safety and reproducibility:** versioned SAM/CloudFormation and account-independent
  IAM templates, hash-locked deployment dependencies, content-addressed artifacts,
  disabled deployment defaults and separately approved finite collection windows.
- **Live evidence:** the corrected dispatcher configuration is 30 seconds / 128 MB.
  The confirmation's active cold handler took 10.101 seconds, leaving 19.899 seconds
  of timeout headroom. All 38 capture references reconciled to 37 verified raw
  objects; identical content was deduplicated rather than discarded.
- **Scope:** local SQLite supports debugging; Silver/Gold pipelines and model
  training are future work. Predictions are not observed station outcomes, stale
  vehicle measurements remain visible, and occupancy fields were absent in the
  reviewed samples.

The initial 24-hour horizon was confirmed active on **3 December 2026** and was
scheduled to stop new dispatches on **4 December 2026 at 12:15:59 UTC**, with
bounded in-flight grace. This records the verified activation; consult owner
health checks for current state. No indefinite collection is implied.

Try the synthetic collector without credentials or network calls:

```sh
uv run --offline --frozen python -m data_collection.collect --dry-run
uv run --offline --frozen python -m data_collection.deployment.validate
```

See the [collector guide](docs/data_collection.md), [AWS design](docs/data_collection_aws.md)
and [current deployment and operations guide](docs/data_collection_operations.md).
Builds, private account-specific configuration, captures and execution evidence
remain local and Git-ignored.

## What it does

- Searches metropolitan Melbourne train stations and preserves ambiguous matches.
- Shows upcoming departures, destinations, platforms and Melbourne local times.
- Keeps scheduled times and real-time estimates distinct, including missing estimates.
- Uses shared evidence-based service descriptions while preserving PTV's original run destination and separately confirming the passenger's requested stop.
- Uses deterministic minute-based passenger wording while retaining exact delay diagnostics.
- Links disruption notices using PTV's explicit `disruption_ids`, keeping broader route context separate.
- Explains notice relevance conservatively, distinguishing stated operating hours from confirmed impact on a train.
- Keeps relevant warnings prominent while retaining broader station/access notices for explicit detail requests.
- Answers general departures, destination journeys and named train-line disruption questions through four validated, allowlisted tools.
- Resolves line names against PTV's train-route catalogue; line disruption queries require no boarding station and preserve journey preferences.
- Separates notice time windows from PTV status, prioritizes line-specific service information and retains accessibility/contextual records with uncertainty.
- Supports session-scoped origin/destination/count follow-ups with fresh retrieval each turn.
- Provides optional sanitized execution traces and a fourteen-case evaluation dataset.

**Stack:** Python 3.11 | uv | HTTPX | Pydantic | OpenAI Responses API | Streamlit | pytest

## Engineering approach

The LLM selects tools and writes the answer. Python validates arguments,
calculates signed estimate-versus-schedule differences and matches disruption IDs.
The same API client and service layer support the UI, CLI, agent and evaluations.

The tools are `search_stations(query)`,
`get_departures_with_disruptions(stop_id, limit)` and
`get_departures_to_destination(origin_stop_id, destination_stop_id, limit)`, plus
`get_line_disruptions(line_name)` for train-line notices.
Both destination-query IDs must come from unambiguous searches in the current
turn; result limits are validated from 1 to 10. The orchestration
allows at most five sequential tool-call rounds and returns controlled errors.

```mermaid
flowchart LR
    UI["Streamlit / CLI"] --> Agent["Tool-calling agent"]
    Agent --> Tools["Validated tool adapters"]
    UI --> Service["Departure service"]
    Tools --> Service
    Tools --> Client["Shared PTV client"]
    Service --> Client
    Client --> PTV["PTV Timetable API V3"]
```

Streamlit remembers only the origin name, optional destination name and last departure
count for follow-ups. Each turn searches the required stations again before using
their stop IDs and retrieves fresh departures and stopping patterns as needed.
Previous answers and transport records are not fed
back as current evidence. No LangChain or multi-agent framework is required.

## Quick start

You need Python 3.11 and [uv](https://docs.astral.sh/uv/getting-started/installation/).
Run these commands from the project root:

```sh
git clone https://github.com/dayan83/hopwise.git
cd hopwise
uv sync --locked
```

### Explore without API keys

```sh
uv run --offline --frozen pytest -q
```

Tests use mocked HTTP responses and scripted LLM responses. They exercise the
PTV client, structured models, matching service, agent orchestration, Streamlit
views and evaluation pipeline without calling PTV or OpenAI.

For a focused look at conversation continuity and fixed PTV fixtures:

```sh
uv run --offline --frozen pytest -q tests/test_conversation.py tests/test_fixture_transport.py
```

### Configure the application

Copy [.env.example](.env.example) to `.env` and replace the placeholders.
In PowerShell:

```powershell
Copy-Item .env.example .env
```

On macOS/Linux, use `cp .env.example .env`.

| Variable | Used for |
| --- | --- |
| `PTV_DEV_ID` | PTV developer ID |
| `PTV_API_KEY` | PTV request signing |
| `PTV_BASE_URL` | `https://timetableapi.ptv.vic.gov.au` |
| `OPENAI_API_KEY` | AI assistant and real-LLM evaluations only |
| `OPENAI_MODEL` | Explicit Responses model; must be in the paid-model allowlist |
| `HOPWISE_ALLOWED_MODELS` | Exact comma-separated paid-model identifiers; default `gpt-6.1-terra` |
| `HOPWISE_EVAL_MAX_MODEL_REQUESTS` | Shared cap per real evaluation invocation; default `100` |
| `HOPWISE_USAGE_LOG_PATH` | Sanitized local JSONL records; default `logs/usage.jsonl` (Git-ignored) |
| `HOPWISE_MAX_QUESTION_CHARS` | Optional: `2000` by default; rejects longer questions without truncation |
| `HOPWISE_MAX_OUTPUT_TOKENS` | Optional: `8192` per Responses request, including reasoning and generated tool-call arguments |
| `HOPWISE_DUPLICATE_WINDOW_SECONDS` | Optional: `3`; same-question suppression after completion, scoped to one session |
| `HOPWISE_DESTINATION_PATTERN_POLICY` | Optional: `fixed10` (default) or `conditional15`; chosen by the server, not the model |
| `HOPWISE_DESTINATION_EXTENSION_SECONDS` | Optional: `5` by default, range `0.1`–`10`; elapsed-search window for starting extra pattern requests |

The chat application needs all five PTV/OpenAI variables. Backend-only PTV
scripts need only PTV configuration. Existing environment variables take
precedence over `.env`. Credentials stay in local configuration; `.env` and local
Streamlit secrets files are Git-ignored. `PTV_BASE_URL` requires an HTTPS origin
without a path, query, fragment or embedded credentials.

Conditional verification is disabled by default. Its elapsed window gates only
requests beyond the first ten; it is not an end-to-end deadline. See the
[policy and rollback guide](docs/architecture.md#opt-in-conditional-pattern-policy-19c9)
before enabling it in a local session. No production setting is enabled by tests
or benchmarks.

### Run the Streamlit app

```sh
uv run streamlit run streamlit_app.py
```

Run from the project root using the locked dependencies. Startup checks local
configuration and the required `data/city_direction_reference.json` without
making API requests. Configuration failures show a safe message; server logs
provide a sanitized support reference. See the [release-safety checklist](docs/release_safety.md)
for HTTP logging protection, exception-display settings, source attribution and
files that must be included in a release. External access still requires access
and spending controls; this increment does not deploy or configure them.

For an invitation-only demo, follow the [private hosting and usage guide](docs/private_demo.md).
The app rejects overlapping work in one conversation and rapid identical
submissions, while preserving normal follow-ups. These are session conveniences,
not global quotas. Each submitted question emits sanitized server-side metrics
for duration, provider/tool request counts and reported tokens, without prompts
or answers. Missing usage stays unknown; USD cost calculation is not enabled.
Paid agent calls, including the terminal, also append sanitized records to
Git-ignored `logs/usage.jsonl`; injected offline callers can opt into telemetry
with `question_metrics()` from `operational_metrics`. No hosting, viewer permissions or provider spending
settings are configured automatically.

Type a question into the welcome screen's chat input. Two small text examples
offer ideas without submitting requests. After the first answer, the input moves
to the bottom of the page for follow-up questions.
Follow with **"What about just the next two?"** or **"And from Flinders Street
instead?"** without repeating the original question. **New chat** clears
chat and conversation preferences without submitting another question.

Without an explicit count preference, departure questions show up to **three**
services. Explicit requests such as "five trains" remain supported (up to ten).
"Show me two more" retrieves two additional services using fresh data; "show me
five trains" makes a fresh five-service lookup. An implicit default is not saved
as a count preference, and New chat clears explicit preferences.

Departure snapshots render directly as compact cards in one response area.
Time and platform share a row; `Est.` marks an actual estimate, with the schedule
retained below. Compact delay badges use Hopwise display thresholds and text/icons
alongside colour. The compact header shows the displayed count and original check date/time:
older messages remain snapshots, not automatically refreshed boards. Important
notices and destination confirmation stay visible. Routine search uncertainty
uses one quiet **Other services may be available.** caption; important disruption,
accessibility and unavailable-information warnings stay prominent. Detailed
coverage diagnostics remain internal. The estimate and
snapshot-freshness explanations sit below the cards. Original narrative answers
remain stored unchanged without an automatic duplicate expander.
Journey-disruption questions instead show a visible **Disruption information**
explanation above the cards, including after a station clarification. The model
is asked to explain notices and uncertainty without repeating the train list.
Clarifications, errors, empty boards and mixed answers requiring other tool context
retain conversational rendering. See the [passenger-view policy](docs/passenger_ui.md).
The header and browser favicon use local owner-supplied assets from `assets/`.

Station searches tolerate compact forms such as `boxhill` for a small reviewed
set of canonical names. IDs still come from a fresh PTV search; ambiguous or
unknown names are not guessed. No catalogue or retry request is added.
Explicit times such as `after 8pm today` or `tomorrow morning at 9` now retime the
departure request. Follow-ups retain the validated window; `now` or reset clears
it. Ambiguous and unsupported times ask for clarification. See the
[time rules and limitations](docs/departure_time_constraints.md).
Arrival predictions are not implemented; the [read-only feasibility audit](docs/arrival_time_feasibility.md)
explains why destination departure timestamps cannot be relabelled as arrivals.

The passenger app renders no developer sidebar by default. For local development
only, explicitly set `HOPWISE_SHOW_DEV_DIAGNOSTICS=true` before launching/restarting
Streamlit. Only then open **Developer diagnostics** in the sidebar and enable
**Capture agent diagnostics** before submitting a question. Keep the environment
flag unset or false for hosted deployments; missing/invalid values disable it.
Choose its captured chat turn and click **Download sanitized trace**. Keep the
visible answer available for comparison: arbitrary question/answer text is omitted
from exports for privacy. The latest five captures stay only in that session;
turning capture off or choosing **New chat** clears them. Toggling,
selecting and downloading do not request new train or LLM data. See the
[capture contract and limitations](docs/architecture.md#opt-in-streamlit-diagnostic-downloads-19c5).

The passenger screen is chat-only. Station search, departures and disruptions
remain reusable backend services and are exercised through the assistant. A
future structured line/origin/destination selector is documented in the
[architecture guide](docs/architecture.md#future-structured-journey-selector);
it is not implemented in this increment.

For example:

| Turn | Question | Retrieval behaviour |
| --- | --- | --- |
| 1 | What are the next trains from Richmond? | Resolve Richmond and request up to three fresh departures |
| 2 | What about just the next two? | Validate Richmond again and request up to two fresh departures |
| 3 | And from Flinders Street instead? | Resolve Flinders Street, keeping the count of two, and fetch fresh departures |

For destination queries, "When is the next train from Richmond to Blackburn?"
followed by "What about from Flinders Street instead?" retains Blackburn. "Just
the next two" then retains both stations and changes the count. A fresh general
question such as "What are the next trains from Richmond?" clears the destination
filter after a validated general departure request.

Only origin/destination/count preferences persist. Ambiguous searches request
clarification and preserve the last validated preferences without retrieving a
guessed station's departures. Previous departure records are never current results. This is basic
continuity, not full conversation-history memory.

Python supplies deterministic passenger wording: 129 seconds becomes **"About 2 minutes
late (estimated)"**, while 30 seconds early becomes **"Slightly early (estimated)"**.
Differences of at least a minute round to the nearest whole minute, with half-minutes
rounded up in magnitude. Smaller late differences receive neutral wording without
an on-time guarantee. Exact seconds remain available in diagnostic traces; scheduled
and estimated timestamps stay separately labelled.

Ordinary answers use compact Melbourne times such as **1:19 pm (estimated);
Scheduled 1:18 pm**. Other local days include a weekday/date; repeated autumn
times include AEDT/AEST. Missing estimates are explicitly unavailable. Precise
timestamps stay in tool results and traces. The passenger's requested stop is
kept separate from PTV's run destination label, and unknown stopping patterns
remain uncertain. Partial searches receive a short warning instead of API counters.

### Ask from the terminal

```sh
uv run python ask_hopwise.py "What are the next trains from Richmond, and are there any disruptions?"
```

Add `--trace` to inspect validated tool arguments, execution order and sanitized
results. The answer is printed to stdout; the JSON trace goes to stderr.
The terminal command is single-turn; Streamlit manages conversation state
automatically, while Python callers can opt in with `ConversationState`.

These application commands use live PTV data; AI questions also call OpenAI
and incur the API usage associated with your account. Tests do neither.

## Evaluation

The versioned [golden dataset](evals/dataset.json), v0.3.0, contains fourteen manually authored
scenarios: normal departures, unknown and ambiguous stations, explicit result
counts, early/late estimates, missing estimates, empty departures and a morning
service associated with a late-night notice. Robustness cases add a PTV API failure,
unresolved disruption details, mixed early/late/missing estimates, an untrusted
instruction in a notice, and directly associated versus contextual notices.

| Activity | LLM | PTV data | Purpose |
| --- | --- | --- | --- |
| `uv run --offline --frozen pytest -q` | Scripted | Mocked/fixture-backed | Verify implementation offline |
| `uv run --offline --frozen python -m evals.multiturn --all` | Scripted | Fixed fixtures | Check five conversation scenarios and per-turn retrieval |
| `uv run --offline --frozen python -m evals.multiturn --suite destination --all` | Scripted | Fixed fixtures | Check six destination scenarios across eleven turns, including refreshed answer facts |
| `uv run --offline --frozen python -m benchmarks.destination --all` | None | Synthetic fixtures | Measure destination coverage, request counts and uncertainty under controlled virtual latency |
| `uv run --offline --frozen python -m benchmarks.pattern_budgets` | None | Synthetic fixtures | Compare fixed and conditional request ceilings without changing production limits |
| `uv run --offline --frozen python -m evals.answer_quality` | None | Synthetic fixtures | Check passenger facts, notice selection, uncertainty and scripted answer presentation |
| `uv run --frozen python -m evals.multiturn --suite destination --all --real-llm --model gpt-6.1-terra` | Real, explicit opt-in | Fixed fixtures | Evaluate destination follow-ups; manual review required |
| `uv run python -m evals.multiturn --real-llm --model gpt-6.1-terra --all` | Real, explicit opt-in | Fixed fixtures | Evaluate follow-ups and refreshed answer facts; manual review required |
| `uv run python -m evals.run --all --real-llm --model gpt-6.1-terra` | Real, explicit opt-in | Fixed fixtures | Observe model behaviour reproducibly |
| `uv run python -m evals.checks --run-dir evals/results/<run_id>` | None | Saved records | Score objective checks and aggregate manual labels |

Real-LLM evaluations are explicitly invoked and never run in CI. Every real
evaluation requires both `--real-llm` and an explicit
`--model`; there is no environment-model fallback. See [API cost safety](docs/api_cost_safety.md)
for allowlist configuration, request caps and local sanitized usage logs. These
controls are not a global spending cap. Fixture misses fail closed, with no live
PTV fallback. Results record model identifiers, prompt
and tool-schema hashes, token usage and request coverage.

### Reviewed baseline and latest run

The **24 November 2026 single-turn baseline** completed all 14 scenarios with no
execution errors or fixture misses. Its saved scores report:

| Measure | Reviewed baseline |
| --- | --- |
| Tool selection | 14/14 cases |
| Tool arguments | 26/26 checks |
| Execution | 96/96 checks |
| Structured source facts | 318/318 checks |
| Author manual review | 14/14 cases reviewed; mean 2.0/2 for factual accuracy, grounding and relevance |

These results describe a small synthetic dataset and project-author reviews.
Source-fact checks validate retrieved records, not every statement in the final
answer. They are not an independent assessment or a general accuracy estimate.

The **25 November passenger-wording run** also completed 14/14 cases with no
execution errors or fixture misses. Tool selection, argument, execution and source-fact
checks passed, while **11/14 cases passed all mechanical checks**. The three
failures are in the frozen exact-seconds wording contract: the early, late and
mixed-delay scenarios now use the deliberately changed passenger descriptions.
Manual review of this newer run is pending.

The original expectations and historical labels have been preserved. A separately
versioned wording contract is needed before comparing passenger-wording scores.
See the [evaluation guide](docs/evaluation.md) for the methodology, historical
nine-case results and compatibility details.

Provenance: reviewed run `20261124T053840Z_6e246e64de05`; newer passenger-wording run
`20261124T220639Z_31543e5b6a25`. Raw executions stay local under Git-ignored
`evals/results/`; the golden cases, fixtures and evaluation code are in the repository.

## Repository guide

| Path | Responsibility |
| --- | --- |
| [ptv.py](ptv.py) | Environment configuration, HMAC-SHA1 authentication and PTV requests |
| [models.py](models.py) | Validated departure, disruption and board models |
| [departure_service.py](departure_service.py) | ID-based matching, delay interpretation and relevance annotations |
| [departure_presentation.py](departure_presentation.py) | Passenger time, delay and bounded-search wording |
| [stopping_pattern_service.py](stopping_pattern_service.py) | Run stopping-pattern evidence with served / not served / unknown destination decisions |
| [destination_service.py](destination_service.py) | Bounded destination-aware departures with upcoming-time checks, pattern reuse and uncertainty metadata |
| [candidate_selection.py](candidate_selection.py) | Destination-only full-buffer inspection, duplicate/conflict checks and stable chronological preselection |
| [line_disruption_service.py](line_disruption_service.py) | Resolve PTV train-line names and retain route-level notice status, scope and date evidence |
| [line_disruption_relevance.py](line_disruption_relevance.py) | Conservative notice focus/topic hints and time-aware presentation ordering |
| [agent_tools.py](agent_tools.py) | Strict tool schemas, validation and service adapters |
| [agent.py](agent.py) | Bounded Responses API tool-calling loop |
| [agent_presentation.py](agent_presentation.py) | Optional, typed departure snapshots published only after a successful agent turn |
| [streamlit_cards.py](streamlit_cards.py) | Render saved per-message departure snapshots without fetching data or parsing agent answers |
| [agent_trace.py](agent_trace.py) | Optional sanitized execution snapshots |
| [conversation.py](conversation.py) | Caller-owned origin/destination/count preferences and fresh-turn instructions |
| [streamlit_app.py](streamlit_app.py) / [ask_hopwise.py](ask_hopwise.py) | UI and terminal entry points |
| [evals/](evals/) | Golden dataset, fixtures, transport, runner and offline checks |
| [data_collection/](data_collection/) | Independent GTFS collection, raw Bronze storage, offline preparation and operational helpers |
| [infra/bronze/](infra/bronze/) | Reusable SAM/CloudFormation, placeholder IAM policies, synthetic events and hashed dependency lock |
| [tests/](tests/) | Offline unit, integration and UI tests |
| [docs/](docs/) | Architecture, evaluation methodology and historical baseline evidence |

The [test workflow](.github/workflows/tests.yml) installs locked dependencies and
runs pytest on Python 3.11 on Linux and Windows. API credentials are not required.

## Scope and limitations

Hopwise currently covers metropolitan trains and a limited upcoming-departure
sample. It does not plan journeys, send alerts or establish network-wide
disruption coverage.

Stopping-pattern verification and bounded destination-aware departure retrieval
are available in the Python service layer.
Destination-specific questions now use an agent tool, including through the
existing chat entry point, with session-scoped origin/destination preferences.
No dedicated destination selector has been added. Destination queries and
continuity have scripted tests and a reviewed saved real-model baseline; those
small datasets do not establish general answer accuracy.

For a manual live PTV contract check, run `uv run python smoke_stopping_pattern.py --live`
with the existing PTV `.env` configuration. This requires explicit opt-in and
does not use OpenAI. See the [diagnostic guide](docs/architecture.md#explicit-live-stopping-pattern-smoke-test)
for output, coverage warnings and exit codes.

An estimate is not an observed departure or a guarantee. A linked disruption
does not prove that a particular train is delayed or cancelled. Date and stop
annotations express limited structured evidence; they do not parse recurring
operating hours from free text.

The final answer is generated by an LLM and may still omit qualifications or
misstate evidence. Small fixture-backed evaluations and author reviews help
find regressions; they are not a claim of production readiness.

Hopwise is an independent project and is not affiliated with PTV. Transport data
comes from the [PTV Timetable API V3](https://timetableapi.ptv.vic.gov.au/swagger/ui/index).
