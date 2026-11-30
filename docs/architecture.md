# Architecture

Departure-time constraints now flow through caller-owned conversation/tool
context into the existing services and PTV `date_utc`, without new tool schemas.
See [departure-time constraints](departure_time_constraints.md) for the validated
window model, date/DST rules, candidate filtering and coverage limitations.

[Back to the project](../README.md) | [Evaluation](evaluation.md)

Hopwise separates transport data, deterministic interpretation and presentation.
The Streamlit interface and agent reuse the same PTV integration; neither has its
own authentication, departure matching or HTTP implementation.

## Component responsibilities

| Component | Responsibility |
| --- | --- |
| [ptv.py](../ptv.py) | Load configuration, sign requests, call PTV and parse responses |
| [models.py](../models.py) | Validate structured records and normalize aware timestamps to UTC |
| [departure_service.py](../departure_service.py) | Match notices, share fallback lookups and interpret timing/relevance |
| [departure_presentation.py](../departure_presentation.py) | Format passenger times, already calculated delays and bounded-search explanations |
| [stopping_pattern_service.py](../stopping_pattern_service.py) | Verify destination stops and order for a run, reused by the destination service |
| [destination_service.py](../destination_service.py) | Bound candidate/pattern lookups, exclude past departures and return confirmed destination matches with unknown outcomes |
| [line_disruption_service.py](../line_disruption_service.py) | Resolve a train line from PTV routes and annotate route-notice status, scope and date evidence |
| [line_disruption_relevance.py](../line_disruption_relevance.py) | Conservative notice focus/topic annotations and deterministic passenger ordering |
| [agent_tools.py](../agent_tools.py) | Validate tool arguments and serialize service results for the LLM |
| [agent.py](../agent.py) | Execute the bounded Responses API tool-calling loop |
| [agent_trace.py](../agent_trace.py) | Capture optional sanitized execution snapshots |
| [conversation.py](../conversation.py) | Store session preferences without caching transport records |
| [streamlit_app.py](../streamlit_app.py) | Render passenger chat and session-scoped conversation controls |
| [ask_hopwise.py](../ask_hopwise.py) | Configure one terminal question and optionally print its trace |

The flat module layout keeps this small project easy to navigate. Dependencies
are injected at the client and HTTP transport boundaries so tests can exercise
the application without external APIs.

## A question from request to answer

For **"What are the next trains from Richmond, and are there any disruptions?"**:

1. The UI or CLI calls `answer_question_from_env()`. It reads local configuration
   and opens the OpenAI client; `answer_question()` manages the execution.
2. `client.responses.create()` receives the question, instructions and four strict
   function schemas. The model may request `search_stations(query)`.
3. `execute_tool()` validates the request and calls `ptv.search_stations()`. The
   result contains station names, suburbs and stop IDs. An intended station must
   be resolved before departures are requested; ambiguous searches require clarification.
4. A subsequent `get_departures_with_disruptions(stop_id, limit)` call is checked
   against the stop IDs returned during this question. Its adapter delegates to
   the departure service.
5. The service uses the shared PTV client to fetch departures with expanded route,
   run and disruption details, returning a typed `DepartureBoard`.
6. The adapter adds Melbourne local times, deterministic timing descriptions and
   limited disruption-relevance annotations. Original UTC values remain intact.
7. The loop appends `function_call_output` with the original `call_id` and sends
   the accumulated context back to the model. It continues until a text answer
   is produced, subject to the five-tool-round bound.

Only `search_stations`, `get_departures_with_disruptions`,
`get_departures_to_destination` and `get_line_disruptions` are allowlisted.
Search terms are validated; stop IDs must be positive integers and result limits
must be integers from 1 to 10. The schemas and runtime checks come from the same
Pydantic argument models. Unexpected fields and coerced numeric strings/booleans
are rejected.

Calls execute sequentially. After five tool rounds, a final model request disables
tools; another attempted call is rejected. Protocol/LLM failures raise sanitized
`AgentError` messages. Tool validation and PTV failures return controlled tool
errors, giving the model an opportunity to explain unavailable information.

## Line-level disruptions

For **"Any disruptions on the Belgrave line?"**, the agent instead calls
`get_line_disruptions(line_name)`. The tool delegates to `line_disruption_service`:

1. `ptv.get_train_routes()` requests `GET /v3/routes?route_types=0` through the
   existing authentication, timeout and sanitized-error path. No route IDs are
   hardcoded. The catalogue is fetched for each question, without a persistent cache.
2. The service normalizes whitespace/case and a trailing "line". Only a unique
   exact normalized name selects a route. Partial matches and duplicate exact
   names require clarification; unknown names report no matching line. These
   paths make no disruption request and never use station search.
3. For a resolved route, the existing `get_disruptions_for_route()` retrieves
   `GET /v3/disruptions/route/{route_id}`, retaining its metro/general grouping
   provenance and ID deduplication. The new caller uses `strict_response=True`
   so missing payloads or offline metadata cannot become a successful empty
   lookup. Other callers retain their original optional-group behaviour.
4. Typed `LineDisruptions` and `LineDisruptionNotice` records retain each original
   `Disruption`. `status_group` only reflects PTV's Current/Planned label; other
   statuses remain other. `date_relation` compares complete broad date bounds
   with the scoped retrieval clock, never inferring hourly operating windows.
5. `route_scope` distinguishes an explicit matching train-route ID, explicitly
   different routes and unspecified scope. No notice is deleted for uncertain
   relevance. Original dates, titles, descriptions, affected entities, IDs and
   source URLs stay available; local date strings are added by the tool adapter.

There are at most two PTV requests per line-tool execution. API/invalid-payload
failures return `data_unavailable`; `no_records` means an explicit successful
empty response and never guarantees normal service. A notice's route association
does not establish an impact on every train. Presentation guidance prioritizes
service, safety and accessibility impacts, while keeping broader context distinct.
Contradictory dates or incomplete status/location data remain uncertain.

The final-answer guard now accepts a validated line-tool interaction, including
a fresh controlled error, without requiring a departure lookup. It does not
change `ConversationState` or station provenance. Origin, destination and count
stay untouched; a later departure follow-up must still revalidate stations and
retrieve fresh data. The five-round limit is unchanged. Traces and evaluation
request recording allow the new tool/name fields, retaining the existing redaction
policy. URLs remain excluded from traces.

The endpoint/field contracts are documented in the
[official PTV Swagger reference](https://timetableapi.ptv.vic.gov.au/swagger/ui/index).
Synthetic fixture tests establish local integration; actual model tool selection
and live catalogue compatibility still require deliberate manual validation.

### Time-aware line summaries (19B)

The retained source data includes PTV status, start/end/last-updated timestamps,
route and stop associations, disruption type, title and description. There is no
dedicated accessibility-impact field or verified connection/topology field in
the current model; missing values remain missing.

`date_relation` and the new `temporal_status` compare aware instants using the
retrieval clock. A valid window is **start-inclusive, end-exclusive**: before the
start is `upcoming`, within is `active`, and at/after the end is `ended`. Both
bounds are required. Missing/partial bounds, reversed bounds or zero-length
windows are `timing_unknown`; malformed or naive timestamps follow the existing
controlled client-failure path. UTC comparison handles Melbourne midnight and DST
changes without comparing naive wall times. `retrieved_at_local` exposes the actual
Melbourne query reference to the model and sanitized trace.

`active` means within the supplied notice window, not continuously operating works
or proven passenger impact. PTV's original status and `status_group` remain
separate. A Current notice whose window ended at 2:30 pm is `ended` at a 3:00 pm
query. Planned/Resolved labels that conflict with the date evidence need explicit
uncertainty rather than a claim of current impact.

The pure relevance helper adds these focus hints without changing route resolution:

| Category | Evidence and limits |
| --- | --- |
| `direct_line` | Explicit matching route plus a clear service topic and specific line focus; never proof about every train |
| `station_access` | Access topic plus affected-station and specific-route evidence; no new stop-membership or journey verification |
| `connecting_service` | Another catalogue line is named in the title and associated alongside the requested route; no transfer point/topology is inferred |
| `contextual` | Explicitly other routes, or shared/unspecified broad station-access scope |
| `uncertain` | Missing associations, ambiguous/mismatched headline focus or insufficient service detail |

`impact_kind` uses limited explicit disruption-type/title wording as a topic hint;
it does not invent severity or service identities. Description text is also checked
for explicit access restrictions. `explicit_access_warning` preserves those warnings
even with uncertain dates/scope; its absence does not establish harmlessness.
Unrecognised prose is not classified by an LLM, and source records remain intact.

Default stable `presentation_priority` ordering puts active direct service changes first,
then direct buses, upcoming direct changes, station/access impacts, other-service
information and broader/uncertain context. Ended windows come last. All unique
notices, original IDs and details are retained in the service and tool results;
the same annotations survive trace sanitization. Shared Southern Cross maintenance
is not promoted to a direct service impact merely because several routes list it.
A Stony Point-focused notice also referencing Frankston uses a **Connecting / other
services** summary, rather than asserting Frankston trains are replaced by buses.

The model is instructed to keep summaries brief, retain material warnings and
uncertainty, and avoid treating only-ended/contextual/unknown records as an all-clear.
Actual wording and prioritization still require live model review; these annotations
do not prove real-world disruption activity or a specific train's cancellation.

For 19B.1, response order follows the passenger's focus rather than always copying
that default tool order. Planned-works questions lead with relevant `upcoming`
notices; a Planned label with unknown dates does not establish future timing.
Current-disruption questions lead with active direct-line changes, while general
questions lead with active significant changes and then important upcoming works.
Existing priority values order notices within each requested group. Material
accessibility warnings remain available, with secondary notices in a short
Additional information section. No notice records, annotations or API calls change.

## Departure and disruption contracts

| Model | Contents |
| --- | --- |
| `Departure` | Stop, route, run and direction identifiers; names; UTC times; platform; disruption IDs |
| `Disruption` | Notice identity, original status/type, description, date bounds and affected entities |
| `DeparturesResponse` | Departures and expanded notices from one PTV response |
| `DepartureWithDisruptions` | A departure, its directly associated notices and unresolved IDs |
| `DepartureBoard` | The selected stop's departures plus separate contextual/route notices |

`get_departures_response()` requests expansion values `5`, `2` and `3` to reuse
disruption, route and run details. A notice becomes directly associated only when
its ID appears in the departure's `disruption_ids`. Matching the route or a date
window alone does not create an association.

If referenced details are missing, the service requests each necessary route at
most once per service call and shares the results across departures. Missing
details remain in `unresolved_disruption_ids`. Unreferenced expanded notices stay
in `contextual_notices`; unreferenced fallback notices stay in `route_notices`.
No extra route calls are made merely to collect broader context.

`disruption_ids=None` means association data was omitted; `[]` means no IDs were
listed. Empty data does not become a network-wide all-clear. Failed API requests
remain errors rather than being converted to successful empty results.

## Stopping patterns and destination evidence

The Python stopping-pattern foundation is reused by destination-aware retrieval.
The agent calls that service through an adapter; its matching rules remain here.

`ptv.get_stopping_pattern(run_ref, route_type=0, date_utc=...)` calls
`GET /v3/pattern/run/{run_ref}/route_type/{route_type}` using the existing signing,
HTTP transport and safe error handling. `run_ref` is the string preserved on each
`Departure`, not the deprecated numeric `run_id`. The request expands stops and
runs, includes skipped stops, and does not filter by `stop_id` or request geometry
or interchange data. This keeps the evidence scoped to the selected run.

The [official PTV documentation](https://timetableapi.ptv.vic.gov.au/swagger/ui/index)
defines `departure_sequence` as chronological order, with potentially
non-consecutive values. `PatternDeparture` extends the existing departure model
with that sequence, flags and ordered `skipped_stops`. `PatternStop` stores stop
IDs/names and optional physical `stop_sequence`; physical stop order is not used
as a replacement for chronological departure order. `PatternRun` retains identity
and final-stop metadata. `StoppingPattern` preserves optional/missing data and
the requested scope. All parsed times remain aware UTC values.

`stopping_pattern_service.verify_destination(pattern, boarding_stop_id,
destination_stop_id, departure=...)` is pure deterministic logic:

1. Validate run/route identity and unambiguous stop and departure sequences.
2. Sort by ascending `departure_sequence`, never by response order or by counting
   adjacent sequence numbers. Locate the boarding stop by ID.
3. When supplied, match the source departure's scheduled timestamp, run, stop,
   route and direction. A different trip date or identity remains unknown.
4. Confirm `served` only for an actual departure record at the destination with
   a strictly greater sequence. Stop metadata, route names, final-destination
   names and skipped-stop entries alone never establish service.
5. Before concluding `not_served`, require a matching expanded run whose stated
   final stop is the last departure, and expanded stop IDs fully accounted for
   by departures or explicit skips. Distinguish an earlier/same stop, a skipped
   destination and an absent destination using reason codes.

`get_destination_verification(departure, destination_stop_id, ...)` combines one
pattern request with this check, using the source scheduled time as `date_utc`.
It returns a typed `DestinationVerification` with status, reason, run/stop IDs and
available sequence evidence. PTV failures or invalid response bodies become
`unknown: pattern_unavailable`; empty patterns are also unknown. Invalid caller
destination IDs raise `ValueError` before any request. The lower-level client
continues to raise credential-safe `PTVRequestError` for HTTP/parsing failures.

Missing stop expansion or endpoint metadata can prevent a negative conclusion
while leaving explicit positive departure evidence usable. Missing identities or
sequences, repeated stop visits, tied sequences, inconsistent modes and an offline
API status stay unknown. Contradictory served/skipped occurrences are not resolved
by choosing the first match. Explicit drop-off-only boarding or pick-up-only
destination flags also remain unknown for passenger use. Skipped entries describe
non-stopping locations; they are not evidence that a train has physically passed
them already. No new delay or cancellation claims are inferred.

PTV exposes no completeness flag in this response. Endpoint/coverage checks detect
observable incompleteness, but cannot prove that the upstream feed omitted
nothing. No guarantee of actual train operation, accessibility or full passenger
eligibility is made. This implementation has been validated with synthetic HTTP
fixtures, not a live stopping-pattern contract check.

For the next increment, resolve both station names with the existing search,
retrieve a bounded departure sample and check each distinct run once. Reuse a
parsed pattern for multiple checks within the same request; key any cache by run,
mode and departure date/occurrence, with explicit freshness limits. Five distinct
candidates can add five PTV HTTP calls. Bound the work, preserve unknown results,
and consider bounded concurrency/connection reuse only when integrating the
feature. A small candidate sample cannot prove no suitable service exists later.

Run the focused tests without either API:

```sh
uv run --offline --frozen pytest -q tests/test_stopping_patterns.py
```

### Explicit live stopping-pattern smoke test

To check the real PTV response contract manually, configure the existing PTV
variables in `.env`, then run:

```sh
uv run python smoke_stopping_pattern.py --live
```

The flag is required before credentials are loaded. Importing the script,
running `--help`, or omitting `--live` never sends requests. No OpenAI client is
used. The diagnostic resolves an exact metropolitan Richmond match, requests
at most three departures, selects the first usable upcoming record and fetches
one stopping pattern using its scheduled UTC timestamp. At most three PTV HTTP
requests are made. It does not retry with an altered date filter or select a
different run to hide a pattern mismatch.

Output includes station/run IDs, UTC and Melbourne scheduled times, departure
and expanded-stop counts, first/last stops, and boarding/downstream records in
`departure_sequence` order. Explicit skips are labelled as non-stopping entries.
Missing identifiers, sequences and names, repeated stops, inconsistent identities,
boarding timestamp mismatches and endpoint/coverage discrepancies are reported.
Possible date-filtering or truncation problems remain qualified observations,
not diagnoses of their cause. Malformed responses rejected by the existing client
produce a safe error; raw payloads, signed URLs and credentials are not printed.

The first later listed stop is verified with `verify_destination()` using the
same fetched pattern. A separate negative-coverage control checks the boarding
stop against itself: with unique stops it cannot occur strictly after itself.
Its expected `not_served (destination_not_after_boarding)` result exercises the
existing endpoint/coverage guard without inventing a destination ID. An `unknown`
control means missing destinations must not be treated as confirmed absences.
No matching/completeness rules are reimplemented in the script.

Exit codes are **0** for a verified positive probe, **1** for configuration or
request/parsing failure, and **2** for an inconclusive attempt (ambiguity, no
usable departure, no later stop or an unknown probe). Read coverage warnings
even after exit 0: a positive stop can be established while negative coverage
remains unknown. All conclusions describe returned evidence, not guaranteed
train operation. This command was tested offline during implementation; a real
PTV execution remains a deliberate manual step.

Offline command tests use synthetic HTTP fixtures and block credential loading,
live HTTP transports and OpenAI construction:

```sh
uv run --offline --frozen pytest -q tests/test_smoke_stopping_pattern.py
```

## Destination-aware departure service

This Python service is exposed through a small agent adapter. Its direct callers
must resolve and disambiguate both stations before supplying positive stop IDs.
The new service does not resolve station names or infer service from route names
or final-destination labels.

```python
from destination_service import get_departures_to_destination

result = get_departures_to_destination(
    origin_stop_id, destination_stop_id, limit=3,
    candidate_limit=20, max_pattern_requests=10,
    config=config,
)
```

`get_departures_with_disruptions()` supplies one bounded typed origin board.
The new service retains its departures, directly associated notices, unresolved
IDs, contextual notices and route notices. Each usable upcoming candidate is
checked with the existing pattern client and `verify_destination()`; deterministic
matching rules are not rewritten. Raw timestamps, platforms and run/route names
remain intact. Candidate timing fields reuse `departure_delay()`, `interpret_delay()`
and `passenger_delay_description()` without changing their calculations or wording.

The return type is `DestinationDepartureBoard`:

| Field | Meaning |
| --- | --- |
| `matches` | Up to the requested number of unique, confirmed, still-upcoming services, ordered by best available departure time |
| `candidates` | All examined records, with source departure/notices, verification status/reason, time source, upcoming status and exclusions |
| `metadata` | Received/examined counts, budgets, pattern attempts/successes/cache hits, unique confirmed counts, unknowns and exclusions |
| `started_at_utc`, `checked_at_utc` | Aware UTC clock snapshots; final eligibility uses the latter |
| `status`, `reason` | `ok`, `partial` or `unavailable`, plus a bounded-search explanation |
| `contextual_notices`, `route_notices` | Existing broader notice categories, not proof of individual-train impact |

### Upcoming time and ordering

A validated real-time estimate takes precedence over the schedule, including an
early estimate. If no estimate exists, use the scheduled time and preserve the
missing estimate as null. If neither time exists, the candidate is unverifiable
and costs no pattern request. Missing run/boarding identity or missing scheduled
time also prevents a pattern lookup from being tied to the selected departure.

For the live-smoke observation, a 17:00 scheduled train can still be considered
upcoming at 17:01:59 only if its available estimate is at or after 17:01:59. The
schedule alone cannot establish why that live record qualified. Without a usable
future estimate, the past schedule is excluded. A past estimate is not replaced
by a later schedule to make the train appear upcoming.

The service accepts a `clock` callable returning an aware datetime; tests inject
fixed values. It reads the clock before retrieval and again before returning,
normalizes both to UTC and rejects backward/naive clock values. Any candidate
whose best time is strictly before the final snapshot is excluded, even if pattern
retrieval confirmed its stopping pattern. Equality is eligible, not a guarantee
that boarding is possible. No actual train position is inferred. Matches are
chronological among confirmed services in the inspected window; unknown earlier
candidates may also serve the destination.

### Bounds, cache and failure semantics

Default limits are 3 matches, 20 candidate records and 10 pattern attempts. Hard
input caps are 10 matches, 50 candidates and 20 pattern attempts; zero pattern
attempts is allowed and yields explicit unknowns. Requested matches may exceed
the candidate window. Inputs are checked before credentials or HTTP are used.
There is no pagination, repeated origin lookup or automatic retry to fill a count.

Patterns are cached only inside the request using `(run_ref, route_type,
scheduled_departure_utc)`. The full timestamp includes the service date and
distinguishes reused run references even within a day. Every candidate is still
verified against its own boarding record. Failed attempts are cached too, consume
the budget and never become `not_served`. Cache hits remain usable after the
request budget is exhausted. Identical duplicate departure records do not count
as independent trains; conflicting records for the same origin/run/instant are
unverifiable rather than arbitrarily choosing a platform or estimate.

`candidates_examined` counts all records inspected within the candidate cap,
including past, duplicate and unknown records. `pattern_requests` counts attempted
client lookups, including errors; actual pattern HTTP calls cannot exceed it.
`patterns_fetched` counts successfully parsed responses, even if verification
later finds them incomplete. Confirmed counts omit past/duplicate exclusions;
`unknown_verifications` counts unexcluded unverifiable candidates. Matching
records beyond the requested return count remain inspectable in `candidates`.

`candidate_limit_reached` means the source filled the candidate window, not that
additional trains are known to exist. `pattern_request_limit_reached` records
budget attainment; `pattern_budget_skips` identifies candidates actually blocked.
`search_limit_reached` means the candidate window filled or a pattern lookup was
blocked. Such bounds or any unexcluded unknown make the result `partial`, even
when enough confirmed matches were found.

Empty/short results have explicit reasons: `no_candidates_returned`,
`no_upcoming_candidates`, `no_confirmed_matches_within_search`,
`no_confirmed_matches_unverifiable` or `fewer_confirmed_matches_within_search`.
These reasons describe only the inspected window. An individual pattern failure leaves
other matches available and its candidate unknown. A failure of the existing source
board loader (including a required disruption fallback) returns `unavailable` /
`departure_board_unavailable`, with `candidates_received=null`; it is not a
successful empty timetable. Invalid source timestamps are rejected by the existing
client rather than silently substituting schedule data. No raw API error bodies
or authenticated URLs are copied into results.

The pattern budget is not a budget for all PTV traffic: the source board adds its
departure request and the existing deduplicated route-notice fallbacks, themselves
bounded by the candidate count. Pattern calls are sequential in this increment,
so use conservative bounds and inspect the final timestamp/partial status.

The agent adapter uses current-turn provenance for both resolved stops and passes
fixed budgets. Its clock delegates to the existing scoped agent-tool clock so
fixed HTTP fixtures can exercise it reproducibly. Historical datasets and saved
evaluations remain unchanged; destination-specific real-model evaluation is a
separate next increment.

```sh
uv run --offline --frozen pytest -q tests/test_destination_service.py
```

## Destination-aware agent tool

The third strict function schema is `get_departures_to_destination`, with only
`origin_stop_id`, `destination_stop_id` (positive integers) and `limit` (1–10).
Python argument validation defaults `limit` to 3; the Responses strict schema
requires the model to send it explicitly. Instructions use 3 unless a count was
requested, and 1 for a question asking for the next train. The original two tool
schemas retain their existing parameters. Candidate/pattern budgets are server
constants, 20 and 10 per invocation; the model cannot override them.

Example single-turn sequence:

```text
search_stations(query="Richmond")
search_stations(query="Blackburn")
get_departures_to_destination(origin_stop_id=<resolved origin ID>,
                             destination_stop_id=<resolved destination ID>, limit=1)
final answer using confirmed results and bounded-search qualifications
```

`ToolContext.resolved_stations` holds only sole results or unique exact name
matches from this question, using the same pure `resolve_station()` rule as
conversation resolution. A second successful search retains the first resolution.
Neither remembered IDs, raw search alternatives nor arbitrary positive integers
authorize a destination lookup. Failed, empty or ambiguous searches invalidate
these resolutions. Ambiguous searches now end single-turn runs with the same
deterministic clarification already used in conversation mode; the model cannot
select a preferred alternative or silently refine the search itself.

The handler checks both IDs before calling `destination_service`, and reuses
`_board_output()` for existing labelled Melbourne times, passenger delay wording
and disruption relevance annotations. Only confirmed `matches` become
`board.departures`. The response includes resolved origin/destination names/IDs,
status/reason, `checked_at_utc`, `search_metadata` counts/limits and an explicit
ordering scope. Full candidate lists and stopping patterns are omitted. An
unavailable source board returns `ok=false` and an error without an empty success
board. Pattern failures retain a partial/inconclusive result and unknown counts.

Instructions keep the general departure tool for general questions and require
the new tool when a destination is specified. They prohibit line/terminus-name
inference, presentation of unknowns as confirmed services, or guarantees that
confirmed results are globally the next trains when candidates remain unverified.
Shortfalls and bounds must be explained. Existing timing, estimate uncertainty,
notice association and disruption-relevance guardrails remain in place.

`ConversationState` keeps the origin name in its backward-compatible `station_name`
field, plus `destination_name` and `departure_limit`. Searches remain provisional:
only a validated departure interaction assigns the station roles and count. A failed
model call after searching a destination cannot leave that destination in the origin
preference. Ambiguous/empty/failed searches end the turn for clarification without
replacing previously validated preferences. Clarification choices are not stored.

Two searches plus retrieval take three tool rounds and one final response, within
the existing five-round limit. Two rejected argument calls can still be corrected
within that bound. API budgets apply to each destination service invocation, with
the existing global tool-round bound as an additional limit.

`AgentTrace` and the evaluation `RecordingClient` allowlist the new tool IDs and
summary fields. Requested and validated arguments remain separate; credentials,
signed URLs, raw candidate boards and SDK diagnostics remain excluded. Adding a
tool and instructions changes configuration hashes for future runs. Saved baseline
outputs and scores are preserved. The single-turn evaluation unit-client script
omits a redundant final model reply for deterministic ambiguity handling; golden
expectations and scoring logic are unchanged.

```sh
uv run --offline --frozen pytest -q tests/test_destination_agent_tool.py
```

These tests use scripted LLM replies and fixed PTV HTTP responses. They verify
protocols, data and policies; natural-language tool selection and final-answer
quality still require explicitly enabled real-model evaluation with new cases.

## Timing and relevance

Models reject naive datetimes and retain aware UTC timestamps. Display formatting
uses `zoneinfo` with `Australia/Melbourne`; Windows uses the locked `tzdata`
dependency for the timezone database.

`departure_delay()` calculates **estimated minus scheduled**. `interpret_delay()`
supplies exact diagnostic wording without changing that calculation:

| Difference | Meaning |
| --- | --- |
| Positive | Estimated late relative to the schedule |
| Negative | Estimated early relative to the schedule |
| Zero | Estimate matches schedule; no guarantee of on-time operation |
| Missing estimate or schedule | Unknown comparison, represented as `None`/`null` |

The tool adapter also supplies `departure_time_description`: an available estimate
comes first, the schedule remains labelled reference information, and a missing
estimate is explicitly unavailable. It never fills an estimate from the schedule.
The agent is instructed to use this time description verbatim. Python converts to
`Australia/Melbourne` with `ZoneInfo`, uses 12-hour wall times, and omits seconds
without rounding the departure into a different minute. For a same-day service,
the result is **1:19 pm (estimated); Scheduled 1:18 pm.** A missing estimate produces
**Scheduled 1:18 pm; real-time estimate unavailable.** Missing schedules also remain
explicitly unavailable, rather than being copied from an estimate.

The reference is the retrieval clock (the destination service's `checked_at_utc`
for destination queries), so evaluation fixtures also freeze this presentation.
Other local days include their weekday/date, with a year across year boundaries:
**Sun 29 Nov, 12:03 am** or **Fri 1 Jan 2027, 12:03 am**. The repeated autumn hour
includes AEDT/AEST to distinguish its two occurrences. UTC timestamps and precise
`*_local` fields retain seconds in tool results and traces. This display choice
changes neither delay calculations nor the underlying scheduled/estimated values.

### Passenger delay wording

`departure_presentation.passenger_delay_description()` formats the already calculated
signed difference. The agent tool output supplies it and Streamlit renders the
agent's answer. It does not change `departure_delay()`, `delay_seconds`,
`delay_status`, exact `delay_description` diagnostics, or original timestamps.
The new tool field is `passenger_delay_description`; traces retain both forms.

| Difference | Passenger wording |
| --- | --- |
| Exactly zero | The estimate matches the schedule; this is not a guarantee of on-time operation. |
| More than zero, less than 60 seconds late | Estimate is close to the schedule; timing may change. |
| Less than 60 seconds early | Slightly early (estimated). |
| At least 60 seconds early/late | About N minute(s) early/late (estimated). |
| Missing comparison | Timing comparison unavailable: a scheduled time or real-time estimate is missing. |

For magnitudes of at least 60 seconds, round to the **nearest whole minute,
with exact half-minutes rounded up in magnitude**: `floor(abs(seconds) / 60 + 0.5)`.
This is deliberately not Python's ties-to-even `round()` behaviour. Thus 60 and
61 seconds become about 1 minute late, 129 become about 2 minutes late, 245 become
about 4 minutes late, and 90 seconds early becomes about 2 minutes early. At the
threshold, 59 seconds late receives the neutral sentence; 60 receives about 1 minute.

Small positive differences still have raw status `late`, never zero or `on time`.
Early estimates remain prominently displayed even when described as slightly early.
Agent tool output retains explicit placeholders for unavailable estimates or schedules.
The agent uses `passenger_delay_description` verbatim for ordinary answers and
keeps exact seconds for an explicit diagnostic request. It does not perform the
rounding itself. Final LLM compliance remains an evaluation concern.

Relevance annotations compare complete date bounds with the departure timestamp
and identify explicitly affected boarding/other stop IDs. Missing bounds or
location data remain unknown. These annotations preserve associations and PTV
statuses. They do not infer recurring overnight windows, delays, cancellations
or causes from notice prose.

## Passenger destination and PTV service destination

For destination-aware answers, `origin.stop_name` is the boarding station and
`destination.stop_name` is the passenger's requested alighting station. The
nested `departure.destination_name` retains PTV's run destination name, enriched
from the expanded `runs` response. It is separate from the direction identifier
and the stopping pattern's `final_stop_id`. The
[official PTV schema](https://timetableapi.ptv.vic.gov.au/swagger/ui/index)
describes these as separate fields; the run name is not an observation of a
physical train headsign.

Answers lead with the passenger journey. Inside each confirmed service block,
the 19B.1 baseline adapter's `service_label` made the PTV-listed run destination prominent:
**Belgrave service** for Richmond → Blackburn, or **Parliament service**
for Bayswater → Ringwood. It is derived solely from a nonblank `destination_name`;
missing names produce `null` and no label is invented from a line or requested stop.
The formatter does not append "-bound"; the original PTV destination field is retained.
The label still identifies a PTV-listed service, not an observed headsign or a
separately verified terminus.

Increment 20D.2 replaces this baseline formatter with the evidence-based shared
helper described at the end of this document. Historical answers and snapshots
retain the labels originally stored with them.

The block then shows the supplied departure time and platform, scheduled reference
and timing/delay wording, followed by **Confirmed to stop at Blackburn** (or the
requested stop). Supplied time-description components may occupy separate lines,
without changing their labels/values. The label remains useful even when it matches
the passenger destination. Each train gets its own label/time/platform block;
shared labels never merge distinct trains or their facts. Existing timing helpers,
timestamps and delay calculations are unchanged.

The destination service still confirms stops through stopping-pattern evidence.
An unknown pattern does not establish a stop, even if the run destination name
equals the requested station. Matching, station provenance, budgets and timestamp
calculations are unchanged. Scripted regressions verify these data paths and the
instructions; final real-model wording still requires a separately enabled evaluation.

Count interpretation is unchanged. A future enhancement may consider plural
"next trains" as three results and singular "next train" as one; it requires a
separate review and is not part of this presentation change or Increment 18B.

### Concise notices and partial searches

The agent is instructed to use a journey heading and compact service rows, with
the PTV-listed service label first within each destination-aware row. Associated notices, contextual notices and relevance
annotations stay intact. Presentation guidance prioritises cancellations,
replacement buses, major delays, relevant platform/access changes and material
accessibility warnings. A distant lift notice is not automatically evidence of
impact at the boarding stop; unclear associated warnings still receive a short,
labelled summary. Important safety/accessibility information must remain visible,
including uncertain impacts. No prose classifier filters or deletes notices.

`passenger_search_description()` retains detailed deterministic qualifications
internally. `search_presentation()` derives a separate frozen display summary from
structured metadata, ordering evidence and reason counts. Routine uncertainty
uses **Other services may be available.**; unavailable train information and
missing timing evidence retain a prominent, nontechnical warning. The adapter
adds this summary to both departure tool outputs; the snapshot copies it for
native Streamlit rendering. Accurate returned counts and all existing notice
warnings are preserved. All counters, original reasons and verification metadata
remain in the tool result and sanitized trace. Model instructions request the
same short caption for conversational answers; offline scripted tests do not
establish real-model compliance with that guidance.

## UI state, tracing and credentials

The passenger screen is chat-only, under the Hopwise header and a short
description. An empty conversation places `st.chat_input` inside a native
`st.container`, directly under the welcome content. Two informational examples
appear as a small caption beneath it; they are not buttons and trigger no work.
With history present, the same input is rendered at the page root, where
Streamlit natively pins it to the bottom. The installed Streamlit 1.67 docstring
and implementation support both placements, and the explicit key preserves its
widget identity across the transition.

The first submitted question is handled once, and both messages are stored before
one UI-only `st.rerun()` moves the input to the active layout. Native one-shot
submission events are consumed; no pending-request queue or extra session flags
are introduced. Later ordinary reruns only redisplay saved messages. The subtle
**New conversation** button clears chat and origin/destination/count preferences,
suppresses submission on that run, and leaves unrelated session keys alone.

The standalone lookup form, departure table and notice UI have been removed.
Backend station search, departure/disruption retrieval, models and their tests
remain available to the existing agent. Answer Markdown is displayed unchanged;
time presentation remains a separate increment. Chat history is for display.
The assistant owns one
`ConversationState` in `st.session_state`, containing station/count preferences,
time-window/continuation state and an optional pending station clarification. Each chat
turn starts with a new tool context and no trusted stop IDs or old tool results.

### Future structured journey selector

Deferred design idea: select a train line, select an origin station, select a
destination station, then find upcoming matching trains. A separate increment
would define line/station selection data and validation and reuse the existing
bounded destination-aware departure service. This is documentation only; no
selectors, forms or PTV endpoints are added here.

### Basic conversation continuity

`answer_question()` and `answer_question_from_env()` accept an optional
`conversation=ConversationState()` while continuing to return strings. Callers
reuse their own object across turns. Streamlit creates one per browser session;
the terminal CLI and the existing evaluation runner omit it and keep their
single-turn behaviour and base instructions.

Origin/destination/count preferences and any pending clarification enter the next model request as explicitly labelled
data, alongside additional conversation instructions. Previous user/assistant
transcripts, IDs, departures and disruption records are not replayed. Every
departure follow-up must search its required stations again and then fetch a new
board and, for destination queries, fresh stopping patterns. Existing strict
schemas, the four-tool allowlist, five-round limit and safe API errors still apply.

In every mode, a search authorizes only its sole result or unique exact
station-name match (case-insensitive, ignoring a trailing `Station`). Another stop
from the same search is not authorized. Ambiguous searches stop for a deterministic
clarification, and empty/failed searches also stop the turn without authorizing a
departure lookup. They leave validated preferences unchanged. Clarification requires a station
name; ordinal choices such as "the second one" are not stored or resolved.

Origin-only changes preserve the destination, destination-only changes preserve
the origin, and count-only follow-ups preserve both. Intent and station roles are
interpreted by the LLM; Python commits names only from current-turn validated
tool arguments. An accepted general departure call clears the destination instead
of silently applying an old filter. With no remembered count, the defaults remain
three general departures or destination matches (one for "the next train").
The application resolves explicit train counts in Python and applies the effective
limit before retrieval: explicit count, otherwise remembered explicit preference,
otherwise three. The implicit default leaves `departure_limit` unset. Additional
counts still use the existing continuation parser/cursor; they are not absolute totals.

The last validated station roles and count are remembered even if retrieval fails,
allowing a retry. No failed retrieval supplies an old board.
A final response without a verified departure attempt is replaced by a station
clarification when no station is known, or rejected with `fresh_data_required`
when fresh information was required. A missing destination can also be requested
using the exact fact-free clarification supplied in the conversation instructions;
this does not authorize a departure call. This prevents unsupported departure answers
from being presented as a successful follow-up.

**New chat** resets journey preferences, time window, continuation, pending clarification and the displayed chat.
Other session data is left alone. Preferences are in memory only;
they are neither shared between sessions nor stored in persistent accounts.
This supports basic origin/destination/count continuity, not general transcript memory or
journey planning. Natural-language intent/count interpretation and final wording
still depend on the LLM and need real-model evaluation.

Increment 20H.1 adds an immutable `PendingClarification`: the requested station role,
a `departures` or `journey_disruptions` intent tag, validated station-name hints
and, from 20H.2, an optional validated explicit count to carry through clarification.
It retains no raw question, stop IDs or transport facts. A short name reply fills
that role; narrow explicit `from`/`to` corrections override it. Full new questions
follow the ordinary path and replace pending clarification. Names remain untrusted
hints: fresh unambiguous searches bind them to role-specific IDs before retrieval.
A role-swapped departure call, unrelated general board or line lookup is rejected
before retrieval when it contradicts a pending journey reply. Successful retrieval
clears pending state; ambiguous/empty/failed resolution preserves validated context
and the outstanding intent. Disruption answers must use new tool evidence, distinguish
association from actual train impact and acknowledge unavailable journey impact.
Streamlit copies the immutable pending record with its working conversation and
publishes changes only through the existing submission guard, so reset/interruption
cannot publish stale state. Broader natural-language interpretation and final answer
quality still require controlled real-model verification; this is not transcript memory.

Run the offline continuity checks:

```sh
uv run --offline --frozen pytest -q tests/test_destination_conversation.py tests/test_conversation.py tests/test_streamlit_assistant.py
```

`PTVConfig` reads `.env` through `python-dotenv`; existing environment variables
take precedence. `PTVAuth` signs the exact encoded path/query using HMAC-SHA1.
The developer ID and signature are added to the HTTP request, not to tool results.
The shared request layer suppresses request logging that could expose signed URLs.

Tracing is off by default. `--trace` prints the answer to stdout and an allowlisted,
sanitized `AgentTrace` to stderr. It records call order, validated arguments,
success/error codes and selected structured results. Credentials, authenticated
URLs, SDK diagnostics and raw rejected arguments are excluded or redacted.
The ordinary agent entry point continues to return a string. Responses API calls
use `store=False`; no persistent agent memory is implemented.

## Smaller API examples

These scripts use live PTV configuration, without requiring an LLM:

| Command | Demonstration |
| --- | --- |
| `uv run python main.py` | Route types and authentication |
| `uv run python search_stations.py` | Searches for Richmond, Flinders Street and Glen Waverley |
| `uv run python departures.py` | Station search followed by departure retrieval |
| `uv run python disruptions.py` | Route notices for routes found in a departure sample |
| `uv run python departure_board.py` | Richmond's typed departure board with associated/contextual notices |

For an execution walkthrough without API access:

```sh
uv run pytest -v -s tests/test_agent_trace.py::test_trace_records_search_and_departures
```

The printed trace uses scripted LLM responses and mocked PTV services.

## Destination-search diagnostics (19C.2, extended in 19C.3)

`DestinationDepartureBoard.diagnostics` adds observations alongside the existing
`metadata`; the diagnostics helper does not decide which candidates to fetch, exclude or return.
`destination_diagnostics.build_diagnostics()` reads final candidates after the
freshness/deduplication checks. Increment 19C.3 uses these observations to describe
the chronological prefix verified by the service, as detailed below.

| Fields | Meaning |
| --- | --- |
| `departure_retrieval_succeeded` | Distinguishes unavailable source data from a successful empty board |
| `departure_records_received`, `records_after_client_window`, `candidates_considered` | Raw API list length, list after the existing client slice, and records processed by the service |
| `eligible_candidates` | Records remaining after existing past/duplicate exclusions; unverifiable records remain eligible unknowns |
| `unique_candidate_identities`, `unique_eligible_identities` | Distinct complete `(stop_id, run_ref, scheduled UTC timestamp)` tuples before/after exclusions |
| `unidentified_candidates` | Considered records without a complete valid identity tuple |
| `duplicate_records` | Extra records in identical-identity groups whose departure data agrees |
| `conflicting_records`, `conflicting_identities` | All records, and identity groups, whose departure data conflicts |
| `invalid_source_candidates`, `invalid_excluded` | Eligible records with missing time/boarding details or a wrong boarding stop; actual new invalid exclusions are zero because existing behaviour retains these as unknown |
| `client_window_excluded`, `service_window_excluded`, `candidate_window_excluded` | Observable records outside each existing slice, and their combined count |
| `provider_remainder_count` | Always unknown (`null`); an API list does not reveal how many services the provider omitted |
| `unknown_by_reason` | Final eligible unknown records grouped by stable reason; future/unrecognized reasons become `other` |
| `eligible_budget_skips` | Final eligible unknowns with `pattern_request_limit`; legacy `metadata.pattern_budget_skips` counts skips during processing, before final exclusions |

Input/identity/window counts are `null` when unavailable. A mock/older board
without `source_departure_count` still exposes its observed list size, but cannot
claim the raw API count. That internal count is propagated by the PTV client and
departure service with `exclude=True`, leaving their serialized responses intact.
Counting the original list never parses records previously discarded by the
client. Duplicate/conflict observations include considered past records, whereas
the eligible counters reflect final exclusions.

Existing `metadata` remains the source for attempts, parsed patterns, cache hits,
confirmed matches/non-matches, eligible unknowns, exclusions and limit flags.
`pattern_requests` counts budget-charged lookup attempts, including failed or
locally rejected lookups. `patterns_fetched` counts successfully parsed responses;
an incomplete parsed pattern can still produce an unknown verification. A skipped
lookup is not an API failure. `confirmed_matches` counts all eligible matches;
`matches_returned` is the requested slice. Existing limit flags and passenger
warnings retain their previous meanings.

### Ordering-relative uncertainty

`diagnostics.ordering.cutoff_utc` is the best available time (estimate preferred,
otherwise schedule) of the **last actually returned match**. `earlier`, `tied`
and `later` count eligible unknowns relative to that cutoff; `untimed` counts
unknowns without a usable time. Without a returned match there is no cutoff:
the relative counts and `prefix_resolved_within_window` are `null`, and
`timed_without_cutoff` records the timed unknowns instead.

`requested_count`, `returned_count` and `requested_count_fulfilled` keep a resolved
prefix separate from finding enough trains. `relevant_unknowns` includes earlier,
tied and untimed unknowns, plus later unknowns when the requested count is not
fulfilled. Thus later unknowns alone do not undermine the order of a fulfilled,
resolved prefix. With no cutoff, every unknown remains relevant.
`prefix_resolved_within_window` means no earlier/tied/untimed unknown was found;
it does not assert source completeness, boarding availability or coverage beyond
the retrieved window. `ordering_scope` is `retrieved_candidate_window` and
`global_ordering_established` is always `false`.

### Timing and trace boundary

The optional `timer` callable defaults to `time.perf_counter`. It is separate from
the aware UTC `clock` used for freshness. `diagnostics.timings` measures:

- `initial_departure_retrieval_seconds`: departure service retrieval, including
  its existing disruption work.
- `pattern_processing_seconds`: candidate construction/sorting, cache lookups,
  stopping-pattern attempts and verification.
- `final_processing_seconds`: final freshness, deduplication, result construction
  and diagnostics bookkeeping.
- `total_seconds`: the service duration including setup; durations are monotonic
  observations, not timestamps. Final timer-model assignment/return is outside the
  measured interval.

When tracing is requested, the destination adapter supplies these counters to
`AgentTrace.record_tool()` in a separate optional `diagnostics` field, next to the
existing sanitized `result`. They never enter the LLM's `function_call_output`.
The histogram uses a finite reason allowlist, and snapshots omit raw candidates,
patterns, request URLs and credentials. Only bounded counters/timings are added;
the existing request/round limits still bound execution. The context clears this
side channel on every tool call, including rejected calls, to prevent stale
diagnostics. Tracing is still disabled by default and answers still return strings.

### Chronological-prefix stopping (19C.3)

The service first constructs and sorts the entire bounded candidate window by
best available departure time: estimate preferred, otherwise schedule, stable
provider order for ties, untimed records last. It classifies invalid/untimed
records and groups all occurrences by stop/run/scheduled UTC timestamp before
requesting patterns. Identical duplicates are excluded once; conflicting
occurrences all remain unknown, even if a changed estimate sorts one conflict
far later. Known duplicate/conflict records no longer consume pattern requests
or artificial cache hits. The request-local cache key is otherwise unchanged.

It then verifies eligible candidates in chronological order. Once the requested
number of confirmed upcoming matches exists, it finishes the cutoff's tie group
and stops before a strictly later unchecked candidate. Earlier/tied failures and
untimed records remain explicit unknowns. These cannot be repaired by checking
strictly later services, so they do not force wasteful later lookups. If the
requested count is not filled, processing continues to the same candidate and
pattern budgets. There are no label-based shortcuts, retries, concurrent requests
or cross-request caching.

Freshness is checked after pattern processing and at the proposed return boundary.
Past records are excluded using the same best-time rule. If the final check loses
selected matches, processing resumes at the saved cursor with the same cache and
remaining budget, then checks freshness again. No previously fetched board is
replayed, and no pattern is retried. This loop is bounded by the candidate cursor
and fixed request ceiling. Pattern-stage durations include intermediate freshness
checks; final-stage durations aggregate all boundary checks, including a check
that triggers replenishment.

Additional metadata/trace fields:

| Field | Meaning |
| --- | --- |
| `algorithm_version` | `chronological_prefix_v1`, distinguishing new execution contracts from historical scans |
| `patterns_verified` | Served/not-served verification outcomes before freshness exclusions; fetched but inconclusive patterns are excluded |
| `intentionally_unchecked` | Final eligible unknowns with `prefix_not_checked`, distinct from `pattern_request_limit` skips |
| `matches_lost_to_freshness` | Previously confirmed eligible records excluded as past during intermediate/final freshness checks, counted once |
| `freshness_restarts` | Final boundary checks that cause the same search to resume for replacement matches |
| `ordering_confidence` | `resolved_within_window`, `unresolved_within_window`, `insufficient_matches` or `unavailable` |
| `source_coverage` | `limited` when the candidate window is capped/truncated, otherwise `unknown`; never a global completeness claim |

Diagnostics add `eligible_prefix_skips` and retain all unknowns in the reason and
ordering histograms. Intentionally unchecked later records are unknown, never
confirmed non-matches or API failures. A fulfilled resolved prefix can have later
unknowns and `status=ok`; an unresolved prefix or exhausted coverage still yields
`partial`. A full candidate window can therefore be `partial` for source coverage
while its returned ordering is resolved. `patterns_fetched` and attempts remain
separate from `patterns_verified`. Cache hits count actual reuse, not pre-excluded
duplicates. Existing candidate/request budgets and HTTP lifecycle are unchanged.

The destination adapter now passes ordering evidence to the existing passenger
wording helper. It mentions earlier/tied/untimed gaps precisely and later gaps
when the count is short. A filled prefix with only later intentional skips no
longer receives an earlier-unverified-train warning. It still scopes ordering to
retrieved services and preserves limited/unknown wider coverage. Agent guidance
uses that supplied interpretation rather than treating every unknown as earlier.

### Opt-in Streamlit diagnostic downloads (19C.5)

The collapsed sidebar **Developer diagnostics** section contains **Capture agent
diagnostics**, off by default. Only a submitted nonblank chat question calls the
agent. When capture is on, Streamlit creates a fresh existing `AgentTrace` and
passes `trace=...` to `answer_question_from_env()`. Successes and controlled
`AgentError`, `PTVRequestError` and `ValueError` failures produce a capture. Error
messages/SDK diagnostics are never copied. When capture is off, the agent receives
the same arguments as before and no collector is created.

`streamlit_diagnostics.py` wraps the existing `AgentTrace.as_dict()` snapshot;
it does not record tools or implement a second tracing engine. `diagnostic_snapshots`
in `st.session_state` contains the latest five JSON-compatible captures, not live
collector objects. Request IDs are UUIDs and capture timestamps use the aware
`Australia/Melbourne` timezone, including DST. No trace is automatically written
to disk, cloud storage, logs or an external monitoring service.

Export schema version 1 contains:

| Field | Meaning |
| --- | --- |
| `request_id`, `chat_turn` | A unique capture ID and the corresponding current-conversation user/assistant pair |
| `captured_at_local`, `timezone` | Capture-completion timestamp with Melbourne offset and explicit zone name |
| `status`, `error_category` | Agent call returned / controlled failure, plus an allowlisted error category; tool failures remain visible inside completed answers |
| `question`, `final_answer`, `text_policy` | Text fields are deliberately `null`; policy explains the omission |
| `trace` | Existing sanitized trace status, safe error code and ordered tool executions |
| `trace_details_omitted`, `trace_omission_reason` | Explicit disclosure when size/serialization limits remove additional detail |

`trace.tool_calls[*].arguments` contains validated execution arguments, including
stop IDs and limits. It does **not** contain the original raw model argument JSON
or rejected invalid input. `result.search_metadata`, returned service records and
the existing separate `diagnostics` retain received/eligible counts, matches
returned, pattern attempts/fetches/cache hits, reason histograms, relative unknowns,
intentional skips, window limitations, timings and final service status. Missing
fields remain absent or `null`; the exporter never supplies made-up defaults.

Arbitrary questions and answers may contain private information that credential
regexes cannot recognize. They are omitted rather than retained as supposedly
safe prose. Free-text tool `query`/`line_name`, query-echo `clarification` and long
notice `description` fields are also omitted from this UI export. Remaining trace
strings reuse existing credential/URL redaction, including a correction that
removes complete Authorization header values rather than leaving an unconfigured
Bearer/Basic token behind. Original chat messages and agent answers are unchanged.
Public transport identities and structured service facts remain available.

Each serialized capture is capped at 128 KiB. Oversized transport details are
removed first while keeping validated arguments, result metadata and destination
diagnostics. If that still exceeds the cap, or cannot serialize as strict JSON,
`trace` becomes `null` with an explicit omission reason. No omitted board is
replaced with an empty departures list. These are export safeguards, not changes
to retrieval, matching, tool schemas, model instructions or passenger formatting.

Selecting a capture permits an explicit **Download sanitized trace** JSON download.
The native download button uses `on_click="ignore"`; selection/toggle changes and
ordinary reruns do not submit chat input. The first-question layout rerun also
retains one capture without re-executing the request. Turning capture off clears
snapshots/selection. **New conversation** clears them alongside chat/preferences,
keeps the diagnostic toggle preference and leaves unrelated session keys alone.
Other browser sessions have independent settings and snapshots. Already downloaded
files are under the user's control and are not deleted by a reset.

To diagnose a short answer, select its chat turn and compare the visible answer
with the downloaded validated `limit`, `matches_returned` and actual board records.
The UI test deliberately displays one scripted service while the tool returns two
for limit three, demonstrating that this evidence survives. Because free-form
answers are omitted, the export alone cannot establish what prose was displayed
after the chat has been cleared. Inspect both before resetting. The implementation
does not parse Markdown or introduce automatic answer scoring.

### Destination-only full-buffer preselection (19C.7)

Ordinary departure callers retain the original provider-order prefix, response
validation and enrichment behaviour. Destination retrieval supplies an internal
`record_selector` to the same departure service/client. The client receives the
same HTTP response (`max_results=20`, existing expansions), invokes selection on
the full raw departure array, then enriches only the chosen records. There is no
second client, larger upstream request, additional departure fetch or new endpoint.
Route-disruption fallback requests remain limited to selected records that need
them. Expanded station/context notices keep their existing handling.

`candidate_selection.select_destination_candidates()` validates each raw record
with the existing `Departure` model. For malformed records it separately validates
recoverable identity/time fields using the same Pydantic types. A bad estimate
never silently falls back to the schedule. Valid estimates take precedence over
schedules; valid timestamps are aware UTC instants. Raw validation errors and
payloads are never retained in diagnostics.

Before truncation, the selector checks identities across the entire received
buffer using `(stop_id, run_ref, scheduled UTC timestamp)`. Identical records are
deduplicated; conflicting identities are excluded from verification as unknown.
A malformed counterpart with a recoverable identity can also block a seemingly
valid record. A later conflict therefore cannot silently authorize an earlier
service. Truly unidentifiable malformed data remains explicitly uncertain.

Definitely past records are removed using the search's existing start-time
reference. Untimed, malformed, conflicting and otherwise unverifiable records
do not consume the 20 suitable verification slots, but their trusted effective
times (or unknown timing) and stable reason codes are retained internally.
Remaining suitable records are stably ordered by estimate, otherwise schedule,
then the earliest 20 are selected. Equal times preserve original source order.
No run destination, route label or direction label supplies stopping evidence.

The same stopping-pattern verifier, prefix loop, final freshness checks and
request-local cache operate on that selection, with at most 10 pattern attempts.
Freshness may replenish a prefix from the selected window; it never expands that
window into omitted records. Pattern parameters and service/date identity remain
unchanged. A record becoming past can therefore still produce a bounded shortfall.

#### Counter scopes and conservation

`diagnostics.preselection` is a `CandidateBufferDiagnostics` snapshot:

- `raw_records = parsed_records + malformed_records`.
- `raw_records = timed_records + unorderable_records`; timing here means a trusted
  effective timestamp, even when an unrelated field makes the record malformed.
- `usable_records = selected_candidates + timed_window_excluded`.
- The following dispositions partition every raw record exactly once:

```text
raw_records = past_excluded + duplicate_excluded + malformed_excluded
            + unverifiable_excluded + unorderable_excluded
            + selected_candidates + timed_window_excluded
```

`unique_identities`, `duplicate_records`, `conflicting_records` and
`conflicting_identities` describe observations across the full buffer. They are
not additional dispositions to add to that partition. `unorderable_outside_selection`,
`selection_cutoff_utc` and `tied_window_excluded` explain uncertainty at selection.
`coverage_scope` is `received_response_buffer`; `upstream_complete` is always false.
The version identifier is `chronological_buffer_v1`.

Existing `metadata` and top-level diagnostic candidate/duplicate/past counters
continue to describe the **selected verification stage**, so initial exclusions
now belong to `preselection` instead. `unknown_by_reason` remains the histogram
of final eligible selected unknowns. `outside_selection_unknown_by_reason` and
`metadata.outside_selection_unknowns` account for active omitted records, including
`candidate_window_limit` and `malformed_departure_record`. These two unknown groups
are disjoint. `outside_selection_became_past` reports omitted observations removed
by the final clock check; it is not another initial disposition.

Ordering diagnostics now combine both active groups, scoped to the received
buffer. An omitted untimed record can be earlier; an omitted cutoff tie is not
strictly later. Such evidence keeps ordering unresolved. Omitted timed records
strictly later than a filled result do not invalidate its known prefix. Without a
returned match, no cutoff is invented. Global timetable completeness remains
unestablished, including when all received records were inspected.

The destination adapter adds outside-selection unknowns when requesting the
existing passenger limitation wording. Agent instructions, tool schemas, other
tools, service labels, conversation semantics and Streamlit controls do not change.
Existing trace allowlists retain the new fixed counters and reason histogram;
neither full buffers nor raw invalid records enter the trace or LLM context.

For live validation, use the existing opt-in Streamlit capture and inspect
`preselection.raw_records`, `selected_candidates`, the disposition partition,
both unknown histograms and full-buffer ordering. Recheck Richmond → Blackburn
(one and three services), Bayswater → Ringwood and Flinders Street → Blackburn.
Expect possible remaining incomplete-pattern and budget uncertainty. Verify one
departure request, the unchanged 20-result upstream parameter, no more than ten
pattern attempts and unchanged ordinary-departure behaviour. Separate live timings
from the controlled benchmark costs; this increment makes no live speed claim.

### Incomplete-pattern evidence diagnostics (19C.8)

The verifier still has exactly three `unknown/incomplete_pattern` return paths.
`incomplete_pattern_evidence.describe_incomplete()` observes an already selected
verdict; it does not choose a verdict, fetch data or relax a completeness check.
All existing public reasons and served/not-served/unknown decisions are preserved.

| Phase | Diagnostic flags | Actual evidence condition |
| --- | --- | --- |
| `departure_fields` | `missing_departure_stop_id`, `missing_departure_sequence`, `missing_departure_run_ref`, `missing_departure_route_id` | Any returned departure lacks the corresponding required field. All missing-field flags are retained. |
| `skipped_stop_identifiers` | `missing_skipped_stop_id` | At least one skipped-stop entry has no stop ID. This flag is also retained if departure-field validation fails first. |
| `negative_completeness` | `missing_run_metadata` | No expanded run object is available to support a negative conclusion. |
| `negative_completeness` | `missing_run_ref`, `missing_run_route_id`, `missing_run_route_type`, `missing_final_stop_id` | An available run object lacks one or more fields required by the existing negative-completeness predicate. A wholly absent run is counted once as missing metadata. |
| `negative_completeness` | `final_stop_not_last_departure` | The supplied final stop differs from the last ordered departure record. This alone does not establish why coverage differs. |
| `negative_completeness` | `trailing_skipped_stops` | The last ordered record still describes skipped stops beyond it. |
| `negative_completeness` | `missing_stop_expansion` | Expanded stops are absent. An empty expansion instead produces a coverage mismatch. |
| `negative_completeness` | `expanded_stops_missing_accounted_ids`, `expanded_stops_include_unaccounted_ids` | The expanded-stop key set respectively omits served/skipped IDs or includes IDs unaccounted for by the records. Both flags can apply. |
| `negative_completeness` | `missing_expanded_stop_id`, `missing_expanded_stop_route_type` | An expanded stop lacks its ID or transport mode, required for complete negative evidence. |

Explicit run/route/mode/stop identity conflicts retain `run_identity_mismatch`;
missing boarding records retain `boarding_stop_missing`. Empty patterns, ambiguous
sequences, repeated stops, boarding-anchor mismatches, access flags and API errors
also retain their existing separate reasons. None is relabelled incomplete.

Positive evidence of a valid destination stop after boarding still does not require
optional terminal/expansion completeness metadata. For a structurally incomplete
pattern, the observer records `positive_stop_pair_observed` only if unique, known
boarding and destination sequences show that order. This is an observation, **not**
a served verdict. Otherwise it records `stop_pair_not_established`. The final
completeness branch records `negative_completeness_required`, identifying an
inability to prove absence/before-boarding/skipping rather than a positive match.

`DestinationVerification.incomplete_evidence` is excluded from normal model
serialization. `build_diagnostics()` aggregates it into the optional
`diagnostics.incomplete_pattern_evidence` object:

```json
{
  "scope": "all_selected_candidate_outcomes",
  "candidate_outcomes": 2,
  "annotated_outcomes": 2,
  "subreason_counts": {"missing_departure_sequence": 2},
  "phase_counts": {"departure_fields": 2},
  "evidence_context_counts": {"stop_pair_not_established": 2}
}
```

The scope includes checked candidates that subsequently became past; the existing
`unknown_by_reason` still counts only final eligible candidates. Subreason totals
can exceed candidate totals because conditions overlap. Old/unannotated incomplete
outcomes increment `candidate_outcomes` but not `annotated_outcomes`; no missing
evidence is reconstructed. With no incomplete outcomes the optional object is null.

AgentTrace accepts only fixed taxonomy keys with nonnegative integer counts, and
existing Streamlit exports carry this same summary without UI changes. No raw
patterns, individual evidence records, credentials, URLs or SDK diagnostics are
added. Existing export size/session limits remain in force. Diagnostics remain
outside the LLM tool result; tracing adds no model-input tokens. The historical
live incomplete results cannot be assigned these subcauses without new captured
evidence. Successful HTTP parsing alone does not establish pattern completeness.

### Opt-in conditional pattern policy (19C.9)

`DestinationRequestPolicy` is a small immutable server-side configuration in
`destination_policy.py`. `fixed10` remains the default; `conditional15` can open
five more pattern attempts inside the existing search. `agent_tools` reads the
policy only for the destination tool after both station IDs are validated. No
policy, time or request-budget argument is added to any LLM schema. Other tools,
model instructions, station resolution, conversation state and UI are unchanged.

| Setting | Default | Accepted values |
| --- | --- | --- |
| `HOPWISE_DESTINATION_PATTERN_POLICY` | `fixed10` | `fixed10`, `conditional15` |
| `HOPWISE_DESTINATION_EXTENSION_SECONDS` | `5` | Finite seconds from `0.1` through `10` |

The existing application loads `.env`; the policy reader does not load files or
credentials. Invalid values fail before any destination HTTP call and produce
the existing controlled tool error without echoing configuration text. They
never silently enable extra requests. `.env.example` keeps `fixed10`; the real
local `.env` is not modified by this increment.

Direct Python callers can pass
`request_policy=DestinationRequestPolicy("conditional15", 5)` to
`get_departures_to_destination()`. Configured policies require the initial
`max_pattern_requests=10` and at most 20 selected candidates; conflicting overrides
are rejected. Existing callers omitting `request_policy` retain their explicit
fixed-budget interface, including offline 19C.8 comparisons. The default path is
tested for exact model equality with explicit `fixed10` on all 17 budget cases.

After the tenth uncached attempt, a new request can open the extension only when
there are fewer confirmed upcoming matches than requested, an eligible unattempted
candidate remains in the selected window, and monotonic time remains. Departures
are not fetched again. The same ordered cursor and request-scoped pattern cache
continue. A failed lookup consumes an attempt and is cached; cache hits consume
no request budget. The absolute ceiling for `conditional15` is 15 attempts.

An earlier unknown or an unfinished tie group alone cannot open the extension
once the count is fulfilled. Once legitimately opened, the existing cutoff-tie
rules still apply, within the remaining request/time budget. Positive, negative
and unknown pattern decisions remain unchanged. No route/terminus heuristic is
introduced. Final freshness filtering can resume the same search to replenish
expired matches. If final expiry makes previously deferred cutoff ties relevant,
only those unattempted rows are reconsidered in order; verified/failed requests
are never retried. Duplicates and conflicts remain subject to the original checks.

**Time semantics:** the allowance is measured with `perf_counter` from service
entry, including initial retrieval and initial verification. It gates only the
additional requests; the first ten retain their existing behaviour. An already
slow initial search therefore cannot acquire another five slow lookups. Before
each extra request, the loop refreshes upcoming eligibility and checks
`remaining = service_start + allowance - monotonic_now`. If nonpositive, it starts
no further HTTP lookup. For a permitted extra request, all HTTPX phase timeouts
(connect/read/write/pool) are capped at the remaining allowance.

This is **not a strict end-to-end deadline**. HTTPX phase timeouts are not a total
wall-clock limit, and parsing, authentication/client setup, multiple network phases
or a response delivering data in small chunks can run beyond the window. A mock
transport may ignore timeouts altogether. The next extra request is still denied
after an overrun. The first ten keep their normal ten-second phase timeouts, so
the entire original search can also take longer than five seconds. There are no
threads, concurrent retrieval, background cancellation or cross-request caches.

The provisional five-second issuance window is smaller than one existing
ten-second HTTP phase timeout and accommodates the controlled fast scenario
(3.5 seconds for ten requests; 4.75 for fifteen). The repository contains no
trustworthy persisted live latency samples for calibration; those synthetic
figures are not live measurements. Keep the feature opt-in and collect live
duration/timeout traces before changing the default or tuning the allowance.

`PTVTimeoutError` is a sanitized subclass of `PTVRequestError` with the existing
network-error message. Only additional requests use the shorter timeout override.
During the first ten, timeout outcomes retain `pattern_unavailable`. An additional
request timeout closes further extension requests and records `pattern_time_limit`,
as does allowance exhaustion before a request. Neither condition becomes a PTV
outage or a confirmed non-match. Safely upcoming confirmed services are returned;
remaining unknowns and candidate-window limitations feed the existing passenger
warning formatter. Cancellation exceptions still propagate without another call.

`diagnostics.pattern_budget` is an additive, bounded trace summary containing
configured policy, initial/maximum limits, initial/additional/total attempt counts,
trigger/skipped/end reasons, the time-limit flag, confirmed counts before/after
extension, freshness losses, remaining unknown counts by reason and total service
duration. The before count is null when no extension opens; the after count is
the final confirmed upcoming count, which can exceed the returned count in ties.
Older low-level explicit-budget benchmarks use `configured_policy=explicit_fixed`.
Remaining unknown counts include eligible selected and outside-selection records;
intentional later skips are not automatically relevant to the returned prefix.

This summary passes through AgentTrace's allowlist into existing Streamlit
downloads. It adds no raw patterns, configuration secrets, signed URLs, SDK error
text or per-record logs. It remains outside the LLM result; pre-existing search
metadata fields retain their established interface. Existing 128 KiB export and
five-capture session limits are unchanged. Tracing is still off by default.

For a future deliberate live check, use a separate local shell/session:

```powershell
$env:HOPWISE_DESTINATION_PATTERN_POLICY = "conditional15"
$env:HOPWISE_DESTINATION_EXTENSION_SECONDS = "5"
uv run streamlit run streamlit_app.py
```

Enable developer diagnostic capture and manually try Richmond–Blackburn with
counts one and three, Flinders Street–Blackburn with count two, and
Bayswater–Ringwood with count one. Compare attempts, extension reasons, timings,
freshness losses and earlier/tied uncertainty against fixed10 at similar times;
changing live boards cannot be treated as a controlled performance benchmark.
Do not interpret count fulfilment as proof of globally earliest service.

Rollback: set the policy to `fixed10` or remove the optional settings, then
restart Streamlit so its process environment is refreshed. No data migration or
conversation reset is required. This implementation did not perform live checks
or enable the opt-in setting globally.

### Passenger answer and notice presentation (20A)

The transport service already separates ID-associated disruptions from contextual
and route notices. The verbosity problem was downstream: `_board_output()` sent
every record to the model, the original relevance annotations considered only the
boarding stop, contextual records had no departure-time reference, and instructions
asked the model to keep unclear associated warnings visible. A broad route-linked
Southern Cross access notice could therefore recur even on Richmond–Blackburn
answers. Streamlit simply renders the final Markdown; it does not select notices.

`departure_notices.select_departure_notices()` is a presentation-only helper called
by the existing tool serializer. It reuses `assess_disruption_relevance()` and a
public wrapper around the existing explicit topic/access hints. The wrapper gives
an explicitly typed cancellation/bus/major-delay topic precedence over mixed access
titles; standalone line-disruption annotations keep their existing behaviour.
No API calls, matching rules, train lists, date calculations or service budgets
change. Source notices and their original relevance annotations remain intact.

The new `board.passenger_notice_selection` contains `main`, `on_request` and
`all_clear_supported: false`. Each item references an original notice with its ID,
source array location, source categories, actual associated run references and
per-departure assessments. Departure indexes distinguish occurrences even if run
references repeat. Records with an ID are selected once; records without IDs remain
separate rather than being incorrectly merged. All original descriptions, dates,
statuses, associations and unresolved IDs remain in the existing arrays.

Rules are evaluated in this order for each returned service:

| Category | Evidence and default presentation |
| --- | --- |
| `general_notice` outside bounds | The departure is before/after both supplied date bounds. Keep the notice and association available, without putting it in the ordinary departure summary or asserting definite non-impact. |
| `journey_relevant` | An explicitly listed boarding or requested-destination stop, date-window overlap and no explicit route conflict, plus a service topic/material access restriction. A directly associated unclassified notice with this same stop/date evidence is also retained, so unknown topic vocabulary does not silently hide a potentially important warning. Keep it prominent and brief. |
| `serious_uncertain` | A cancellation, replacement-bus or major-delay topic has a direct association, endpoint match or returned-route match, but precise impact is not established. This includes linked alerts about other stops and conflicting route evidence. Material access restrictions with an endpoint match or unspecified locations also remain when related. Associated service-change notices with matching/unspecified endpoints remain cautious. |
| Other `general_notice` | General access/maintenance without a material restriction, explicit other-station access notices, or association/location evidence insufficient to establish journey relevance. Keep for explicit broader-detail requests. |
| `contextual` | Other broad or unestablished scope, including a severe-sounding title with only other-route/other-stop evidence and no departure association. Keep for explicit broader-detail requests. |

Missing stop/date data remains unknown. Serious linked alerts are retained under
that uncertainty. An endpoint/date match establishes relevance, **not** that a
specific train is cancelled, delayed or affected: every item has
`impact_confirmed: false`. Route matching never creates an ID association.
Dates use the existing estimate-first reference and inclusive bounds; free-text
overnight hours are not parsed into operating windows. Broad machine bounds do
not mean continuous work throughout those hours. An empty board can retain a
serious endpoint warning without inventing a departure reference.

For ordinary departure answers the model is instructed to use `main`, rather than
automatically append an access/context paragraph. Journey-focused "any disruptions?"
questions still prioritise this list. Explicit broader-notice requests can use
`on_request` and the unchanged raw records with clear scope caveats. Selection
never supports an all-clear, and the model must not present a route notice as proof
about every train or infer that an omitted warning means normal operation.

The concise answer contract is one origin/destination heading, compact service
items in the returned chronological order, prominent supplied service labels,
labelled estimate/schedule, known platform, supplied delay wording and confirmed
destination stop. A missing estimate is acknowledged; unavailable/neutral delay
comparison sentences need not repeat the same fact. Search limitations appear once,
followed by important main warnings. Arrival times, missing values, causal impacts
and global completeness are never invented. The existing time formatter, delay
maths, passenger warnings and destination verification are unchanged.

Trace collection and Streamlit rendering are unchanged. Existing sanitized traces
still retain the original notice evidence and associations; the new selector is
in the full tool output and answer-quality reports, without changes to the trace
allowlist. No new widget, departure card, tool argument, service request or memory
state is introduced. Production remains fixed10 by default.

Illustrative synthetic before/after (not a measured real-model response):

```text
Before:
Richmond to Blackburn, estimated 11:02 am, scheduled 11:01 am, platform 9.
Also: Southern Cross lift maintenance ... general station-access works ...
[repeated broad-context explanations]

Intended default answer:
Richmond → Blackburn — services checked
Belgrave service
11:02 am (estimated) | Platform 9
Scheduled 11:01 am | About 1 minute late (estimated).
Confirmed to stop at Blackburn.

When supported at the boarding station, also retain:
Step-free access to Richmond platform 9 is unavailable; ask staff for assistance.

When a serious associated alert has incomplete scope, retain cautiously:
Replacement buses are reported; their effect on this service is unconfirmed.
```

This is a conservative focus policy, not semantic understanding of arbitrary
notices or proof of physical impact. Topic/access hints can miss unfamiliar wording;
general notices remain available and are never labelled harmless. Only endpoints
and existing associations/routes are used, not an inferred journey path. Real-model
wording, notice priority and brevity still require controlled live review; no live
OpenAI/PTV calls were made in this increment.

### Structured departure presentation bridge (20B.2)

`agent_presentation.py` defines immutable Pydantic presentation models and an
optional caller-owned `PresentationCollector`. It captures existing validated tool
results, not model-written Markdown. The bridge retains the string-return API;
its Streamlit integration is described below.

Both agent entry points accept an optional `presentation` keyword. Existing callers
omit it and retain their string-return API. Application usage is:

```python
from agent import answer_question_from_env
from agent_presentation import PresentationCollector

presentation = PresentationCollector()  # Create one for this turn only.
answer = answer_question_from_env(question, presentation=presentation)
snapshot = presentation.snapshot        # DepartureSnapshot or None; answer is str.
payload = snapshot.model_dump(mode="json") if snapshot is not None else None
```

The existing `execute_tool(..., on_result=...)` observer receives validated
arguments and the existing result. The agent forwards those to the collector with
the current `ToolContext`; the collector reads station identities from
`resolved_stations` and checks the ordinary origin against `known_stop_ids`.
It does not search for names or fetch transport data. Presentation capture works
without ConversationState or AgentTrace and independently of the developer toggle.
Only the existing pure redaction utility is reused, not trace data or collection.

`answer_question()` now has a thin publication/exception boundary around its
unchanged tool loop. The loop's prompts, schemas, responses, call IDs and result
content are unchanged. The shared observer retains existing conversation updates
and trace recording. It stages a presentation view as an additional side effect,
without modifying the source dictionaries. No view is sent back to the LLM.

Snapshot contents:

| Field/group | Meaning |
| --- | --- |
| `board_type` | `ordinary_departures` or `destination_matches`, determined by the executed Python tool name. |
| `origin`, `destination` | Validated stop IDs/names from ToolContext; destination is absent for ordinary boards. |
| `retrieved_at_utc` | Existing ordinary retrieval timestamp or destination verification timestamp, timezone-aware and normalized to UTC. No new clock is sampled. |
| `requested_count`, `status` | Accepted count and existing destination `ok`/`partial` status; ordinary successful lookups are `ok`, including an empty returned board. |
| `services` | Frozen tuple in exactly the tool's returned order; no sorting, slicing, merging or filtering. |
| Service fields | Supplied service label and PTV destination name; original UTC schedule/estimate, platform, delay seconds/status and passenger time/delay descriptions. No label, estimate or delay is invented or recalculated. |
| `confirmed_destination_stop_id` | Populated only for rows in a successful destination tool's already confirmed matches, never from the PTV service label. Always absent on an ordinary board. |
| Disruption IDs | Preserve `None` versus an empty ID tuple and the separate authoritative `unresolved_disruption_ids`. IDs intentionally excluded from the main notice list are not automatically unresolved. |
| `passenger_search_description` | Existing destination-search qualification, copied unchanged apart from credential/URL redaction. No destination-search warning is fabricated for ordinary boards. |
| `search_presentation` | Frozen, typed coverage caption and important-information warning derived from existing structured evidence. The detailed search description is retained internally. Optional for legacy snapshots. |
| `notices` | Only records selected by 20A's `main` list, with status/date bounds, category/reason, actual source categories/associations and per-service assessments. |
| `all_clear_supported` | Always false; an empty main notice list does not establish normal operation. |

Main notice references are resolved through the known associated/contextual/route
arrays using an explicit lookup, never `eval` or Markdown parsing. Broad `on_request`
notice bodies are not republished. A serious route/context warning deliberately
selected into `main` remains, with its original association scope and uncertainty;
`impact_confirmed` stays false. Missing or inconsistent main notice references
suppress the entire view rather than silently dropping an important warning.

Pydantic validates the small view models; frozen nested models and tuples prevent
later context/result mutations from changing historical snapshots. `model_dump_json()`
and `model_dump(mode="json")` produce serializable data, including aware timestamps.
Explicit projection excludes raw pattern payloads, search diagnostics, budgets,
config/SDK objects, credentials and source URLs. Allowed text fields use the existing
credential/URL redactor. No raw validation errors are logged or returned to users.

Publication/rollback rules are deliberately conservative:

1. Each invocation resets the supplied collector before validation, removing any
   previous published or provisional snapshot. Prefer a new collector every turn.
2. Exactly one eligible successful departure board may be staged. Station IDs must
   match the validated context, arguments and result. A legitimate partial/empty
   destination result can be staged if it carries its existing qualification.
3. Any tool failure, invalid arguments, unresolved station search, unknown/ambiguous
   line or inconsistent presentation input invalidates capture for the entire turn.
   Successful recovery later in the same turn still returns the normal text but
   intentionally does not restore the snapshot.
4. A second departure board invalidates capture even if its arguments are identical.
   There is no guessing which lookup the final answer used and no board merging.
5. Only normal agent completion publishes the staged view. Deterministic clarification
   exits discard it. Exceptions, cancellation, incomplete/empty model responses and
   round-limit failures discard it; SDK cleanup failures at the environment entry
   point also revoke publication. Existing exceptions and answer strings remain intact.
6. Expected projection/schema errors are contained in the collector: they mean no
   snapshot, not a changed agent answer or an extra tool/LLM request.

This collector represents available data, not the intent of the final question.
A station-disruption question may legitimately retrieve a departure board; a
standalone line-disruption lookup does not create one. Snapshots are retrieval-time
records, not live boards, transport caches or conversation memory. Do not feed them
back as current evidence on follow-ups. Create separate collectors for separate
sessions/turns; concurrent sharing is unsupported. Sequential accidental reuse is
reset safely, while a separately retained immutable snapshot remains historical.

### Per-message Streamlit train details (20B.3)

`streamlit_app.py` creates a fresh `PresentationCollector` inside the submission
handler, independently of diagnostic capture. Only after a successful agent return
does it save `collector.snapshot.model_dump(mode="json")` as the optional
`departure_view` field beside that assistant message's unchanged `role` and `content`.
The collector itself is never stored in session state. A failed, ambiguous or
competing-board turn has no view, even when an earlier turn has one.

On rendering, the app validates the saved JSON through `DepartureSnapshot`.
Messages without a valid view keep ordinary Markdown/error rendering. Since
20E.1, valid nonempty departure views render cards directly, without tabs. Since
20E.2, the original agent text stays stored but is not automatically duplicated
in an expander alongside a covered board. Empty
boards retain conversational rendering plus check time and structured warnings.
If another tool contributes material outside the board (for example line
disruptions), an additive collector coverage flag selects full-answer rendering
with snapshot context instead; projection/publication and the string API remain unchanged.

`streamlit_cards.py` renders only the saved model using bordered native containers.
It reuses `passenger_time()` with the original retrieval timestamp for Melbourne
time/date/DST formatting, without reading a new clock. Estimates are prominent,
schedules remain labelled and missing fields stay unavailable. Compact badge
wording uses existing delay seconds/status and shared display rounding, without
recalculating timestamp differences. Source service order is preserved.
Ordinary boards make no destination-stop claims; destination boards display only
the already verified returned matches and their existing search qualification once.

Only the snapshot's 20A main notices are shown. Their warning titles/descriptions
are visible without expansion; supported journey relevance and potentially serious
uncertain impact have distinct labels. Original notice status is preserved, and
neither category establishes a specific train delay/cancellation. Unresolved notice
IDs receive an availability warning; an empty selected list produces no all-clear.

Each board shows its original check date/time and says it is a snapshot that is not
automatically refreshed. Reruns and diagnostic controls only render
saved data; they do not call tools or change previous messages. New conversation
clears the messages and attached views together, with existing preference and trace
reset behaviour preserved. Independent Streamlit sessions retain separate histories.

The primary area has one departure list. Cards are not
an independent live board. Browser/mobile layout and light/dark presentation
should be inspected manually; long selected warnings remain visible outside expansion.

### Compact Train details layout (20B.4)

The renderer uses a small native container gap and two wrapping columns for the
prominent departure time and platform. Service identity stays immediately below;
labelled schedule and verified destination stop use normal-size text, with a
compact delay badge. No underlying timing difference is recalculated. Missing estimates retain the scheduled heading and explicit
unavailability message; missing platforms and labels retain neutral fallbacks.

The board header counts the actual displayed rows: destination boards say
"confirmed trains", while ordinary boards say "departures shown". These
counts make no global completeness or earliest-service claim. The original
snapshot check date/time shares one compact line with the count. The estimate
explanation and no-automatic-refresh message form one footer below the cards.
Zero-delay badges are omitted; both source timestamps remain visible.

Routine search qualifications use one neutral caption from `search_presentation`,
without technical earlier/same-time/later or source-window wording. Important
unavailable-information warnings remain prominent. The original qualifications
and diagnostic distinctions remain internally available; no passenger-text
parsing or search/ordering changes are introduced.
Main notices retain visible titles, full descriptions, original status and the
journey-relevant versus serious-uncertain distinction in a compact warning block;
no material selected warning text is moved behind an expander. The 20E.1 single
response view replaces the earlier tab layout; message content, diagnostics and backend behaviour are preserved. Native
column stacking is enabled for mobile; visual fit still needs browser inspection.
The 20E.2 header/favicon use unchanged local owner-supplied PNG assets. Broader
`on_request` notice expansion into cards remains deferred. 20H.2 carries an explicit
per-turn `response_intent` from the question or pending clarification through
`PresentationCollector` to the saved assistant message. A journey-disruption
answer is rendered visibly above a covered single board. Once usable cards are
staged, the final model instruction requests only the disruption explanation,
including relevant on-request details and uncertainty, without duplicating the
train list. Mixed-tool/empty/error paths keep the existing full-text fallback.
Projection and publication rules, source main-notice selection and the string-return
agent interface are unchanged; no additional retrieval or model request is added.

### Evidence-based passenger direction labels (20D.2)

`departure_presentation.service_description()` is the single deterministic formatter
used by `_board_output()` for ordinary and destination boards. It preserves the
original departure's `destination_name`, `route_name` and identifiers. Tool records,
sanitized traces and immutable presentation rows receive the same `service_label`,
`line_label`, `travel_direction`, `direction_label`, `direction_evidence`,
`direction_reference_version` and `reported_final_stop_name`. Streamlit's renderer
and layout are unchanged: they display the saved label directly.

The only new reference is [city_direction_reference.json](../data/city_direction_reference.json),
version 0.1.0, reviewed 29 November 2026. Its source is Transport Victoria's
[City Loop and Metro Tunnel station guidance](https://transport.vic.gov.au/help-and-support/other-public-transport-help/city-loop-and-metro-tunnel-stations).
It identifies five named CBD stations, not an ordered rail network. No numeric
PTV direction ID, route ID, branch order or advertised destination implies direction.
Metro Tunnel station names are explicitly outside this reference's coverage.

Destination candidates retain a reference to their already fetched stopping pattern
in an excluded internal field. This adds no HTTP calls, does not change the cache
key or budgets and does not serialize complete patterns into tools, traces or
snapshots. The existing pure `verify_destination()` checks run/route/direction
identity, boarding time and served-stop ordering; the presentation helper reuses it
without changing any requested-stop verification outcome.

| Evidence | Direction and passenger label |
| --- | --- |
| Validated suburban boarding record and a served CBD stop later in the same run, without observed CBD stops before boarding | `cityward`; `<PTV line name> line · Towards city` when a line name is provided. An onward city stop can establish direction even when the endpoint remains unverified. |
| A validated CBD stop before boarding and a verified onward non-CBD stop matching the advertised destination | `outbound`; `<PTV line name> line · Towards Belgrave`, Lilydale or the supplied supported name. |
| Fully accounted PTV run endpoint matching the advertised name, without sufficient cityward/outbound evidence | `unknown`; `To Ringwood`, for example. This identifies the reported run endpoint, not the physical train's eventual terminus or actual operation. |
| Ordinary boards, unknown identity/order, ambiguous station names, city stops on both sides, CBD boarding or Metro Tunnel evidence | `unknown`; `Destination shown by PTV: Parliament`, for example. Missing advertised names stay missing unless independent direction evidence supports a label. |

Endpoint reporting requires the existing verifier's complete negative self-stop
case at the boarding occurrence, followed by positive service of the reported final
stop. A requested-stop positive alone never supplies endpoint completeness. A
short-working Bayswater–Ringwood run without any city evidence can therefore be
labelled `To Ringwood` while its cityward/outbound classification stays unknown;
no undocumented corridor order is filled in. A route name is kept separate from
the advertised destination, so shared corridors need not share one destination.

The helper does not determine City Loop routing, physical headsigns, guaranteed
operation or continuation beyond a PTV run boundary. In particular, `Towards city`
does not imply a Loop traversal, direct travel to Flinders Street or confirmation
of any additional passenger stop. Agent instructions preserve the supplied direction
and those distinctions. Only the unchanged destination tool's returned matches
provide requested-stop confirmation.

Presentation fields have backward-compatible defaults; old JSON snapshots retain
their original labels and are never reclassified during rendering. Updated tests
change only the intentional label-format assertions. Existing golden datasets,
fixtures, scoring rules, scripted answers and saved results are preserved. Their
scripted suites validate historical factual behaviour, not the real model's adoption
of the new labels. A focused direction-evaluation dataset is the next useful step.

### Passenger-friendly advertised-name fallbacks (20D.3)

The initial fallback in `service_description()` now uses familiar advertised
service names. The evidence-based cityward, outbound and reported-endpoint branches
are unchanged; the formatter does not promote a fallback into verified direction.

- A nonblank name matching the existing reference's Parliament, Southern Cross,
  Flinders Street, Flagstaff or Melbourne Central becomes `<name> (PTV destination)`.
- Every other nonblank advertised name becomes `<name> service`, including
  Belgrave, Lilydale, Glen Waverley and Sandringham. This is a service-identification
  convention, not a new geographic classification or independently verified terminus.
- Missing/blank destination names retain the existing `null` label fallback unless
  independent pattern evidence supplies a direction description. Missing route
  names are not filled from the advertised or passenger destination.

Matching ignores case and surrounding whitespace for presentation; original PTV
fields are preserved. No new station list, network order or routing inference is
introduced. Unknown or conflicting pattern evidence still yields unknown direction
even when the advertised service label is familiar. Ringwood–Bayswater can therefore
show `Belgrave service` without asserting outbound direction or termination.

The agent receives the same supplied label as the presentation snapshot, with
instructions not to turn advertised-name fallbacks into `Towards` or `To` claims.
Streamlit still renders stored labels directly. Historical `Parliament service`
and `Destination shown by PTV: Parliament` snapshots remain unchanged. New offline
tests exercise both historical formats and current tool/card consistency, with exact
request counts and preserved stopping-pattern verification, ordering and budgets.
