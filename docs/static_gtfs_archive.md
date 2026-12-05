# Versioned static GTFS archive — Increment 21B.5

This is a local research-data capability. It does not import the passenger agent,
use OpenAI, call realtime/departure endpoints, access AWS or alter the running
collector. Commands create no recurring process. The seven-day collection's
existing code, registry, schedule and budgets are unchanged.

## Why retain schedules as well as realtime observations?

A realtime prediction needs a version-specific schedule to become an interpretable
delay comparison. The same `trip_id` can survive a timetable update while its
calendar changes. A current download is not an authoritative reconstruction of
what was published at an earlier observation time. Keeping only the latest ZIP
would lose both reproducibility and evidence of those differences.

[Transport Victoria's official dataset](https://opendata.transport.vic.gov.au/dataset/gtfs-schedule)
provides the public static archive under CC BY 4.0. It describes weekly/as-needed
updates and warns that advertised coverage can be incomplete. Its current mode
listing identifies folder 2 as metropolitan trains. The implementation verifies
candidate members using actual Belgrave/Lilydale route metadata, instead of
assuming that `2/google_transit.zip` will always identify the right feed.

Attribution: Victoria Department of Transport and Planning, GTFS Schedule,
[Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/).
Preserve attribution with backups and downstream datasets. Realtime subscription
entitlement and the public static dataset licence are separate matters.

## Implementation and reuse

- [static_archive.py](../data_collection/static_archive.py): `StaticArchive`,
  version/observation schemas, atomic local storage, conditional download and CLI.
- [static_schedule.py](../data_collection/static_schedule.py): ZIP/table inspection,
  calendar exceptions, metadata summaries and exact identity/date feasibility.
- Reuses `deployment.static.file_hash()` and the established SHA-256 identity
  convention. Existing registry/upload-plan generation is unchanged.
- Reuses `service_time.service_time_utc()` for valid GTFS time syntax and existing
  elapsed-service-day/DST semantics. It does not invent scheduled event timestamps
  while archiving or implement Silver enrichment.
- Existing reviewed `CorridorMapping`/provenance and the local registry are retained
  byte-for-byte as evidence, never promoted or regenerated automatically.

There was no existing general-purpose static downloader to reuse: the realtime
fetcher has different endpoints, credentials, payload limits and retry rules.
The new downloader is therefore a small separate public-static path. No new
dependency or orchestration framework was added.

## Storage layout and writes

The default is module-relative, persistent and already Git-ignored:

```text
data_collection/local_data/static_gtfs/
  objects/<first-two-hex>/<sha256>.zip
  versions/<outer-sha256>/manifest.json
  observations/<UTC-time>_<random-id>.json
  evidence/<first-two-hex>/<sha256>.json
  staging/                         # private incomplete writes only
  reports/<run>/                   # local analysis/evidence, not release content
```

Original downloaded ZIP bytes are preserved without recompression or modification.
The outer ZIP and selected metropolitan ZIP each have their own content hash.
Standalone metropolitan ZIPs are supported too. Equal content shares one object
inside the store, including a metropolitan member shared by different outer
versions. Existing source files remain where they were; no originals are deleted
to reclaim their additional disk space.

A single-writer exclusive lock prevents concurrent imports/checks. New objects are
written to same-store temporary files, flushed and atomically published. An existing
object is verified and never overwritten. Observations are append-only unique
files; per-version manifests are atomically replaced latest metadata indexes.
The original bytes are durable before observation/index publication.

This is not a multi-file database transaction. A crash can leave a staged/orphan
object or an interrupted `.archive.lock`. Inspect that no writer remains before
manually removing a stale lock; never auto-break a possibly active writer. Reimport
the original bytes to complete indexing. Do not remove historical objects or
observations. Listing derives first/last observation times from observation records.

## Manifest schema 1.0

The Pydantic `Manifest` and `Observation` classes define the reusable schema.

| Version-manifest field | Meaning |
| --- | --- |
| `schema_version` | Manifest interpretation version, currently `1.0` |
| `archive_sha256`, `archive_bytes` | Identity and exact byte length of original ZIP |
| `first_observed_utc`, `last_observed_utc` | Observations by this local archive, not provider publication dates |
| `source_url`, `source_catalogue_url`, `original_filename` | Sanitized direct source where known, catalogue and original name |
| `source_retrieved_at_utc` | Known retrieval timestamp; null for an import with unknown historical download time |
| `provider_published_at_utc` | Unknown unless independently established; currently null for both preserved versions |
| `etag`, `last_modified` | Selected source HTTP metadata, not proof of feed creation/publication time |
| `metro_member`, `metro_sha256`, `metro_bytes` | Metadata-identified member and its exact original bytes |
| `gtfs.tables` | Counts, uncompressed sizes and hashes for the nine inspected tables; absent optional tables are null |
| `gtfs.feed_info`, `gtfs.feed_version` | Source values only; null where absent |
| `gtfs.coverage`, `gtfs.pilot` | Actual active service dates/counts, including exceptions, and pilot route/trip metadata |
| `usable`, `validation_errors`, `gtfs.validation` | Scoped validation outcome and its limits |

Each observation has its own timestamp/ID, mode, outcome, archive hash, retrieval
metadata, HTTP status/request/byte counts where applicable, preserved provenance
hashes and optional `registry_relationship`. Outcomes are usable, invalid,
not_modified or unavailable. A later source check does not erase earlier metadata.
URL userinfo, query parameters and fragments are omitted. Only bounded selected
headers are retained; raw exceptions, request bodies, credentials and response
headers as a whole are not logged. No `.env` or cloud credentials are loaded.

`--revalidate` is an explicit local option for rerunning a corrected validator on
existing bytes. It preserves the earlier manifest as a content-addressed evidence
file and appends another observation. It never silently changes bytes or removes
an earlier failed result. Without this option an invalid version is not implicitly
promoted by reimporting it.

## Validation and its limits

Before marking the selected schedule usable, inspection checks ZIP CRCs, required
tables/columns, unique primary IDs, route/service references, stop-time trip/stop
references, unique numeric sequences, valid nonempty time strings and calendars.
Empty optional arrival/departure strings are not fabricated. Sequences need not be
consecutive or physically sorted in the CSV.

Member paths reject traversal, absolute/Windows paths, symlinks, encryption,
normalization collisions and duplicate/case-colliding names. No `extractall()` is
used: names never become filesystem output paths. Candidate mode identification
reads only bounded route metadata; large **unread** bus/tram stop-time tables do
not invalidate the selected train feed. Strict expanded limits still apply to
the actual inspected metropolitan feed.

Bounds: 1 GiB original archive/download, at most 2,000 ZIP entries, 512 MiB per
inspected member and 2 GiB expanded inspected archive. Route metadata used for
identification is capped at 8 MiB. The download allows at most three public
official-host HTTP hops, zero retries, 30-second HTTP timeout and a 300-second
streaming allowance checked while receiving chunks. This is not a hard deadline
for all local validation, nor an exact scheduling guarantee.

Invalid complete ZIPs are retained as unusable evidence. Failed partial downloads
are not accepted as versions; only their operation metadata is recorded. Integrity
verification checks stored outer/nested hashes, sizes and CRCs. It is not an external
signature or a defence against someone deliberately rewriting both all local
metadata and bytes. These are join-foundation checks, **not** full GTFS conformance,
complete shape/operating-policy validation or proof of timetable completeness.

## Verified local versions (6 December 2026 AEDT)

The direct current source was verified through the official catalogue's public
CKAN metadata and downloaded once. HTTP 200, one archive GET, 275,885,031 bytes,
no redirect/retry. End-to-end download, inspection and publication took 89.61 seconds;
that is not an isolated network-transfer latency measurement. Live conditional 304
behaviour was not tested; it is covered offline with mock responses.

| Property | Previously downloaded | Current retrieval |
| --- | --- | --- |
| Outer bytes | 294,363,511 | 275,885,031 |
| Metropolitan member | `2/google_transit.zip` | `2/google_transit.zip` |
| Metropolitan bytes | 26,225,973 | 26,204,212 |
| Feed version / feed_info.txt | Unknown / absent | Unknown / absent |
| Active service-date envelope | 25 Nov 2026–28 Feb 2027 | 3 Dec 2026–7 Mar 2027 |
| Routes | 34 | 35 |
| Trips | 43,196 | 44,394 |
| Stops | 2,873 | 2,873 |
| Stop times | 752,037 | 755,199 |
| Calendar rows / exceptions | 37 / 58 | 33 / 58 |
| Shape rows | 1,315,469 | 1,310,100 |

Exact identities:

```text
Previous outer: 8c5c477b2046290952b44e6f843934837e3afaff9009dc9111fdac15ea266d49
Previous metro: 4166e0caaf5e8be4b9fa4e59927f5d4bd3ba6868683e93039bfd572334e4087a
Current outer:  20471d23f8221a53d9b0446f0c75c220899bb50609832cae1b24f73ead0836ff
Current metro:  ef72e61490a4eed28b9c235199b79bd1b43a176eda1a3eb1a4ecac40ffe0a29d
```

The old original/full/nested ZIPs and extracted agency/routes/trips/stops/stop_times/
calendar/calendar_dates files remain in `data_collection/local_data/gtfs/`.
The exact original download time and direct URL are unknown. Its recorded filesystem
mtime is 1 Dec 2026 05:04:36.700065 UTC; provenance was prepared at 05:08:45.505924 UTC.
Neither is relabelled as a verified download/export timestamp. That original
provenance and explicit owner approval remain unchanged and are also copied by hash
into the archive's evidence area. No additional distinct historical full timetable
was identified in the inspected local source locations; generated deployment/test
ZIPs are not treated as genuine timetable releases.

The new bytes were retrieved at **5 Dec 2026 13:35:49.799643 UTC** (6 Dec 00:35:49 AEDT).
Their HTTP Last-Modified is `Fri, 04 Dec 2026 13:02:06 GMT`; the source also supplied
an ETag. Catalogue metadata says last updated 4 December. These are source
metadata observations, **not** proof of when every timetable record first became
available or which version a realtime producer was using.

### Pilot changes and registry relationship

| Pilot | Previous → current trips | Stop times | Shared / old-only / new-only trip IDs |
| --- | --- | --- | --- |
| Belgrave | 2,003 → 2,003 | 43,298 → 43,298 | 1,564 / 439 / 439 |
| Lilydale | 2,662 → 2,653 | 48,402 → 48,197 | 2,024 / 638 / 629 |

The actual train route metadata still identifies `aus:vic:vic-02-BEG:` and
`aus:vic:vic-02-LIL:`. Separately identified Replacement Bus routes remain excluded
from the pilot census; their raw timetable data remains preserved. Route type 400
alone is not proof that a record is a train. A new archive/census does not approve
or deploy a new corridor mapping.

The preserved local registry (SHA256
`5ccc3bcc3b642938a5580e63a362780dc0c6094c14298ece2ad52ba2aa63fdfd`)
was generated from the **previous** full/metropolitan hashes and mapping fingerprint
`d5b70d9a86bcb83434b2d0829033e55dfb8b1d81dc5e8551211414f13c069726`.
That relationship matches local historical cloud manifests; this increment made
no independent AWS read and no registry update. A capture's configured
`static_reference` is provenance of collector configuration, not proof that every
live trip descriptor belongs to that static version.

Both versions contain calendar-compatible pilot records for the Melbourne dates
of the completed 24-hour horizon (3–4 December) and the seven-day horizon
(5–12 December). The preceding service date 4 December is also covered for
overnight services at the seven-day start. Sampled first-handover descriptors
indeed retain start_date 4 December despite capture after local midnight 5 December.
Lilydale's new active-trip count rises from 211 to 213 on 11 December and 115 to 117
on 12 December. These are scheduled records, not observed operating trains. Date
envelopes/daily counts do not prove complete service coverage, publication in the
past or whole-run matching. In particular, the current archive does not cover
the 1 December service dates of the oldest sample.

### Offline matching feasibility

Six already-local captures were inspected: one TU/VP pair each from 1 December,
the 3 December confirmation and the 4 December seven-day handover. This is a bounded
convenience sample, not a random sample or a full collection audit. No AWS data
was downloaded. A realtime entity can repeat the same trip across feeds/captures.

| Scope | Entities / unique trip IDs | Exact ID entities / unique IDs, either version | Unmatched unique IDs |
| --- | --- | --- | --- |
| Full network | 829 / 548 | 809 / 533 | 15 |
| Belgrave/Lilydale pilot | 105 / 71 | 87 / 58 | 13 |

All sampled descriptors have route ID, start_date and start_time. Exact-ID entity
rates are 97.59% network and 82.86% pilot; unique-ID rates have a different denominator.
All 809 old-version exact-ID entities are calendar-compatible. The newer calendar
is compatible with 326, but incompatible with 483 from 1 December despite the same
exact IDs. The two newer sample groups therefore leave 326 entity-level version
matches ambiguous. A sole compatible candidate still does not establish the
version actually in use.

The sample contains 15 explicit ADDED entities, all unmatched; five other unmatched
entities do not carry that explicit marker. Do not automatically relabel those
five as added or cancelled. There are 3 explicit CANCELED descriptors and 2 SKIPPED
stop updates, and no observed replacement-route entities in this sample. Absence
from a later feed is not cancellation evidence.

Of 3,950 trip-update stop rows, 3,755 have exact trip/sequence/stop agreement with
static rows; 235 of 424 pilot rows in the oldest TU snapshot match and the later pilot
snapshots match all their rows. Across 9,682 shared static stop rows for sampled IDs,
the compared stop/time/pickup/drop-off values are unchanged between versions.
That does not establish equivalence for every trip or resolve calendar/version
ambiguity. Predictions remain predictions, never observed arrival/departure truth.

## Proposed Bronze-to-Silver schedule matching

1. Retain raw observation identity, feed/capture/measurement timestamps, configured
   static reference, descriptor trip/route/start_date/start_time and explicit
   schedule relationships. Keep missing fields distinct from zeros/defaults.
2. Build an evidence-based version candidate set from preserved retrieval/history,
   explicit version references where reliable, source metadata and calendar
   compatibility. Do not choose “latest today,” select solely by calendar envelope,
   or treat configured collector references as proof of source timetable identity.
   Retrospective candidates should be labelled as such to avoid look-ahead leakage.
3. Within each candidate version, use exact `trip_id`→`trips.route_id/service_id`;
   require any reported route ID to agree. Evaluate weekday/calendar exceptions on
   the GTFS **service date**, preferably descriptor start_date; do not substitute
   the observation's local/UTC date when overnight service is possible.
4. Use descriptor start_time where needed for trip-instance/frequency/added-service
   distinctions. It is an instance clue, not a proof of version or an invitation to
   approximate-match a different trip ID. Preserve unmatched and route-conflict cases.
5. Join stop updates on version, trip, service date/instance and stop_sequence;
   require reported stop_id agreement and retain explicit skipped states. Repeated
   stops make stop_id-only joins ambiguous. Keep platform/parent/location namespaces
   separate; never assume legacy PTV IDs equal static GTFS IDs.
6. Read scheduled arrival/departure strings from that version's stop_times. Times
   above 24:00 continue the service day past midnight, rather than starting a new service date. Reuse
   `service_time_utc()` and Australia/Melbourne's GTFS elapsed-day/DST convention;
   it anchors elapsed service time to local noon minus 12 hours. Do not use a naive
   `midnight + timedelta` wall-clock conversion across DST.
7. ADDED/UNSCHEDULED/DUPLICATED services need separate treatment, not forced baseline
   matches. Explicit CANCELED remains a status history; SKIPPED is a stop state,
   not cancellation of the trip. Replacement buses retain their actual route/stop
   metadata and the pilot's explicit exclusion policy.
8. If versions disagree, retain candidates and uncertainty. If particular baseline
   fields agree across all candidates, a future transformation could label those
   fields “agreed across candidates” without claiming a known version. This is a
   proposal, not an implemented enrichment pipeline.

`agency.txt` supplies timezone/operator context; `routes.txt` the namespace and
route metadata; `trips.txt` the route/service/instance relationship; `stops.txt`
location hierarchy; `stop_times.txt` scheduled event order/times; `calendar.txt`
and `calendar_dates.txt` service activation; optional `feed_info.txt` publisher
metadata; `shapes.txt` geometry, not observed travel or confirmed station events.
See the [GTFS Schedule reference](https://gtfs.org/documentation/schedule/reference/).
No Silver tables, Parquet ingestion, geofencing or ML training were implemented.

## Copy/paste operations

From the repository root, import an original local archive without any network:

```powershell
uv run --offline --frozen python -m data_collection.static_archive import data_collection/local_data/gtfs/gtfs.zip --provenance data_collection/local_data/gtfs/static_4166e0caaf5e/pilot.reviewed.provenance.json
```

Do not add `--retrieved-at` for that old file: the exact original retrieval time
is unknown. For a genuinely recorded timestamp on another import, use an aware
ISO8601 value. Optional `--registry` preserves and compares a local registry; it
does not upload or change anything. Optional `--metro-member` resolves an
explicitly reviewed nested-member ambiguity; metadata validation still applies.

Check/archive the official current schedule (**only this command uses network**):

```powershell
uv run --offline --frozen python -m data_collection.static_archive check --download
```

`uv --offline` controls dependency access, not the explicitly enabled application
download. Missing `--download` fails before network access. ETag is preferred for
conditional GET; Last-Modified is a fallback. HTTP 304 appends an observation without
archive bytes. A byte-identical HTTP 200 is also recorded/deduplicated. Changed
validators, filenames or content lengths alone are not treated as content proof.
Failed authentication, rate limit, HTTP/server/network or invalid-source outcomes
are recorded and never automatically retried. Unexpected nonofficial redirects
stop. The source URL is fixed to the verified public dataset resource; a provider
resource migration requires checking the catalogue before updating that constant.

List, inspect and verify locally:

```powershell
uv run --offline --frozen python -m data_collection.static_archive list
uv run --offline --frozen python -m data_collection.static_archive list --details
uv run --offline --frozen python -m data_collection.static_archive verify
uv run --offline --frozen python -m data_collection.static_archive compare 8c5c477b2046290952b44e6f843934837e3afaff9009dc9111fdac15ea266d49 20471d23f8221a53d9b0446f0c75c220899bb50609832cae1b24f73ead0836ff
```

Start with **one manual daily check during the active seven-day study**, given
updates already occurred between the preserved schedules. A weekly check later
reduces operations but can miss intermediate releases. Conditional checks save
unchanged bytes only when the source supports reliable validators. No automatic
schedule was installed, and no retrieval history before preservation can be recreated.

## Local backup and eventual durable archive

The store currently holds four distinct ZIP objects totalling 622,678,727 bytes
(about 594 MiB), plus small metadata/evidence/reports. The previous input ZIPs remain
as additional local copies. At the current version's 302,089,243 bytes/full+metro,
one distinct version per week adds roughly 1.31 GB/month or 15.7 GB/year. A hypothetical
daily changed version adds 9.06 GB/30 days or 110 GB/year. These are linear assumptions,
not measured update frequency, cloud billing estimates or automatic retention.

With no writer active, copy the **whole** static_gtfs directory—including versions,
observations and evidence—to an owner-managed backup outside the disposable build
area. Keep the originals and backup checksums. Verify the source before copying,
then verify the restored copy through the library with its chosen root. The CLI
deliberately restricts generated roots to ignored repository local-data locations;
restore into such a location for CLI verification. Do not delete old versions or
observations as an implicit cleanup/retention action.

For a separately approved S3 archive, reuse a private encrypted bucket with
immutable content keys such as:

```text
bronze/static/archives/sha256=<outer>/gtfs.zip
bronze/static/metropolitan/sha256=<metro>/google_transit.zip
bronze/static/manifests/sha256=<manifest>/manifest.json
bronze/static/observations/year=YYYY/month=MM/day=DD/<UTC>_<id>.json
bronze/static/evidence/sha256=<evidence>/original.json
```

Publish referenced objects before manifests/observations, require create-only
conditional writes, verify checksums and preserve object version IDs. Derive
first/last seen from immutable observations rather than overwriting cloud history.
No automatic historical-data expiration is proposed. A future uploader needs
separately reviewed `s3:PutObject`, object verification (`s3:GetObject`, possibly
`s3:GetObjectVersion`) and narrowly prefix-scoped `s3:ListBucket` if listing is
needed; bucket-policy conditions/encryption must also allow that exact prefix.
Existing benchmark upload permissions must not be assumed to cover these archives.
No IAM changes, S3 uploads, resources or lifecycle changes occurred here.

## Validation evidence and remaining limitations

Focused offline command:

```powershell
uv run --offline --frozen pytest -q tests/test_static_archive.py tests/test_data_collection.py tests/test_data_collection_readiness.py tests/test_data_collection_deployment.py -k 'static_archive or mapping or gtfs_elapsed or malformed_gtfs_service_time or static_upload_plan or static_plan'
```

**79 passed, 195 deselected** on Windows/Python 3.11. Covers byte preservation,
deduplication, version changes, corrupt/unsafe ZIPs, missing tables/metadata,
calendar exceptions, exact/ambiguous matching, DST, conditional/mock HTTP, failed
requests, stream limits, atomic publication and explicit revalidation. Existing
mapping, time and static-plan compatibility checks are included. No full AWS
acceptance, broad benchmark or live provider test suite was repeated; Linux
execution of these new tests is not claimed. Offline `verify` passed for both
real versions and their nested objects.

Implementation issues found and corrected: Windows ZIP-name normalization needed
comparison with original central-directory names; nonselected bus/tram tables
needed size scoping rather than rejecting the metro feed; corrupt deflate streams
can raise `zlib.error` rather than just `BadZipFile`. The first local failed
classification and manifest remain preserved as evidence; they do not imply
corrupt historical source data or broken deployed registry provenance.

Detailed local report/inputs/checksums are under
`data_collection/local_data/static_gtfs/reports/21b5_20261205T133124Z/`.
These generated data and reports are ignored, not release content. The six
passenger-interface changes and personal learning-guide files were preserved.
Next useful work is an explicitly approved durable archival upload and a small
version-aware Silver join, keeping ambiguous/added/unmatched cohorts separate.
