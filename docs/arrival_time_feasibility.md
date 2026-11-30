# Arrival-time feasibility — read-only audit, 29 November 2026

## Finding

Hopwise does not currently have a verified arrival-time data contract. Do not
label a destination-stop departure timestamp as an arrival, and do not propagate
an origin delay through a scheduled duration to manufacture a prediction.

The indexed official [PTV V3 documentation](https://timetableapi.ptv.vic.gov.au/swagger/ui/index)
defines `scheduled_departure_utc` as a timetabled departure and
`estimated_departure_utc` as its real-time departure estimate. Pattern stop order
is defined by `departure_sequence`. Direct Swagger/schema retrieval returned 403
or was unavailable to the documentation tool; indexed official documentation and
the [official migration guide](https://www.vic.gov.au/sites/default/files/2025-06/PTV-Timetable-API-V2-to-V3-migration-guide.pdf)
support those semantics. No live PTV responses or feeds were requested. This audit
does not establish that every possible PTV dataset lacks arrival information.

## Repository evidence

| Layer | Evidence already available |
| --- | --- |
| Saved destination fixtures | 15 stopping-pattern responses, 54 departure rows; timestamp keys are only `scheduled_departure_utc` and `estimated_departure_utc`; no arrival keys found in their response bodies |
| `PatternDeparture` / `Departure` | Timezone-aware departure fields, stop/run/route/direction IDs, chronological sequence, skipped stops and flags; no typed arrival field |
| `StoppingPattern` / `PatternRun` | Requested run/date scope, departures, expanded stop identities and run endpoint metadata; no typed arrival event |
| `DestinationVerification` | Served/not-served/unknown evidence and boarding/destination sequences; no arrival timestamp |
| Destination service candidates | Already fetched patterns retained locally as excluded presentation evidence; they are not serialized into tool responses or snapshots |
| `PresentedService` | Boarding departure schedule/estimate and verified destination-stop ID, not destination arrival timing |

The API model ignores unrecognized extra fields, so absence from typed models
alone would not prove absence upstream. The raw saved fixture scan and documented
field meanings are the stronger current evidence. Generated offline fixtures use
the same departure-event structures; synthetic data is not proof of live feed coverage.
`final_stop_id`, destination labels and at-platform information do not establish
an arrival time at the passenger's requested stop.

## Options

| Option | Feasibility and complexity |
| --- | --- |
| A. Reuse existing results without new requests | No trustworthy arrival timestamp is currently present. **Small** to expose a clearly labelled destination-stop departure time, but that would be a different feature and would not answer an arrival question. Not implemented. |
| B. Extend parsing of existing responses | **Small–medium** only if a genuine provider-documented arrival field is confirmed. No such field was identified in the reviewed payloads. Adding an arrival property now would not create evidence. |
| C. Additional PTV requests | No confirmed arrival-producing endpoint identified. Another pattern or destination departure lookup still returns departure events. **Medium** investigation if a new documented source emerges; extra requests are not justified by the current evidence. |
| D. GTFS Schedule | **Medium–large**, conditional on exact trip/stop/service-date mapping. `stop_times.arrival_time` is an actual scheduled-arrival field, separate from departure time; missing/interpolated values need qualification. This would add feed ingestion, calendars, validation and refresh management. |
| D. GTFS Realtime | **Large**, conditional on a relevant train feed publishing usable arrival events. `StopTimeUpdate.arrival` is distinct from departure, but availability for Hopwise's runs was not verified. Requires trip mapping, timestamps, freshness, missing-data handling and feed operations. |

The GTFS statements describe standards capabilities, not confirmed Melbourne
train-feed coverage. See the primary [GTFS Schedule specification](https://gtfs.org/documentation/schedule/reference/#stop_timestxt)
and [GTFS Realtime specification](https://gtfs.org/documentation/realtime/reference/#message-stoptimeupdate).

## Matching and safety requirements for a future increment

- Start with the exact fresh, validated origin and destination IDs and confirmed
  destination verification. Never join on station or line names alone.
- Bind the source to the departure's `run_ref`, route/direction and scheduled
  boarding occurrence/service date. PTV `run_ref`, GTFS `trip_id` and GTFS stop IDs
  must not be assumed interchangeable; establish an explicit crosswalk.
- Use ascending sequence values, not consecutive-number assumptions. Repeated
  stops/ambiguous occurrences need explicit disambiguation, otherwise unknown.
- Do not advertise arrival for skipped, pick-up-only, short-working or unverified
  destinations. Retain the existing verification rules unchanged.
- Missing/malformed schedule or prediction values remain unavailable. A served
  stop establishes stopping evidence, not timing completeness or actual operation.
- Preserve aware UTC internally and use Melbourne timezone conversion for display.
  GTFS service days can continue beyond midnight with times over 24 hours; handle
  calendars and DST by GTFS semantics, not naive local-date arithmetic.
- Check source identity and freshness separately. Snapshot retrieval/check time
  does not tell when a provider generated an estimate. Future realtime data needs
  its own update/freshness evidence; stale data cannot be silently current.
- A delay measured at boarding is not evidence of the same delay at the destination.

## Recommendation

Keep arrival unavailable in this release. The smallest trustworthy next step is
to confirm an authoritative arrival source and exact trip/service-date mapping
offline before adding UI fields. If direct PTV arrival evidence is not available,
evaluate **scheduled arrivals first** from an appropriately mapped GTFS Schedule
source, explicitly labelled scheduled. Only then consider real-time arrival
predictions when actual arrival events and freshness can be verified.

No retrieval parameters, patterns, matching decisions, request budgets, models,
fixtures or GTFS integrations were changed as part of this audit.
