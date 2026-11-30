# Departure-time constraints

## Why the original follow-up failed

Conversation preferences previously contained origin, destination and count only.
Departure tools could request a station and limit, but no departure-time context
reached their services. The departures client sent `max_results` and expansions,
not `date_utc`, so PTV used its default current time. Destination search filtered
past services relative to the current clock; it did not implement a requested
future window. The stopping-pattern client's existing date parameter selected a
particular run occurrence and could not retime the initial departure board.

The official [PTV V3 departures documentation](https://timetableapi.ptv.vic.gov.au/swagger/ui/index)
defines `date_utc` as an ISO 8601 UTC request-date/time filter, defaulting to the
current time. That parameter is now passed for constrained departure searches.

## Supported interpretation

All passenger interpretation uses `Australia/Melbourne`, independently of the
host timezone. This increment supports explicit **departure start times**:

| Question fragment | Interpretation |
| --- | --- |
| `after 8pm today` | Strictly after 20:00:00, before the next Melbourne midnight |
| `after 7pm` | Today, only if 19:00 is still ahead; otherwise ask for a future date/time |
| `at 20:00` | From 20:00:00 inclusive, before the next midnight |
| `tomorrow morning at 9` | From 09:00 inclusive until noon tomorrow |
| `tomorrow at 09:00` | From 09:00 inclusive until midnight tomorrow |
| `at 12am tomorrow` / `at 12pm tomorrow` | Midnight / noon respectively |
| `show me two more` | Fresh bounded continuation after the displayed board, inside the retained window; see [20E.4](departure_continuation.md) |
| `next trains now` | Explicitly clear the previous time window |

A colon denotes 24-hour notation; bare hours above 12 are also unambiguous.
Bare `8` needs AM/PM or an explicit morning qualifier. Missing dates do not
silently roll over to tomorrow. Newly requested past times, unavailable exact
times, conflicting dates, unsupported ranges, relative durations, arrival-time
constraints and unsupported calendar/timezone expressions return a fact-free
clarification. Today/tomorrow are the supported dates in this increment; this is
not a general natural-language date parser. Use explicit AM/PM or `HH:MM`.

Time comparisons use the full precise timestamp. `after 8pm` excludes exactly
20:00:00 but can include 20:00:30, even though existing cards display minutes.
An available estimate takes precedence over the schedule. A service scheduled
19:58 and estimated 20:01 is eligible if returned; a service scheduled 20:03 but
estimated 19:59 is not. A missing estimate uses the schedule, labelled scheduled,
without manufacturing a prediction or delay.

Local wall times are round-tripped through UTC with both DST folds. Nonexistent
spring-forward times and repeated autumn times require clarification instead of
guessing. End-of-day/noon bounds are calculated as local calendar boundaries,
not fixed 24-hour additions. Month/year crossings and 23/25-hour days are tested.

## Data flow and ownership

1. Existing input/usage validation runs first. `departure_time.py` deterministically
   resolves a frozen, validated `DepartureWindow` with aware UTC start/end and a
   strict/inclusive boundary. Unsupported input returns clarification before any
   LLM or PTV request.
2. `ConversationState.departure_window` retains validated time intent, including
   while clarifying a missing station. Invalid time input does not overwrite it.
   State contains no timetable records. Station roles/IDs still use the existing
   fresh, unambiguous search-first path on every relevant turn.
3. Current window data and a dated Melbourne description are supplied to the
   agent. The existing four tool schemas stay unchanged: the model chooses tools,
   stations and count, while Python injects validated time context. A model cannot
   override it by inventing a `date_utc` argument; extra arguments remain invalid.
4. The services request PTV departures with `date_utc=max(window start, now)`. They
   do not fetch a current board first. Reusing a still-valid older window therefore
   retrieves fresh upcoming services, while an expired window asks for a new time.
5. Destination full-buffer selection applies the window before chronological
   truncation and pattern requests. Unknown timestamps retain uncertainty rather
   than becoming non-matches. Existing identity checks, verification, request-local
   caches, freshness checks, ordering and budgets remain in place.
6. Ordinary constrained boards also filter the full received buffer and sort by
   best available time before the requested slice. Missing/malformed time records
   are counted as unverifiable, with a visible qualification when applicable.
7. Tool results, sanitized traces and immutable presentation snapshots retain
   requested-window context. Cards show the dated requested-time description
   separately from the actual check time. Historical cards do not refresh.

Time-only, count-only and station-change follow-ups retain the window unless
replaced or explicitly cleared with `now`. Reset clears time, stations and count.
Standalone line-disruption lookups leave departure preferences unchanged.
Sessions have independent caller-owned state. `answer_question(..., clock=...)`
supports deterministic tests; existing FixtureTransport clocks also work through
the tool context. Normal callers need no new arguments.

## Coverage and limitations

The default remains 20 destination candidates and fixed10 pattern requests.
Out-of-window records do not spend pattern requests or candidate slots. There
are no extra discovery requests, pagination, polling, new endpoints or arrival
predictions. Disruption fallback requests retain their existing deduplication.

`tests/fixtures/departure_time_window.json` independently fixes the reported
18:05 check time and synthetic 18:19/19:09 records, plus boundary, early/late,
scheduled-only, incomplete-pattern and next-day records. Test station/route/run
identities are synthetic assignments, not a live station catalogue. The fixtures
deliberately return out-of-window data so tests verify local enforcement even
after a correctly retimed HTTP request.

PTV may omit services from its time-relative response, including potentially a
pre-boundary scheduled train with a later estimate. Hopwise can apply its rule
only to returned evidence. It does not claim exhaustive coverage or that a
confirmed match is globally earliest when earlier/untimed services remain unknown.
Empty source boards, out-of-window records, unverifiable candidates, budget
shortfalls and API failures remain distinguishable. An empty result does not
establish that no trains operate.

Scripted offline tests verify plumbing and deterministic behavior, not real-model
wording or live PTV date-filter behavior. A later owner-run smoke test should check
the reported Bayswater → Box Hill follow-up, a count-only follow-up, tomorrow
morning, an ambiguous time, and `now`/reset. Do not assume future services have
real-time predictions. No paid or live-provider runs are part of this increment.

## Offline validation

- `uv run --offline --frozen pytest -q`: **1,843 passed** in 87.50 seconds.
- 72 new time parsing/integration cases; two existing state-shape assertions were
  updated for the optional time field. No tests were removed.
- Destination benchmarks: 26/26; pattern-budget checks: 17/17.
- Scripted destination evaluation: 6/6 scenarios and 11/11 answers.
- Basic multi-turn evaluation: 5/5 scenarios; scripted answer quality: 10/10.
- All five evaluation/benchmark suites reported zero fixture misses. Reports
  were written into new ignored run directories; historical data, scoring and
  saved results were not changed.
