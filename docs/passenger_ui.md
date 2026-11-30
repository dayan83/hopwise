# Passenger view — Increment 20E.2

## Station names

`station_names.py` compares names after case folding and removal of whitespace.
The existing optional spaced `Station` suffix is retained as a normalization
rule. No spelling, punctuation, phonetic or edit-distance matching is added.
Only a unique compact-key match against the reviewed canonical name set rewrites
the station-search term. Unknown names and collisions retain ordinary search.
The passenger's question is never rewritten.

Initial compact-query coverage is deliberately limited to these eleven names:
Box Hill, Glen Waverley, Mount Waverley, East Malvern, Glen Iris, East Richmond,
North Richmond, West Richmond, Flinders Street, Southern Cross and Melbourne Central.
The module records the authoritative Transport Victoria line-list sources.

There are no stop IDs in the alias list. The existing one-request PTV search
still supplies authoritative names and IDs. The resolver compares returned names
with the same key, retains all search results and selects only a unique exact
match or the existing sole-result case. Ambiguity still asks for clarification;
only IDs from successful, unambiguous searches authorize departure tools. There
is no catalogue request, retry, fuzzy fallback or extra API request. A compact
name outside this small list may still need spaces unless PTV itself returns it.

## One response area

A validated, nonempty single departure snapshot renders cards directly. There
are no Answer/Train details tabs or automatic **Additional context** expander.
The original answer remains stored unchanged for compatibility, but is not
rendered alongside a covered board. No Markdown is parsed, rewritten or examined
to decide which individual facts to repeat. There is one visible service list.

Clarifications, disruption-only questions, errors, invalid/missing snapshots and
zero-confirmed-service answers retain conversational rendering. Empty snapshots
also retain their check time and structured warnings. If another tool, such as
line disruptions, contributed additional results, the UI shows the full answer
with snapshot context/warnings instead of cards, avoiding hidden material line
information. `PresentationCollector.has_additional_results` is an additive UI
coverage flag; projection, publication and the string-return agent API are unchanged.

Existing main-notice selection is unchanged. Serious uncertain and relevant
warnings, unresolved IDs, earlier/tied/later uncertainty and source limitations
remain visible without expansion. Original timestamps and service order are never
refreshed or recalculated during rendering. Diagnostics and session reset remain
independent.

## Compact board hierarchy

The heading identifies the journey or ordinary departure station. One metadata
line follows: `1 confirmed train · Checked 28 Nov 2026, 5:37 pm`, or a neutral
`5 departures shown` count for an ordinary board. The original Melbourne check
date and year are always retained, including in historical messages. There is
no rendering clock. The shared time helper distinguishes repeated DST hours
when necessary; ordinary metadata omits timezone prose.

The snapshot's existing search description is shown exactly once in a native
warning block above the cards. Its distinctions between earlier, same-time,
later, untimed and limited-source evidence are preserved verbatim. The snapshot
has no separate structured ordering counters that would support shortening this
wording safely; the UI does not recover them by parsing passenger prose.

Below the cards, one small footer explains `Est.` only if any service has an
estimate, and states `Snapshot · Not automatically refreshed.` Scheduled-only
boards retain that freshness statement without estimate help. The date and
footer together prevent old cards from suggesting continuously updated data.

## Contextual notice audit

The validated tool result contains source notice arrays and the existing 20A
`passenger_notice_selection.main` and `on_request` selections. Snapshots project
only `main`. Important indirect notices can already be selected into `main`
through route/stop evidence, so they stay prominently visible with their
uncertainty and original source/association metadata. This does not turn a
contextual or route notice into a direct departure association or confirmed impact.

An automatic **Other service notices** expander is deferred. `on_request`
includes distant access notices and notices with unestablished journey scope;
it is not a prequalified list of useful passenger context. Existing 20A policy
reserves those records for an explicit broader-detail request. The snapshot has
neither a validated request-scope flag nor an approved contextual subset. Copying
all retained notices into the UI would reintroduce the clutter 20A excluded.
No new relevance classifier, text-intent parser or provider request is added.

A future increment needs explicit request/scope metadata and a validated selected
contextual subset in the snapshot. The existing full-text path still preserves
mixed departure/line-disruption tool answers, as well as disruption-only and
other non-board answers. Original full answers and all source tool records
remain unchanged; their presence does not authorize displaying every notice.

## Timing and delay indicators

- Main estimated heading: `4:59 pm · Est.`. The board footer explains Est. once
  and says times may change. `Scheduled 4:58 pm` remains visible as reference.
- Without an estimate: `Scheduled 4:58 pm`, with an explicit estimate-unavailable
  message and no lateness badge. An unavailable schedule is also explicit.
- Zero difference: no redundant badge; both timestamps remain visible and no
  on-time guarantee is introduced. Raw `matches_schedule` status is retained.
- Positive sub-minute difference: no prominent lateness badge.
- Sub-minute early: neutral `Slightly early` with a caution icon.
- Larger magnitudes: `~N min late/early`, using the existing nearest-minute,
  half-up display rounding, now shared through `rounded_delay_minutes()`.

Raw `delay_seconds`, `delay_status`, timestamps and deterministic calculations are
unchanged. Only the badge is coloured, using native Streamlit components:

| Raw signed difference | Badge colour |
| --- | --- |
| At least 60 but less than 180 seconds late | Neutral gray |
| 180 to less than 360 seconds late | Amber (Streamlit `orange`) |
| 360 seconds late or more | Red |
| Early | Neutral gray, explicitly labelled early |
| Zero, positive sub-minute or unavailable comparison | No badge |

These are Hopwise UI bands, not PTV classifications. Threshold constants live in
`card_presentation.py`. Colours use unrounded seconds; the text is approximate,
so 179 seconds can say `~3 min late` while remaining neutral. This avoids rounding
a service into a more severe band. Badge help explains the policy. Icons and
numeric/text labels supplement colour; no early service is automatically green.
Native theme colours are used without custom CSS. The installed Streamlit 1.67
default badge text/background pairs were inspected in its Markdown/theme source,
and their WCAG relative-luminance contrast was calculated offline:

| Badge | Light theme contrast | Dark theme contrast |
| --- | --- | --- |
| Neutral gray | 5.51:1 | 6.93:1 |
| Amber/orange | 6.03:1 | 7.37:1 |
| Red | 6.50:1 | 6.38:1 |

These exceed 4.5:1 for normal text in the current default palettes. Custom theme
overrides need their own check. This is a palette calculation, not a complete
accessibility or browser audit: the isolated headless browser did not expose a
debugging target, so desktop/mobile rendering and light/dark visual inspection
remain manual checks. The temporary preview used synthetic cards only and was
removed afterwards.

## Local branding

Increment 20G.1 replaces the previous speech-bubble header with the approved
train/wordmark banner and H favicon. The originals remain unmodified:

| File | Use |
| --- | --- |
| `Hopwise Transit H Icon.png` | Original 1254-pixel H icon; favicon fallback |
| `hopwise_banner.png` | Original standalone 2172 × 724 banner; header fallback |
| `hopwise_favicon_32.png` | Cropped/resized H icon used for the browser tab |
| `hopwise_favicon_16.png` | Small favicon variant retained for release/inspection |
| `hopwise_header.png` | Losslessly cropped 2040 × 545 train/wordmark/slogan header |

Paths resolve from the entrypoint, not the working directory, and work on Linux
with the actual source filenames. The sole header is a native `st.image` with
`width="stretch"`, preserving its aspect ratio without fixed height or custom CSS.
It includes the approved slogan, “Your guide to trains in Melbourne”; the old
Streamlit title/subtitle/description is removed to avoid duplicated branding.
Chat controls, reset, cards, diagnostics and disclosure remain unchanged.

Missing derivatives use the approved originals; missing header sources fall back
to a plain title/slogan. No external artwork is fetched. Both originals are
opaque RGB images. Desktop/mobile visual inspection should check slogan size,
light/dark page backgrounds and cached favicons. No artwork was regenerated or
recoloured. The previous three icon files are retained but no longer displayed.
See [asset preparation and release contents](../assets/README.md) for exact crops,
checksums and all five new PNGs to include in the eventual release commit.

20G.1 validation passed **1,983 offline tests**, including 31 focused branding/chat
checks. Original checksums and lossless header pixels match; native stretch sizing,
fallback paths, one-image rendering, reruns and chat controls are covered by AppTest.
A temporary localhost preview blocked provider calls, but headless Edge did not
expose a usable debugging target. Actual desktop/mobile screenshots, favicon cache
behaviour and light/dark visual appearance remain manual browser checks. The
temporary server was stopped; no hosting or provider calls were performed.

## Validation

Increment 20G.2 removes the entire developer sidebar from the passenger default.
`HOPWISE_SHOW_DEV_DIAGNOSTICS` must explicitly equal `true` (case-insensitive,
surrounding whitespace ignored) before any sidebar widgets are created. Missing,
false or invalid values disable it, clear retained UI captures and remove the
old capture-checkbox state. There is no passenger toggle for this setting.
Re-enabling the local panel leaves capture unchecked until explicitly selected.
Page configuration starts the sidebar collapsed, but hiding the developer content
does not depend on that state or CSS. No sidebar blocks are created when disabled.

Keep this flag unset/false on hosted deployments. Developers may enable it locally
before restarting Streamlit; the existing sanitized, session-only capture/download
functionality remains available. Console/error diagnostics, support references,
JSONL usage telemetry and API cost controls are independent of the flag. Branding,
chat, train cards and conversation reset behaviour are unchanged. Check the default
in both browser themes and at mobile width after a restart/hard refresh; AppTest
verifies an empty sidebar tree but does not render browser chrome/expand triggers.

Increment 20G.3 labels the existing reset control **New chat**, with a plus icon,
native secondary button border and the help text “Clear this conversation and
start fresh.” A native right-aligned horizontal container places the compact,
content-width button below the banner and above the chat. No fixed-width columns
or custom CSS are used; Streamlit handles theme colours and responsive alignment.
The existing widget key and reset path remain unchanged, including clearing time
windows, continuation, saved messages/cards and diagnostic captures, while leaving
other sessions and unrelated state alone. Reset makes no provider requests.

The offline suite covers canonical names and provenance, ambiguity, no added
requests, direct cards without duplicate narratives, mixed tool answers, empty
boards, missing estimates/platforms, early/late/zero timing, threshold boundaries,
service associations, historical snapshots, reset/reruns, local branding and
existing metrics.
Historical golden data and scripted answer expectations remain unchanged: compact
card wording does not alter tool output or the original LLM answer.

The 20E.2 `uv run --offline --frozen pytest -q` run passed **1,771 tests** in
92.40 seconds (20 more than the incoming 1,751-test baseline). Twelve new cases
cover header dates/DST, footer placement, timing bands, narrative independence
and contextual/route warnings; eight cover original branding assets and local
path/missing-file behaviour. Existing regression cases were adapted to the new
layout without dropping backend or safety assertions. Offline destination benchmarks
passed 26/26, pattern-budget benchmarks 17/17, destination scripted evaluation
6/6 scenarios and 11/11 answers, basic multi-turn evaluation 5/5 scenarios, and
answer-quality evaluation 10/10 cases. All five suites reported zero fixture
misses. Their generated reports are in ignored result directories; historical
datasets, fixtures and reports were not changed.

Arrival-time investigation is documented separately in
[arrival_time_feasibility.md](arrival_time_feasibility.md). No arrival feature,
prediction, provider request or GTFS integration is implemented.
