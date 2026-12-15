# Controlled private demo (Increment 20C.3)

**Current deployment (owner-confirmed):** [Hopwise is public](https://hopwise-demo.streamlit.app/).
The owner verified signed-out access in an incognito browser and API expenditure
attribution to the intended hosted key. The private-mode setup instructions below
are retained for controlled testing and access restriction; they do not describe
the application's current visibility.

This is an owner checklist, not a deployment performed by the repository. The
application has no custom authentication, global rate limiter or billing system.
Host access and API spending controls remain owner-managed for either mode.

## Local safeguards

| Environment variable | Default | Accepted range |
| --- | --- | --- |
| `HOPWISE_MAX_QUESTION_CHARS` | `2000` | Integer, 256–20000 characters |
| `HOPWISE_MAX_OUTPUT_TOKENS` | `8192` | Integer, 2048–32768 tokens per response |
| `HOPWISE_DUPLICATE_WINDOW_SECONDS` | `3` | Finite number, 0–30 seconds; 0 disables the duplicate window |

Invalid settings fail startup without echoing their values. Long questions are
rejected with the allowed length; they are never silently truncated. The agent
also validates input, including terminal/injected-client callers.

The installed OpenAI 3.52 SDK and the [Responses API reference](https://developers.openai.com/api/reference/resources/responses/methods/create)
define `max_output_tokens` to include visible output and reasoning tokens. This
also leaves room for generated function-call arguments. The 8192 default is
deliberately above a short answer budget. The lower bound avoids tiny settings
that truncate ordinary tool interactions. It is not a guarantee that every
reasoning workload fits: an incomplete response retains the existing safe error
path. Validate real-model quality separately before the demo.

The cap applies to **each** response, including tool-call rounds. Five existing
tool rounds allow up to six model requests; this is not a whole-question token
or dollar budget. Tool-result input volume also contributes to cost.

Each Streamlit session owns a submission guard. It permits one active request
and rejects an identical trimmed question for three seconds after completion.
Different follow-ups are allowed immediately after the preceding request ends.
Reruns do not queue or replay submissions. Reset clears duplicate history and
conversation preferences. If work is active, reset detaches its old preferences
and invalidates its answer/cards/diagnostic publication, but does not unlock the
guard until the original request finishes. A `finally` block also handles
Streamlit interruption. There is no unsafe timeout that unlocks still-running work.

These controls are convenience safeguards, **not a security boundary**. A new
browser session/restart bypasses them; different questions have no global quota.
No API-call cancellation, whole-question deadline, persistent quota or global
concurrency admission is implemented. Comprehensive interruption recovery and
bounded history remain follow-up work for 20C.4. An interrupted turn may retain
its user message without an answer.

## Operational metrics and privacy

Each admitted Streamlit question emits one JSON event to the server's
`hopwise.metrics` logger when its scope ends, even when developer tracing is off.
Rejected inputs/duplicates/overlaps emit failure events with zero provider
requests. No event is emitted by simply rerendering saved messages.
Paid agent callers now automatically receive the same measurements, persisted
locally in Git-ignored `logs/usage.jsonl`. Offline injected callers may opt in with
`operational_metrics.question_metrics()`; ordinary CLI trace output remains
separate. SDK and PTV instrumentation reuse existing calls without extra requests.

Schema version 1 contains (20F.1 adds persistent local JSONL logging, timestamp,
run ID, requested/returned aliases, reasoning usage and completeness; see
[API cost safety](api_cost_safety.md)):

- `event=hopwise_question`, random per-request `request_id`, `elapsed_seconds`.
- `completed`, `success`, fixed `failure_category` or null.
- Sanitized requested `model` and observed `models_returned`.
- `openai_requests`, `ptv_requests`: request attempts, including failed attempts.
- `tool_calls`: dispatch attempts; `tool_failures`: returned controlled errors.
- `model_request_seconds`, `ptv_request_seconds`: accumulated client-side elapsed
  times, including transport/service time. Neither is pure model inference time.
- `input_tokens`, `cached_input_tokens`, `output_tokens` and
  `usage_response_coverage` (responses reporting each field).
- `estimated_cost_usd=null`, `pricing_version=null` until reliable pricing is supplied.

`elapsed_seconds` measures server-side processing through publication/rendering,
not the browser's network round trip. A token total is null unless **every**
model attempt reported that field; missing usage is not zero. Zero attempts
means known zero usage. Cached input is included in input tokens, not additive.
Model names absent from responses are not invented.

The OpenAI count measures `responses.create` invocations. The configured live
client has SDK retries disabled; internal transport retries of other injected
clients are not measured separately. Agent-call failure support references share
the event's request ID; startup failures outside a question have their own reference.

`completed` means the question scope ended without a terminal failure. A final
answer following a handled PTV failure can be completed while `success=false`.
Recovered tool errors also remain visible. These operational flags do not score
the factual correctness of an LLM answer. Failure categories include rate limit,
LLM/PTV timeout, API error, invalid input, interruption and reset.

Events exclude questions, answers, station names/IDs, tool arguments/results,
stopping patterns, fingerprints, user/session identities, URLs, query strings,
credentials and raw exceptions. Detailed opt-in developer captures remain
separate. Preserve `safe_logging.py` protection and do not enable raw SDK/wire
logging. Restrict log access to operators and establish a sensible retention
period on the host. Operational events are not rendered in the passenger UI.

## Cost visibility

Usage can support an approximate estimate when complete and matched to verified
model, service tier and effective-date prices. This increment records tokens but
does **not** calculate USD costs: no verified current pricing snapshot is shipped.
Do not substitute an old price, assume cache misses, or treat missing usage as free.

A future/operator-maintained price configuration should be versioned, for example:

```json
{
  "version": "owner-reviewed-v1",
  "effective_date": null,
  "verified_source": null,
  "model": null,
  "service_tier": null,
  "currency": "USD",
  "uncached_input_per_million": null,
  "cached_input_per_million": null,
  "output_per_million": null
}
```

This is a documented format, not an enabled calculator or real price list.
For supported text usage, the starting calculation is
`((input - cached) * input_rate + cached * cached_rate + output * output_rate) / 1e6`.
Check any additional cache-write/tier charges before using it, preserve the rate
version, and reconcile estimates with provider billing. Missing usage or rates
must leave cost unavailable. See [OpenAI pricing](https://openai.com/api/pricing/).

## Owner hosting checklist

1. Review the complete release and choose the GitHub branch/commit to deploy.
   Include `.python-version` (3.11), `pyproject.toml`, `uv.lock`,
   `.streamlit/config.toml`, all Python runtime modules (including the new
   `usage_controls.py` and `operational_metrics.py`) and
   `data/city_direction_reference.json`. The data path is relative to its module.
   Check tracked/untracked content before staging; a local file is not yet a
   committed release. Do not include `.env`, local Streamlit secrets, caches,
   virtual environments or `evals/results`. Existing offline checks are listed
   in [release_safety.md](release_safety.md).
2. Select **Python 3.11**, repository-root entrypoint **`streamlit_app.py`** and
   the existing `uv.lock`. Community Cloud supports uv lockfiles; do not add a
   competing requirements manifest. See [deployment options](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
   and [dependency handling](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/app-dependencies).
3. **For private-mode setup:** establish private sharing **before adding working
   API credentials**. Apps
   from public repositories default to public. Set Sharing to **Only specific
   people can view this app**, invite named testers only, and verify an
   uninvited browser cannot enter. Check the account's private-app allowance.
   Initial startup without keys is deliberately unavailable. Viewer permission
   is host authentication, not a per-user API quota. See [private sharing](https://docs.streamlit.io/deploy/streamlit-community-cloud/share-your-app).
4. Use a dedicated OpenAI API project and key for Hopwise. In that project's
   **Limits**, verify model access, request/token rate limits, monthly spending
   settings and alert recipients. A budget or alert alone does not stop API calls.
   Check whether hard enforcement is available and enabled for the actual project
   or key, its scope and any enforcement delay; record unavailable controls rather
   than assuming a cap exists. A provider limit can cover the deployed app only
   when its actual key/project falls within that scope. Hopwise implements no
   application-wide spending cap. See [OpenAI project and spending controls](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform).
5. Enter the five existing variables using host-managed secrets. Use root-level
   TOML strings with the same names as `.env.example`: `PTV_DEV_ID`, `PTV_API_KEY`,
   HTTPS `PTV_BASE_URL`, `OPENAI_API_KEY` and `OPENAI_MODEL`. Add optional limit
   settings and keep `HOPWISE_DESTINATION_PATTERN_POLICY="fixed10"`. Keep
   `HOPWISE_SHOW_DEV_DIAGNOSTICS` unset or `"false"` on the host: developer sidebar
   controls are only for explicitly enabled local use. Console diagnostics,
   sanitized operational logs and support references remain available. Never paste
   secrets into Git, screenshots or issue reports. Root-level Streamlit secrets
   expose environment variables; nested tables do not. See [secrets management](https://docs.streamlit.io/develop/concepts/connections/secrets-management).
6. Confirm `showErrorDetails="none"` remains effective. Use HTTPS and perform
   owner-approved staging checks: one ordinary question, a destination query,
   follow-up/reset, two isolated sessions, a duplicate, a safe error and mobile
   layout. Such live checks are deliberately not run by this increment or pytest.
7. Open **Manage app** to inspect Cloud logs. Filter for `hopwise_question` and
   correlate a safe support reference with failure logs. Review timeouts, request
   counts, incomplete usage and token volume; never request raw signed URLs or
   SDK dumps from testers. Monitor the dedicated project's usage dashboard too.
   See [Cloud logs](https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app#cloud-logs).

### Before publishing a live-app link

The repository implements model allowlisting, bounded tool rounds, per-response
token limits, per-session duplicate/overlap protection and sanitized usage
telemetry. It does not configure hosted access or a global usage/spending quota.

- In Streamlit **App settings → Sharing**, inspect the actual viewer setting and
  copy the app URL. Open it in a signed-out/private browser without submitting a
  question: verify the intended public landing screen or private access barrier.
  Repository visibility alone does not establish the desired viewer policy.
- In the OpenAI dashboard, select the deployed key's actual project and verify
  the controls in step 4. Record whether an enforced limit covers this deployment;
  a rate limit, alert or local session guard is not a dollar cap.
- Locate key revocation and Streamlit access restriction/app deletion controls
  before inviting readers. Do not revoke or delete anything as a verification
  exercise. The shutdown procedure is below.
- Confirm rights to redistribute the supplied branding and any third-party
  artwork. [Asset preparation notes](../assets/README.md) record approval and
  transformations, not authorship or licence evidence. No source-code licence
  has been selected; data attribution does not supply one.

These are owner dashboard/provenance checks, not settings established by passing
tests or by this documentation update. Never copy keys into review evidence.

## Stop, rotate and roll back

For urgent containment, revoke the hosted OpenAI key and restrict sharing to
**Only specific people can view this app**, then verify signed-out access is
blocked. Removing invited viewers alone does not restrict a public app.
Use Community Cloud's **Delete app** action if the server must be taken offline;
reboot is a restart, not a spending-control mechanism. Review settings and logs
before restoring service. [Deleting an app](https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app/delete-your-app)
is distinct from deleting its source repository.

If credentials are compromised, revoke the affected OpenAI key, generate a
replacement in the dedicated project and update host-managed secrets. For a
PTV key, request replacement/revocation through its issuing channel and confirm
the old key is invalidated. Restart the application, discard old downloads/log
copies containing secrets if applicable, and perform an owner-approved check.
Changing only the secret value does not revoke an old provider credential.

For a code rollback, restore a reviewed prior revision on the configured branch
through a normal reviewed revert; retain its compatible lockfile and runtime
assets. Community Cloud follows repository updates; reboot if required after
configuration/dependency changes. Verify the intended sharing policy, safe errors and limits
again, then check one owner-approved journey. Never restore compromised keys
from an old configuration. See [app updates](https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app/edit-your-app).
Restarts can clear conversations and session guards; they do not create global quotas.

No credentials, provider limits, viewer permissions, commits or deployment are
configured automatically by this guide. Viewer access and provider spending
controls remain owner responsibilities; private mode remains available for
controlled testing or restricting public access.

## Offline validation and release-content review (29 November 2026)

- `uv run --offline --frozen pytest -q`: **1686 passed**, 62 additional cases.
- Destination benchmarks: **26/26**, including previous-selection checks.
- Pattern-budget benchmarks: **17/17**; fixed10 remains the production default.
- Scripted destination evaluation: **6/6 scenarios, 11/11 answer checks**.
- Basic multi-turn evaluation: **5/5 scenarios**.
- Answer-quality evaluation: **10/10**. All fixture-miss counts were zero.
- `uv lock --check --offline` and `git diff --check`: passed. No dependencies added.

The read-only content review found no tracked local environment/secrets,
virtual environments, caches or evaluation result files; `.env.example` is the
only tracked environment example. Ignore checks cover `.env`, local Streamlit
secrets and generated results. Targeted credential/private-key-pattern and local
home-path scans of tracked source and the new files found no matches. This is
not an exhaustive historical secret audit or provider-key validity check.

The city reference JSON, safe Streamlit config, safety modules and new usage /
metrics modules are present locally but **still untracked**. Other previously
pending production changes remain. Review and include these in the intended
release; no staging, commits, history changes or deployment were performed.
Existing golden data, fixtures and historical saved outputs were preserved.
The validation commands created new ignored result directories only.
