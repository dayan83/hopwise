# Departure continuation (20E.4)

20E.3 deliberately reran the original time window when asked for "two more".
ConversationState held station names, count and window, without a record of the
services shown. Consequently a fresh PTV lookup could return the same trains.
Historical cards existed only as presentation snapshots, not retrieval context.

20E.4 distinguishes absolute counts ("Show two trains", "What about the next two?",
"Just the next two") from additional counts ("Show two more", "Give me the next
three", "Any later trains?", "What comes after those?"). Bare "give me the next"
is a continuation only without an explicit new station/time. Explicit time
replacement and "now" start a new lookup. Unsupported additional counts ask for
one to ten instead of silently changing the count.

## State and retrieval

The optional immutable ConversationState.continuation stores origin/destination
IDs, the original validated window, an aware UTC boundary, and source identities
already shown. Each identity has boarding stop, route ID when supplied, run_ref
and full scheduled UTC occurrence (including date). Estimates/platforms do not
form identity. No old departure board, estimate or notice is retained as current
data. No cursor IDs authorize tools: both stations still require fresh searches.

The cursor is built from validated structured tool records, never LLM Markdown.
It excludes seen identities before chronological candidate selection, enrichment
and stopping-pattern requests. An unseen departure at exactly the previous last
displayed time remains eligible. Original window bounds and current-time
freshness checks also apply. Identity takes precedence over changed estimates;
missing route IDs do not make an otherwise identical service new. Incomplete
identities cannot establish a cursor for every displayed service, so further
continuation requires a fresh identifiable board.

Each turn makes one fresh departure-board request, using the existing twenty
record destination candidate buffer and fixed10 default pattern budget. Ordinary
continuations also request one twenty-record source buffer, select the requested
additional count and make no pattern requests. Duplicate/conflicting raw records
reuse the existing conservative candidate selector. Requests are not paginated
in a loop; fewer results are possible. Seen services never consume pattern calls.

The original PTV `date_utc` lower bound remains unchanged (or PTV's current-time
default without a window). The continuation boundary filters the fresh raw
buffer separately, before truncation. Moving an API filter to an old estimate
could exclude delayed services whose schedules are earlier, or mishandle ties;
the available request-time contract does not prove that optimization safe.
This deliberately limits continuation to the source buffer PTV actually returns.
Reaching its end is not evidence that no more trains operate. Selected-buffer
diagnostics describe remaining eligible records; excluded historical identities
are not unknown destination verifications.

Destination verification, early stopping, unknown/non-match distinctions and
existing search limitations remain unchanged. Returned records receive fresh
times, platforms, notices and verification; patterns are not cached across turns.
Tools add a concise continuation explanation to the existing search description,
including an explicit bounded-search explanation when no additional trains are
confirmed. Existing cards use the original window and new check timestamp without
layout changes. Historical snapshots remain immutable.

## Publication and reset

The agent commits a cursor only after the final successful answer for one validated
departure board. Errors and clarifications do not advance it; an empty same-journey
board preserves the frontier. Multiple boards cannot establish one unambiguous
frontier and disable continuation. New journeys/time windows replace it on a
successful lookup; reset clears it. Client cleanup/publication errors roll it back.

Streamlit works on a shallow state copy (the cursor/window themselves are immutable)
and commits state alongside the message inside the existing SessionGuard publication
check. Failed, interrupted, reset or stale work cannot publish a new cursor.
Sessions share no continuation state. Absolute lookups are fresh boards, not cursored
searches; their identities are retained for later exclusion within the same journey
and original window. Preferences sent to the LLM still contain no trusted IDs or
historical train records; tool schemas and model/API-cost controls are unchanged.

## Verification and limits

`tests/fixtures/departure_continuation.json` independently fixes the reported
Bayswater–Box Hill example: 16:03/16:28/16:43, then additional 16:58/17:13, then
17:28/17:43. Offline tests execute full HTTP/client/services against synthetic
fixtures with scripted LLM calls, plus count, tie, estimate, midnight, failure,
reset, session and publication regressions. They do not establish real-model
language understanding; unfamiliar follow-up phrasings may require clarification.

The source must keep run/scheduled occurrence identifiers stable. A genuinely
changed schedule cannot always be reconciled to the same physical train from these
fields alone. The cursor proves exclusion within its retained identities, not
global timetable completeness, train location or boarding availability.

For later owner-controlled live verification, use Bayswater to Box Hill after a
future supported time. Request three, then "Show me two more", then another two.
Compare structured run/scheduled occurrence identities, displayed times and new
check timestamps; verify ties and uncertainty, not just the answer prose. Also try
"Show two trains", a new time, and reset. Each query can make paid model requests
and bounded live PTV requests. No live verification was performed in this increment.
