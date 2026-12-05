"""Small synthetic ZIPs and mocked HTTP only; no feeds, AWS or credentials."""

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import socket
import stat
import zipfile

import httpx
import pytest

from data_collection import static_archive as module
from data_collection.static_archive import ArchiveError, OFFICIAL_SOURCE, StaticArchive, safe_url
from data_collection.static_schedule import inspect_archive, possible_versions, service_dates
from data_collection.service_time import service_time_utc


NOW = datetime(2026, 12, 6, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Static archive tests must not contact real network services")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            info = zipfile.ZipInfo(name)  # Stable ZIP timestamps for content identities.
            # Write the actual hostile name, bypassing Windows ZipInfo's slash
            # normalization so this test exercises the bytes a provider could send.
            info.filename = info.orig_filename = name
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    return out.getvalue()


def feed(*, revision="original", optional=True, missing=None):
    files = {
        "agency.txt": "agency_name,agency_timezone\nMetro,Australia/Melbourne\n",
        "routes.txt": "route_id,route_short_name,route_long_name,route_type\nbeg,Belgrave,Belgrave Line,400\nlil,Lilydale,Lilydale Line,400\nbus,Replacement Bus,Belgrave Line,400\n",
        "trips.txt": f"route_id,service_id,trip_id,direction_id,trip_headsign\nbeg,weekday,trip-beg,0,{revision}\nlil,weekday,trip-lil,1,Lilydale\n",
        "stops.txt": "stop_id,stop_name\na,Origin\nb,Destination\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\ntrip-beg,24:03:00,24:04:00,a,2\ntrip-beg,24:05:00,24:06:00,b,8\ntrip-lil,12:03:00,12:04:00,a,2\ntrip-lil,12:05:00,12:06:00,b,8\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nweekday,1,1,1,1,1,0,0,20261201,20261214\n",
        "calendar_dates.txt": "service_id,date,exception_type\nweekday,20261204,2\nweekday,20261205,1\n",
    }
    if optional:
        files["feed_info.txt"] = "feed_publisher_name,feed_version,feed_start_date,feed_end_date\nDTP,synthetic-v1,20261201,20261214\n"
        files["shapes.txt"] = "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\nx,-37,145,1\n"
    if missing:
        files.pop(missing)
    return files


def source(tmp_path, *, files=None, nested=True, name="source.zip", member="2/google_transit.zip"):
    payload = zipped(feed() if files is None else files)
    if nested:
        payload = zipped({member: payload})
    path = tmp_path / name
    path.write_bytes(payload)
    return path


@pytest.fixture
def store(tmp_path):
    return StaticArchive(tmp_path / "archive", clock=lambda: NOW)


def test_first_preservation_is_byte_exact_and_retains_metadata(tmp_path, store):
    path = source(tmp_path)
    original = path.read_bytes()
    result = store.preserve(path, source_url="https://source.example/gtfs.zip?key=do-not-retain")
    identity = sha256(original).hexdigest()
    assert result["archive_sha256"] == identity and result["usable"] is True
    assert store.object_path(identity).read_bytes() == original == path.read_bytes()
    m = store.manifest(identity)
    assert m.metro_member == "2/google_transit.zip"
    assert m.gtfs["tables"]["trips.txt"]["rows"] == 2
    assert m.gtfs["pilot"]["Belgrave"]["routes"][0]["route_id"] == "beg"
    assert m.gtfs["pilot"]["Belgrave"]["trip_count"] == 1  # Separate replacement route excluded.
    assert m.gtfs["after_midnight_time_fields"] == 4
    assert m.source_retrieved_at_utc is None and m.provider_published_at_utc is None
    assert m.source_url == "https://source.example/gtfs.zip"
    assert m.gtfs["feed_version"] == "synthetic-v1"
    assert store.verify(identity)["integrity"] == "verified"


def test_repeated_observation_deduplicates_bytes_and_advances_last_seen(tmp_path, store):
    path = source(tmp_path)
    first = store.preserve(path)
    previous_bytes = {p:p.read_bytes() for p in store.root.rglob("*.zip")}
    first_observation = list((store.root / "observations").glob("*.json"))[0]
    evidence = first_observation.read_bytes()
    store.clock = lambda: NOW + timedelta(days=1)
    second = store.preserve(path)
    assert second["new_version"] is False and second["archive_sha256"] == first["archive_sha256"]
    assert previous_bytes == {p:p.read_bytes() for p in store.root.rglob("*.zip")}
    assert first_observation.read_bytes() == evidence
    version, = store.versions()
    assert version["observation_count"] == 2
    assert version["first_observed_utc"] == NOW.isoformat()
    assert version["last_observed_utc"] == (NOW+timedelta(days=1)).isoformat()


def test_changed_version_never_overwrites_first_archive(tmp_path, store):
    first = store.preserve(source(tmp_path))
    before = store.object_path(first["archive_sha256"]).read_bytes()
    second = store.preserve(source(tmp_path, files=feed(revision="new"), name="new.zip"))
    assert first["archive_sha256"] != second["archive_sha256"]
    assert first["metro_sha256"] != second["metro_sha256"]
    assert len(store.versions()) == 2
    assert store.object_path(first["archive_sha256"]).read_bytes() == before
    comparison = module.compare(store.manifest(first["archive_sha256"]), store.manifest(second["archive_sha256"]))
    assert comparison["archive_changed"] and comparison["metro_changed"]
    assert comparison["version_in_use_established"] is False


def test_identical_nested_member_is_shared_across_outer_versions(tmp_path, store):
    path = source(tmp_path)
    first = store.preserve(path)
    second = source(tmp_path, name="new.zip")
    with zipfile.ZipFile(second, "a") as outer:
        outer.writestr("release-notes.txt", "Outer-only publication change")
    current = store.preserve(second)
    assert current["archive_sha256"] != first["archive_sha256"]
    assert current["metro_sha256"] == first["metro_sha256"]
    assert len(list((store.root / "objects").rglob("*.zip"))) == 3


@pytest.mark.parametrize("missing", ["feed_info.txt", "shapes.txt"])
def test_missing_optional_metadata_stays_unknown(tmp_path, store, missing):
    result = store.preserve(source(tmp_path, files=feed(missing=missing)))
    m = store.manifest(result["archive_sha256"])
    assert m.usable and m.gtfs["tables"][missing] is None
    if missing == "feed_info.txt":
        assert m.gtfs["feed_version"] is None and m.gtfs["feed_info"] is None


@pytest.mark.parametrize("missing", ["agency.txt", "routes.txt", "trips.txt", "stops.txt", "stop_times.txt"])
def test_missing_required_tables_are_preserved_but_never_usable(tmp_path, store, missing):
    path = source(tmp_path, files=feed(missing=missing))
    result = store.preserve(path)
    assert result["usable"] is False
    assert store.object_path(result["archive_sha256"]).read_bytes() == path.read_bytes()
    assert store.observations()[0].outcome == "invalid"


@pytest.mark.parametrize("payload", [b"not a zip", b"PK\x03\x04truncated", b""])
def test_invalid_zip_bytes_remain_preserved_as_unusable_evidence(tmp_path, store, payload):
    path = tmp_path / "bad.zip"
    path.write_bytes(payload)
    result = store.preserve(path)
    assert result["usable"] is False
    assert store.verify(result["archive_sha256"])["usable"] is False
    assert store.object_path(result["archive_sha256"]).read_bytes() == payload


@pytest.mark.parametrize("target", ["outer", "metro"])
def test_tampered_archives_fail_checksum_verification_and_are_not_replaced(tmp_path, store, target):
    result = store.preserve(source(tmp_path))
    identity = result["archive_sha256" if target == "outer" else "metro_sha256"]
    store.object_path(identity).write_bytes(b"corrupted")
    with pytest.raises(ArchiveError, match="checksum"):
        store.verify(result["archive_sha256"])
    if target == "outer":
        with pytest.raises(ArchiveError, match="integrity"):
            store.preserve(tmp_path / "source.zip")
    assert store.object_path(identity).read_bytes() == b"corrupted"


def test_nested_member_is_found_by_metadata_not_folder_number(tmp_path, store):
    result = store.preserve(source(tmp_path, member="modes/metropolitan/google_transit.zip"))
    assert store.manifest(result["archive_sha256"]).metro_member == "modes/metropolitan/google_transit.zip"


def test_unread_other_mode_sizes_do_not_block_metro_inspection(tmp_path, store, monkeypatch):
    import data_collection.static_schedule as schedule
    monkeypatch.setattr(schedule, "MAX_MEMBER_BYTES", 10000)
    other = {"routes.txt":"route_id,route_short_name,route_type\nbus,City Bus,3\n", "stop_times.txt":"x"*20000}
    path = tmp_path/"all-modes.zip"
    path.write_bytes(zipped({"2/google_transit.zip":zipped(feed()),"4/google_transit.zip":zipped(other)}))
    assert store.preserve(path)["usable"]


def test_explicit_revalidation_preserves_prior_failed_evidence(tmp_path, store, monkeypatch):
    original = module.inspect_archive
    def failed(*args, **kwargs):
        raise module.StaticValidationError("synthetic_prior_validation_failure")
    monkeypatch.setattr(module, "inspect_archive", failed)
    path = source(tmp_path)
    first = store.preserve(path)
    old_manifest = store._manifest_path(first["archive_sha256"]).read_bytes()
    old_obs = list((store.root/"observations").glob("*.json"))[0]
    old_bytes = old_obs.read_bytes()
    monkeypatch.setattr(module, "inspect_archive", original)
    assert store.preserve(path)["usable"] is False  # No implicit promotion.
    assert store.preserve(path, revalidate=True)["usable"] is True
    assert old_obs.read_bytes() == old_bytes
    assert store.object_path(sha256(old_manifest).hexdigest(), evidence=True).read_bytes() == old_manifest


def test_multiple_metro_candidates_require_explicit_selection(tmp_path, store):
    path = tmp_path / "two.zip"
    path.write_bytes(zipped({"2/google_transit.zip": zipped(feed()), "new/train.zip": zipped(feed())}))
    result = store.preserve(path)
    assert store.manifest(result["archive_sha256"]).validation_errors == ["ambiguous_metro_members"]
    other = StaticArchive(tmp_path / "explicit", clock=lambda: NOW)
    selected = other.preserve(path, metro_member="new/train.zip")
    assert selected["usable"]


def test_standalone_metro_is_not_stored_twice(tmp_path, store):
    result = store.preserve(source(tmp_path, nested=False))
    m = store.manifest(result["archive_sha256"])
    assert m.metro_member is None and m.metro_sha256 == m.archive_sha256
    assert len(list((store.root / "objects").rglob("*.zip"))) == 1


@pytest.mark.parametrize("name", ["../escape.txt", "/absolute.txt", "C:/file.txt", "bad\\file.txt", "a//b.txt", "./a.txt", "a/../b.txt", "bad\x00.txt"])
def test_unsafe_members_cannot_be_extracted_or_marked_usable(tmp_path, store, name):
    files = feed(); files[name] = "danger"
    result = store.preserve(source(tmp_path, files=files))
    assert not result["usable"]
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.parametrize("kind", ["case_duplicate", "symlink"])
def test_ambiguous_or_symlink_members_are_rejected(tmp_path, store, kind):
    path = source(tmp_path, nested=False)
    with zipfile.ZipFile(path, "a") as z:
        if kind == "case_duplicate":
            z.writestr("ROUTES.TXT", "duplicate")
        else:
            info = zipfile.ZipInfo("symlink"); info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "../outside")
    assert not store.preserve(path)["usable"]


def test_calendar_additions_removals_and_holes_are_applied(tmp_path):
    _, index = inspect_archive(source(tmp_path))
    dates = index.summary["pilot"]["Belgrave"]["coverage"]["active_trip_counts_by_date"]
    assert "2026-12-04" not in dates  # Friday removed.
    assert dates["2026-12-05"] == 1  # Saturday explicitly added.
    assert "2026-12-06" not in dates  # Sunday is not silently filled by envelope.
    assert index.match("trip-beg", service_date=date(2026,12,4))["service_date_compatible"] is False
    assert index.match("trip-beg", service_date=date(2026,12,5))["service_date_compatible"] is True


def test_calendar_dates_only_is_a_valid_schedule(tmp_path, store):
    files = feed(missing="calendar.txt")
    files["calendar_dates.txt"] = "service_id,date,exception_type\nweekday,20261205,1\n"
    result = store.preserve(source(tmp_path, files=files))
    assert result["usable"]
    assert store.manifest(result["archive_sha256"]).gtfs["coverage"]["active_trip_counts_by_date"] == {"2026-12-05": 2}


def test_duplicate_calendar_exception_is_not_arbitrarily_overridden():
    rows = [{"service_id":"s", "date":"20261205", "exception_type":"1"},
            {"service_id":"s", "date":"20261205", "exception_type":"2"}]
    with pytest.raises(ValueError, match="exception"):
        service_dates([], rows)


def test_historical_matching_keeps_version_ambiguity(tmp_path):
    first = source(tmp_path)
    second = source(tmp_path, files=feed(revision="reused trip id"), name="second.zip")
    _, a = inspect_archive(first); _, b = inspect_archive(second)
    match = possible_versions({"old":a,"new":b}, "trip-beg", route_id="beg", service_date=date(2026,12,5))
    assert match == {"status":"ambiguous","candidates":["old","new"],"version_in_use_established":False}
    assert a.match("added-service")["status"] == "unmatched"
    assert a.match("trip-beg", route_id="lil")["status"] == "route_conflict"
    assert a.match("trip-beg")["service_date_compatible"] is None
    with pytest.raises(ValueError,match="service_date"):
        a.match("trip-beg",service_date="20261205")


def test_gtfs_elapsed_time_preserves_after_midnight_and_dst_semantics():
    assert service_time_utc(date(2026,12,5), "25:00:00").isoformat() == "2026-12-05T14:00:00+00:00"
    assert service_time_utc(date(2026,4,5), "02:30:00").isoformat() == "2026-04-04T16:30:00+00:00"


def test_provenance_and_registry_bytes_are_preserved_without_promoting_mapping(tmp_path, store):
    path = source(tmp_path)
    with zipfile.ZipFile(path) as z:
        metro = sha256(z.read("2/google_transit.zip")).hexdigest()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schedule_sha256":sha256(path.read_bytes()).hexdigest(),
        "metro_sha256":metro,"static_feed_id":"sha256:"+metro,"review_status":"reviewed"}))
    provenance = tmp_path / "provenance.json"
    provenance.write_text('{"downloaded_at_utc":null,"review_status":"candidate"}')
    before = registry.read_bytes(), provenance.read_bytes()
    result = store.preserve(path, registry=registry, provenance=provenance)
    obs, = store.observations()
    assert obs.registry_relationship["archive_hash_matches"]
    assert obs.registry_relationship["metro_hash_matches"]
    assert obs.registry_relationship["static_feed_id_matches"]
    assert len(obs.evidence_sha256) == 2
    assert (registry.read_bytes(), provenance.read_bytes()) == before
    assert store.manifest(result["archive_sha256"]).source_retrieved_at_utc is None


def test_provenance_checksum_verification_is_not_limited_to_zip_objects(tmp_path,store):
    provenance=tmp_path/"provenance.json";provenance.write_text('{"source":"synthetic"}')
    result=store.preserve(source(tmp_path),provenance=provenance)
    digest=store.observations()[0].evidence_sha256[0]
    store.object_path(digest,evidence=True).write_text("corrupted evidence")
    with pytest.raises(ArchiveError,match="provenance_checksum"):
        store.verify(result["archive_sha256"])


def test_url_credentials_and_queries_are_never_persisted(tmp_path, store):
    result = store.preserve(source(tmp_path), source_url="https://user:password@example.org/gtfs.zip?key=secret#private")
    texts = " ".join(p.read_text() for p in store.root.rglob("*.json"))
    assert store.manifest(result["archive_sha256"]).source_url == "https://example.org/gtfs.zip"
    assert all(x not in texts for x in ["password","?key=secret","#private"])
    assert safe_url("not a URL") is None


def test_conditional_get_records_unchanged_observation_without_duplicate_bytes(tmp_path, store):
    payload = source(tmp_path).read_bytes(); requests = []
    def respond(request):
        requests.append(request)
        assert str(request.url) == OFFICIAL_SOURCE
        if len(requests) == 1:
            return httpx.Response(200, content=payload, headers={"ETag":'"synthetic"',"Last-Modified":"Fri, 04 Dec 2026 13:00:00 GMT"})
        assert request.headers["If-None-Match"] == '"synthetic"'
        return httpx.Response(304)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        first = store.check(download=True, client=client)
        before = {p:p.read_bytes() for p in store.root.rglob("*.zip")}
        store.clock = lambda: NOW + timedelta(days=1)
        second = store.check(download=True, client=client)
    assert first["new_version"] and second["outcome"] == "not_modified"
    assert second["received_bytes"] == 0 and second["http_requests"] == 1
    assert before == {p:p.read_bytes() for p in store.root.rglob("*.zip")}
    assert len(store.observations()) == 2
    assert store.manifest(first["archive_sha256"]).last_observed_utc == NOW+timedelta(days=1)


def test_last_modified_fallback_and_changed_content_under_same_url(tmp_path, store):
    payload = source(tmp_path).read_bytes(); changed = source(tmp_path, files=feed(revision="new"), name="new.zip").read_bytes()
    requests = []
    def respond(request):
        requests.append(request)
        if len(requests) == 2:
            assert request.headers["If-Modified-Since"] == "Fri, 04 Dec 2026 13:00:00 GMT"
        return httpx.Response(200, content=payload if len(requests)==1 else changed,
                              headers={"Last-Modified":"Fri, 04 Dec 2026 13:00:00 GMT"})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        store.check(download=True, client=client);store.check(download=True, client=client)
    assert len(store.versions()) == 2


@pytest.mark.parametrize("failure", [401,403,429,503,"network","redirect","unexpected304"])
def test_unavailable_source_never_retries_or_calls_another_api(tmp_path, store, failure):
    requests = []
    def respond(request):
        requests.append(str(request.url))
        if failure == "network":
            raise httpx.ConnectError("private transport details never persisted")
        if failure == "redirect":
            return httpx.Response(302, headers={"Location":"https://unapproved.example/secret?key=hidden"})
        return httpx.Response(304 if failure == "unexpected304" else failure)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = store.check(download=True, client=client)
    assert result["outcome"] == "unavailable" and requests == [OFFICIAL_SOURCE]
    assert store.observations()[0].outcome == "unavailable"
    assert "private transport" not in json.dumps([o.model_dump(mode="json") for o in store.observations()])


def test_download_requires_opt_in_before_any_network(store):
    with pytest.raises(ArchiveError, match="opt_in"):
        store.check()


def test_unchanged_http200_has_a_new_observation_but_no_duplicate_bytes(tmp_path, store):
    payload = source(tmp_path).read_bytes()
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=payload))) as client:
        first = store.check(download=True, client=client)
        count = len(list((store.root/"objects").rglob("*.zip")))
        second = store.check(download=True, client=client)
    assert first["archive_sha256"] == second["archive_sha256"] and not second["new_version"]
    assert len(store.observations()) == 2
    assert len(list((store.root/"objects").rglob("*.zip"))) == count


def test_invalid_download_is_preserved_and_never_becomes_a_conditional_baseline(store):
    requests=[]
    def respond(request):
        requests.append(request)
        assert "If-None-Match" not in request.headers
        return httpx.Response(200,content=b"invalid zip",headers={"ETag":'"bad"'})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert store.check(download=True,client=client)["outcome"] == "invalid"
        assert store.check(download=True,client=client)["outcome"] == "invalid"
    assert len(requests)==2 and len(store.versions())==1
    assert store.object_path(sha256(b"invalid zip").hexdigest()).read_bytes()==b"invalid zip"


def test_failed_revalidation_removes_previous_usable_version_from_conditional_baselines(tmp_path,store,monkeypatch):
    path=source(tmp_path);payload=path.read_bytes()
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=payload,headers={"ETag":'"old"'}))) as client:
        store.check(download=True,client=client)
    def failed(*args,**kwargs):raise module.StaticValidationError("synthetic_revalidation_failure")
    monkeypatch.setattr(module,"inspect_archive",failed)
    assert not store.preserve(path,revalidate=True)["usable"]
    def respond(request):
        assert "If-None-Match" not in request.headers
        return httpx.Response(200,content=payload)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert store.check(download=True,client=client)["outcome"]=="invalid"


@pytest.mark.parametrize("failure", ["bytes", "time"])
def test_stream_limits_record_a_single_failed_attempt_and_remove_only_staging(tmp_path, store, monkeypatch, failure):
    payload = source(tmp_path).read_bytes()
    if failure=="bytes":
        monkeypatch.setattr(module,"MAX_ARCHIVE_BYTES",10)
    clock=iter([0,301]) if failure=="time" else None
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200,content=payload))) as client:
        result=store.check(download=True,client=client,**({"monotonic":lambda:next(clock)} if clock else {}))
    assert result["outcome"]=="unavailable" and result["http_requests"]==1
    assert store.observations()[0].received_bytes==len(payload)
    assert not list((store.root/"staging").glob("*.tmp"))
    assert not store.versions()


def test_unexpected_http_header_text_is_omitted(tmp_path,store):
    result=store.preserve(source(tmp_path),etag="untrusted\nheader",last_modified="x"*513)
    assert store.manifest(result["archive_sha256"]).etag is None
    assert store.observations()[0].last_modified is None


def test_corrupt_compressed_member_is_never_usable(tmp_path,store):
    path=source(tmp_path,nested=False)
    payload=bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as z:
        entry=z.getinfo("trips.txt")
        offset=entry.header_offset+30+len(entry.filename.encode())+len(entry.extra)
    payload[offset]^=0xff
    path.write_bytes(payload)
    result=store.preserve(path)
    assert not result["usable"]
    assert store.object_path(result["archive_sha256"]).read_bytes()==payload


def test_lock_and_failed_atomic_write_cannot_destroy_originals(tmp_path, store, monkeypatch):
    result = store.preserve(source(tmp_path)); original = store.object_path(result["archive_sha256"]).read_bytes()
    lock = store.root/".archive.lock"; lock.write_text("previous owner process may be active")
    with pytest.raises(ArchiveError, match="lock"):
        store.preserve(tmp_path/"source.zip")
    lock.unlink()  # This synthetic test owns its lock.
    original_record = module._atomic_json
    def fail(path, value):
        if "observations" in path.parts:
            raise OSError("simulated disk failure")
        return original_record(path, value)
    monkeypatch.setattr(module, "_atomic_json", fail)
    with pytest.raises(OSError):
        store.preserve(tmp_path/"source.zip")
    assert store.object_path(result["archive_sha256"]).read_bytes() == original
    assert not lock.exists()


def test_naive_clock_is_rejected(tmp_path):
    store = StaticArchive(tmp_path/"archive", clock=lambda: datetime(2026,12,6))
    with pytest.raises(ArchiveError, match="aware"):
        store.preserve(source(tmp_path))


@pytest.mark.parametrize("mutation", ["time_order", "missing_metro", "validation_errors"])
def test_invalid_manifest_cannot_claim_usable_data(tmp_path,store,mutation):
    result=store.preserve(source(tmp_path))
    record=store.manifest(result["archive_sha256"]).model_dump(mode="json")
    if mutation=="time_order":record["last_observed_utc"]="2020-01-01T00:00:00Z"
    elif mutation=="missing_metro":record["metro_sha256"]=None
    else:record["validation_errors"]=["incomplete"]
    with pytest.raises(ValueError):module.Manifest.model_validate(record)


def test_cli_is_offline_by_default_and_constrains_generated_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(module, "ROOT", tmp_path)
    root = tmp_path/"data_collection/local_data/archive"
    assert module.main(["--root",str(root),"list"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    with pytest.raises(SystemExit):
        module.main(["--root",str(root),"check"])
    with pytest.raises(SystemExit):
        module.main(["--root",str(tmp_path/"tracked"),"list"])
    assert module.main(["--root",str(root),"import",str(source(tmp_path))]) == 0
    capsys.readouterr()
    assert module.main(["--root",str(root),"verify"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["integrity"] == "verified"
