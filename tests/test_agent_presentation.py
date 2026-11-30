from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import httpx2
from openai import APIError
from pydantic import ValidationError
import pytest

import agent
from agent_presentation import DepartureSnapshot, PresentationCollector
from agent_tools import ToolContext
from agent_trace import AgentTrace
from conversation import ConversationState
from evals import answer_quality
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient


DATA = json.loads(answer_quality.DATASET.read_text(encoding="utf-8"))
SCRIPTS = json.loads(answer_quality.SCRIPTS.read_text(encoding="utf-8"))
CASES = {case["case_id"]: case for case in DATA["cases"]}
EVALS = Path(__file__).resolve().parents[1] / "evals"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Presentation bridge tests must never load credentials or use live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(agent.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.delenv("HOPWISE_DESTINATION_PATTERN_POLICY", raising=False)
    monkeypatch.delenv("HOPWISE_DESTINATION_EXTENSION_SECONDS", raising=False)


class Client(ScriptedClient):
    def __init__(self, steps, *, collector=None, fail_on=None, failure=None):
        super().__init__(steps)
        self.requests = []
        self.collector = collector
        self.fail_on, self.failure = fail_on, failure

    def create(self, **kwargs):
        if self.collector is not None:
            assert self.collector.snapshot is None  # Provisional results are private.
        self.requests.append(deepcopy(kwargs))
        if len(self.requests) == self.fail_on:
            if isinstance(self.failure, BaseException):
                raise self.failure
            return self.failure
        return super().create(**kwargs)


def invoke(case_id="one_confirmed", *, presentation=None, conversation=None, trace=None,
           steps=None, modify=None, answer=None, fail_on=None, failure=None):
    case = CASES[case_id]
    fixture_data = answer_quality.build_fixture(case, DATA)
    if modify:
        modify(fixture_data)
    transport = FixtureTransport(fixture_data)
    client = Client(steps or [*SCRIPTS["calls"][case_id], {"answer": answer or SCRIPTS["answers"][case_id]}],
                    collector=presentation, fail_on=fail_on, failure=failure)
    with transport.reference_time():
        text = agent.answer_question(case["question"], client=client, model="scripted-offline",
            ptv_config=transport.config, ptv_transport=transport, conversation=conversation,
            trace=trace, presentation=presentation)
    return text, client, transport


def tool_result(client):
    return json.loads([item["output"] for item in client.requests[-1]["input"]
                      if isinstance(item, dict) and item.get("type") == "function_call_output"][-1])


def resolved_context():
    return ToolContext(known_stop_ids={1162, 9002}, resolved_stations={
        1162: {"stop_id": 1162, "stop_name": "Richmond"}, 9002: {"stop_id": 9002, "stop_name": "Blackburn"}})


@pytest.mark.parametrize("case_id", CASES)
def test_collector_does_not_change_answer_requests_tool_content_or_http_calls(case_id):
    baseline, before_client, before_http = invoke(case_id)
    presentation = PresentationCollector()
    collected, client, transport = invoke(case_id, presentation=presentation)
    assert type(collected) is str and collected == baseline == SCRIPTS["answers"][case_id]
    expected_requests = deepcopy(before_client.requests)
    if case_id in {"explicit_notice_details", "journey_disruption_question"}:
        # Only UI-covered disruption answers add a narrative-only instruction.
        assert client.requests[-1]["instructions"].startswith(expected_requests[-1]["instructions"])
        assert "write only the requested disruption explanation" in client.requests[-1]["instructions"]
        expected_requests[-1]["instructions"] = client.requests[-1]["instructions"]
    assert client.requests == expected_requests
    assert transport.match_counts == before_http.match_counts and transport.miss_count == 0
    transport.assert_all_used()
    snapshot = presentation.snapshot
    assert snapshot is not None
    assert snapshot.origin.stop_id == 1162 and snapshot.origin.stop_name == "Richmond"
    expected = CASES[case_id]["answer_spec"]["expected_facts"]["departures"]
    assert [row.run_ref for row in snapshot.services] == [row["run_ref"] for row in expected]
    assert snapshot.requested_count == CASES[case_id]["limit"]
    assert snapshot.retrieved_at_utc == datetime(2026, 11, 28, tzinfo=timezone.utc)
    for row, golden in zip(snapshot.services, expected, strict=True):
        assert row.platform_number == golden["platform_number"] and row.delay_seconds == golden["delay_seconds"]
        assert row.delay_status == golden["delay_status"]
        assert row.scheduled_departure_utc == datetime.fromisoformat(golden["scheduled_departure_utc"])
        assert row.estimated_departure_utc == (datetime.fromisoformat(golden["estimated_departure_utc"])
                                               if golden["estimated_departure_utc"] else None)


def test_ordinary_board_keeps_station_identity_and_never_confirms_a_destination():
    presentation = PresentationCollector()
    _, client, _ = invoke("ordinary_departure_board", presentation=presentation)
    snapshot = presentation.snapshot
    assert snapshot.board_type == "ordinary_departures" and snapshot.destination is None
    assert all(row.confirmed_destination_stop_id is None for row in snapshot.services)
    assert [row.service_label for row in snapshot.services] == ["Belgrave service", "Lilydale service"]
    assert snapshot.passenger_search_description is None and snapshot.status == "ok"
    raw = tool_result(client)
    assert "origin" not in raw  # Name came from validated ToolContext, not another lookup.


def test_destination_snapshot_preserves_existing_descriptions_and_proof():
    presentation = PresentationCollector()
    _, client, _ = invoke(presentation=presentation)
    snapshot = presentation.snapshot
    raw = tool_result(client)["board"]["departures"][0]["departure"]
    assert snapshot.board_type == "destination_matches" and snapshot.destination.stop_id == 9002
    assert snapshot.destination.stop_name == "Blackburn"
    row = snapshot.services[0]
    assert row.confirmed_destination_stop_id == 9002 and row.destination_name == "Belgrave"
    assert row.service_label == raw["service_label"]
    assert row.departure_time_description == raw["departure_time_description"]
    assert row.passenger_delay_description == raw["passenger_delay_description"]


def test_no_estimate_or_platform_is_never_replaced_with_a_known_value():
    presentation = PresentationCollector()
    invoke("missing_platform_and_estimate", presentation=presentation)
    row = presentation.snapshot.services[0]
    assert row.estimated_departure_utc is row.platform_number is row.delay_seconds is None
    assert row.delay_status == "unknown" and "real-time estimate unavailable" in row.departure_time_description
    assert row.scheduled_departure_utc is not None


def test_partial_search_is_a_publishable_board_with_existing_uncertainty():
    presentation = PresentationCollector()
    _, client, _ = invoke("shortfall_earlier_unknown", presentation=presentation)
    snapshot = presentation.snapshot
    assert snapshot.status == "partial" and len(snapshot.services) == 1 and snapshot.requested_count == 3
    assert snapshot.passenger_search_description == tool_result(client)["passenger_search_description"]
    assert "earlier" in snapshot.passenger_search_description and snapshot.services[0].confirmed_destination_stop_id == 9002


@pytest.mark.parametrize("case_id,notice_id,category", [
    ("relevant_access_warning", 8101, "journey_relevant"),
    ("serious_alert_uncertain", 8102, "serious_uncertain"),
])
def test_notices_use_only_the_20a_main_selection_without_claiming_impact(case_id, notice_id, category):
    presentation = PresentationCollector()
    _, client, _ = invoke(case_id, presentation=presentation)
    snapshot = presentation.snapshot
    assert len(snapshot.notices) == 1 and not snapshot.all_clear_supported
    notice = snapshot.notices[0]
    assert notice.disruption_id == notice_id and notice.category == category and notice.impact_confirmed is False
    assert notice.associated_run_refs == ("bench-0",)
    assert notice.assessments[0].departure_index == 0 and notice.assessments[0].run_ref == "bench-0"
    assert notice.description == tool_result(client)["board"]["departures"][0]["associated_disruptions"][0]["description"]
    if category == "serious_uncertain":
        assert notice.from_date is notice.to_date is None and notice.disruption_status == "Planned"


@pytest.mark.parametrize("case_id", ["southern_cross_additional", "explicit_notice_details", "journey_disruption_question"])
def test_broad_notices_remain_in_text_tool_evidence_but_not_the_snapshot(case_id):
    presentation = PresentationCollector()
    _, client, _ = invoke(case_id, presentation=presentation)
    assert presentation.snapshot.notices == () and not presentation.snapshot.all_clear_supported
    board = tool_result(client)["board"]
    assert board["departures"][0]["associated_disruptions"][0]["disruption_id"] == 8103
    assert len(board["passenger_notice_selection"]["on_request"]) == 2
    assert presentation.snapshot.services[0].disruption_ids == (8103,)


def test_snapshot_does_not_depend_on_developer_tracing(monkeypatch):
    monkeypatch.setattr(agent, "AgentTrace", Mock(side_effect=AssertionError("Do not instantiate a trace")))
    presentation = PresentationCollector()
    invoke(presentation=presentation)
    assert presentation.snapshot is not None


def test_trace_contents_remain_identical_with_or_without_the_collector():
    traces = [AgentTrace(), AgentTrace()]
    invoke("relevant_access_warning", trace=traces[0])
    invoke("relevant_access_warning", trace=traces[1], presentation=PresentationCollector())
    # Service timings are already non-deterministic diagnostics, unrelated to the bridge.
    left, right = traces[0].as_dict(), traces[1].as_dict()
    for trace in (left, right):
        trace["tool_calls"][-1]["diagnostics"].pop("timings")
        trace["tool_calls"][-1]["diagnostics"]["pattern_budget"].pop("total_service_seconds")
    assert left == right


def test_views_come_from_tools_never_from_the_llm_markdown():
    presentation = PresentationCollector()
    fake_text = "Estimated 11:59 pm. Platform 99. This deliberately scripted answer is not card data."
    text, _, _ = invoke(presentation=presentation, answer=fake_text)
    assert text == fake_text
    assert presentation.snapshot.services[0].platform_number == "9"
    assert "11:02 am" in presentation.snapshot.services[0].departure_time_description


@pytest.mark.parametrize("failure", [
    APIError("private-sdk-error", request=httpx.Request("POST", "https://example.invalid"), body=None),
    RuntimeError("unexpected"), KeyboardInterrupt(),
    SimpleNamespace(status="incomplete", output=[], output_text=""),
    SimpleNamespace(status="completed", output=[], output_text=""),
])
def test_failure_after_provisional_capture_rolls_back_the_snapshot(failure):
    presentation = PresentationCollector()
    expected = type(failure) if isinstance(failure, BaseException) and not isinstance(failure, APIError) else agent.AgentError
    with pytest.raises(expected):
        invoke(presentation=presentation, fail_on=4, failure=failure)
    assert presentation.snapshot is None and presentation._pending is None


def test_a_later_failed_tool_invalidates_an_earlier_successful_board():
    presentation = PresentationCollector()
    steps = [*SCRIPTS["calls"]["one_confirmed"], {"tool": "not_a_tool", "arguments": {}}, {"answer": "Some information is unavailable."}]
    text, _, transport = invoke(presentation=presentation, steps=steps)
    assert text == "Some information is unavailable." and presentation.snapshot is None
    transport.assert_all_used()


@pytest.mark.parametrize("variant", ["ambiguous", "empty", "failure"])
def test_a_later_station_problem_discards_the_provisional_board(variant):
    def modify(fixture):
        stops = [{"stop_id": 7001, "stop_name": "Richards"}, {"stop_id": 7002, "stop_name": "Richfield"}] if variant == "ambiguous" else []
        fixture["responses"].append({"request": {"method": "GET", "path": "/v3/search/Rich", "query": {
            "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
            "response": {"status_code": 503 if variant == "failure" else 200,
                         "body": {"stops": [{**stop, "route_type": 0} for stop in stops]}}})
    presentation = PresentationCollector()
    steps = [*SCRIPTS["calls"]["one_confirmed"], {"tool": "search_stations", "arguments": {"query": "Rich"}}]
    text, _, transport = invoke(presentation=presentation, conversation=ConversationState(), steps=steps, modify=modify)
    assert presentation.snapshot is None
    assert "?" in text or "try again" in text
    transport.assert_all_used()


def test_second_departure_board_is_not_merged_or_selected_even_for_the_same_arguments():
    presentation = PresentationCollector()
    steps = [*SCRIPTS["calls"]["one_confirmed"], SCRIPTS["calls"]["one_confirmed"][-1], {"answer": "Two lookups completed."}]
    text, _, transport = invoke(presentation=presentation, steps=steps)
    assert text == "Two lookups completed." and presentation.snapshot is None
    assert transport.match_counts == (1, 1, 2, 2)  # Deliberately requested twice, never added by the collector.


def test_failed_departure_lookup_cannot_publish_an_empty_success_board():
    def unavailable(fixture):
        fixture["responses"][2]["response"] = {"status_code": 503, "body": {"message": "Synthetic failure"}}
    presentation = PresentationCollector()
    _, _, transport = invoke(presentation=presentation, modify=unavailable, answer="Departure data is unavailable.")
    assert presentation.snapshot is None and transport.match_counts == (1, 1, 1, 0)


def test_clarification_only_turn_has_no_snapshot():
    presentation = PresentationCollector()
    state = ConversationState()
    client = Client([{"answer": "Which Melbourne train station would you like departures from?"}], collector=presentation)
    assert agent.answer_question("What about the next two?", client=client, model="scripted", conversation=state,
                                 presentation=presentation) == "Which Melbourne train station would you like departures from?"
    assert presentation.snapshot is None and len(client.requests) == 1


def test_fresh_collectors_are_isolated_and_sequential_reuse_clears_stale_snapshots():
    first, second = PresentationCollector(), PresentationCollector()
    invoke(presentation=first)
    previous = first.snapshot.model_dump_json()
    invoke("ordinary_departure_board", presentation=second)
    assert first.snapshot.model_dump_json() == previous and second.snapshot.board_type == "ordinary_departures"
    with pytest.raises(ValueError):
        agent.answer_question("", client=Client([]), model="scripted", presentation=first)
    assert first.snapshot is None and second.snapshot is not None
    invoke(presentation=first)
    assert first.snapshot is not None and second.snapshot.board_type == "ordinary_departures"


def test_source_data_and_context_are_neither_mutated_nor_retained_by_reference():
    _, client, _ = invoke("relevant_access_warning")
    result, context = tool_result(client), resolved_context()
    original = deepcopy(result)
    presentation = PresentationCollector()
    args = {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 1}
    presentation.record_tool("get_departures_to_destination", args, result, context)
    assert presentation.snapshot is None and result == original
    result["board"]["departures"][0]["departure"]["platform_number"] = "99"
    result["board"]["departures"][0]["associated_disruptions"][0]["description"] = "Changed"
    context.resolved_stations[1162]["stop_name"] = "Changed"
    presentation.publish()
    assert presentation.snapshot.services[0].platform_number == "9"
    assert presentation.snapshot.origin.stop_name == "Richmond"
    assert presentation.snapshot.notices[0].description == original["board"]["departures"][0]["associated_disruptions"][0]["description"]


def test_snapshot_has_safe_json_roundtrip_and_immutable_fields():
    presentation = PresentationCollector()
    invoke("relevant_access_warning", presentation=presentation)
    snapshot = presentation.snapshot
    assert DepartureSnapshot.model_validate_json(snapshot.model_dump_json()) == snapshot
    assert json.loads(snapshot.model_dump_json()) == snapshot.model_dump(mode="json")
    with pytest.raises(ValidationError):
        snapshot.origin.stop_name = "Changed"
    with pytest.raises(ValidationError):
        snapshot.services[0].platform_number = "99"
    assert isinstance(snapshot.services, tuple) and isinstance(snapshot.notices, tuple)


def test_serialization_allowlist_excludes_raw_payloads_credentials_urls_and_trace(caplog):
    _, client, _ = invoke("relevant_access_warning")
    result = tool_result(client)
    for item in (result, result["board"], result["board"]["departures"][0]["departure"]):
        item.update(api_key="private-api-key", signed_url="https://private.invalid/?signature=secret", raw_pattern={"secret": "private"}, trace={"secret": "private"})
    result["board"]["departures"][0]["associated_disruptions"][0]["description"] += " private-api-key https://private.invalid/?signature=secret Authorization: Bearer abc"
    presentation = PresentationCollector()
    presentation.record_tool("get_departures_to_destination", {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 1},
                             result, resolved_context(), secrets=("private-api-key",))
    presentation.publish()
    text = presentation.snapshot.model_dump_json()
    for private in ("private-api-key", "https://", "signature", "raw_pattern", '"trace"', "Bearer abc"):
        assert private not in text and private not in caplog.text


@pytest.mark.parametrize("mutation", ["wrong_origin", "wrong_destination", "unvalidated_station", "missing_warning",
    "unknown_notice_ref", "general_notice_in_main", "all_clear", "impact_confirmed", "wrong_notice_id", "naive_time", "extra_service", "unhashable_status"])
def test_malformed_presentation_inputs_suppress_publication_without_raising(mutation):
    _, client, _ = invoke("relevant_access_warning")
    result, context = tool_result(client), resolved_context()
    args = {"origin_stop_id": 1162, "destination_stop_id": 9002, "limit": 1}
    selection = result["board"]["passenger_notice_selection"]
    if mutation == "wrong_origin": result["board"]["stop_id"] = 7000
    elif mutation == "wrong_destination": result["destination"]["stop_id"] = 7000
    elif mutation == "unvalidated_station": context.resolved_stations.pop(9002)
    elif mutation == "missing_warning": result.update(status="partial", passenger_search_description=None)
    elif mutation == "unknown_notice_ref": selection["main"][0]["notice_ref"] = "__import__('os').system('bad')"
    elif mutation == "general_notice_in_main": selection["main"][0]["category"] = "general_notice"
    elif mutation == "all_clear": selection["all_clear_supported"] = True
    elif mutation == "impact_confirmed": selection["main"][0]["impact_confirmed"] = True
    elif mutation == "wrong_notice_id": selection["main"][0]["disruption_id"] = 9999
    elif mutation == "naive_time": result["checked_at_utc"] = "2026-11-28T00:00:00"
    elif mutation == "unhashable_status": result["status"] = {"unexpected": True}
    else: result["board"]["departures"] *= 2
    presentation = PresentationCollector()
    presentation.record_tool("get_departures_to_destination", args, result, context)
    presentation.publish()
    assert presentation.snapshot is None


def test_invalid_projection_cannot_change_the_agents_final_answer(monkeypatch):
    original = agent.execute_tool
    def malformed(name, args, context, *, on_result=None):
        def observe(arguments, result):
            invalid = deepcopy(result)
            if name == "get_departures_to_destination": invalid["checked_at_utc"] = "invalid"
            if on_result: on_result(arguments, invalid)
        return original(name, args, context, on_result=observe)
    monkeypatch.setattr(agent, "execute_tool", malformed)
    presentation = PresentationCollector()
    text, _, _ = invoke(presentation=presentation)
    assert text == SCRIPTS["answers"]["one_confirmed"] and presentation.snapshot is None


def test_from_env_forwards_only_the_optional_collector_and_keeps_the_return_string(monkeypatch):
    monkeypatch.setattr(agent, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setenv("OPENAI_MODEL", "scripted")
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", "scripted")
    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(agent, "OpenAI", Mock(return_value=client))
    answer = Mock(return_value="Unchanged answer")
    monkeypatch.setattr(agent, "answer_question", answer)
    presentation = PresentationCollector()
    assert agent.answer_question_from_env("Question", presentation=presentation) == "Unchanged answer"
    answer.assert_called_once_with("Question", client=answer.call_args.kwargs["client"], model="scripted", presentation=presentation)
    assert isinstance(answer.call_args.kwargs["client"], agent.PaidClient)
    assert answer.call_args.kwargs["client"]._client is client


@pytest.mark.parametrize("missing", ["OPENAI_API_KEY", "OPENAI_MODEL"])
def test_missing_from_env_configuration_clears_any_previous_snapshot(monkeypatch, missing):
    presentation = PresentationCollector()
    invoke(presentation=presentation)
    monkeypatch.setattr(agent, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setenv("OPENAI_MODEL", "scripted")
    monkeypatch.delenv(missing)
    with pytest.raises(agent.AgentError):
        agent.answer_question_from_env("Question", presentation=presentation)
    assert presentation.snapshot is None


@pytest.mark.parametrize("board_type", ["ordinary", "destination"])
def test_successful_empty_boards_preserve_their_scope_without_inventing_a_service(board_type):
    def empty(fixture):
        board_entry = fixture["responses"][1 if board_type == "ordinary" else 2]
        board_entry["response"]["body"]["departures"] = []
    presentation = PresentationCollector()
    invoke("ordinary_departure_board" if board_type == "ordinary" else "one_confirmed",
           presentation=presentation, modify=empty)
    snapshot = presentation.snapshot
    assert snapshot is not None and snapshot.services == () and not snapshot.all_clear_supported
    assert snapshot.board_type == ("ordinary_departures" if board_type == "ordinary" else "destination_matches")
    if board_type == "destination":
        assert snapshot.destination.stop_id == 9002 and "No confirmed matching services" in snapshot.passenger_search_description


def test_zero_confirmed_matches_with_unknown_patterns_is_a_partial_snapshot_not_an_api_error():
    def incomplete(fixture):
        fixture["responses"][3]["response"]["body"]["departures"][0].pop("departure_sequence")
    presentation = PresentationCollector()
    invoke(presentation=presentation, modify=incomplete)
    snapshot = presentation.snapshot
    assert snapshot.status == "partial" and snapshot.services == ()
    assert "could not be verified" in snapshot.passenger_search_description and not snapshot.all_clear_supported


@pytest.mark.parametrize("ids", [None, []])
def test_missing_association_information_is_different_from_an_empty_id_list(ids):
    def change(fixture):
        fixture["responses"][1]["response"]["body"]["departures"][0]["disruption_ids"] = ids
    presentation = PresentationCollector()
    invoke("ordinary_departure_board", presentation=presentation, modify=change)
    assert presentation.snapshot.services[0].disruption_ids == (None if ids is None else ())
    assert presentation.snapshot.all_clear_supported is False


def test_unresolved_notice_ids_remain_unknown_without_an_all_clear():
    dataset = json.loads((EVALS / "dataset.json").read_text(encoding="utf-8"))
    case = next(row for row in dataset["cases"] if row["case_id"] == "unresolved_disruption_id")
    fixture = FixtureTransport.from_file(EVALS / case["fixture"])
    presentation = PresentationCollector()
    client = Client([*({"tool": call["name"], "arguments": call["arguments"]} for call in case["expected_calls"]),
                     {"answer": "Notice details are unavailable."}], collector=presentation)
    with fixture.reference_time():
        agent.answer_question(case["question"], client=client, model="scripted", presentation=presentation,
                              ptv_config=fixture.config, ptv_transport=fixture)
    fixture.assert_all_used()
    raw = tool_result(client)["board"]["departures"][0]
    assert presentation.snapshot.services[0].unresolved_disruption_ids == tuple(raw["unresolved_disruption_ids"])
    assert presentation.snapshot.services[0].unresolved_disruption_ids
    assert not presentation.snapshot.all_clear_supported


def test_ordinary_board_does_not_infer_a_stop_from_the_service_destination_label():
    def change(fixture):
        fixture["responses"][1]["response"]["body"]["runs"]["bench-0"]["destination_name"] = "Blackburn"
    presentation = PresentationCollector()
    invoke("ordinary_departure_board", presentation=presentation, modify=change)
    assert presentation.snapshot.services[0].service_label == "Blackburn service"
    assert presentation.snapshot.services[0].confirmed_destination_stop_id is None and presentation.snapshot.destination is None


def test_the_bridge_does_not_sort_an_ordinary_board_or_drop_unknown_fields():
    def reverse(fixture):
        fixture["responses"][1]["response"]["body"]["departures"].reverse()
    presentation = PresentationCollector()
    invoke("ordinary_departure_board", presentation=presentation, modify=reverse)
    assert [row.run_ref for row in presentation.snapshot.services] == ["bench-1", "bench-0"]


def test_missing_service_identity_and_times_remain_missing_in_an_ordinary_board():
    def missing(fixture):
        rows = fixture["responses"][1]["response"]["body"]["departures"]
        rows[:] = rows[:1]
        rows[0].update(run_ref=None, scheduled_departure_utc=None, estimated_departure_utc=None, platform_number=None)
    presentation = PresentationCollector()
    invoke("ordinary_departure_board", presentation=presentation, modify=missing)
    row = presentation.snapshot.services[0]
    assert row.run_ref is row.service_label is row.destination_name is None
    assert row.scheduled_departure_utc is row.estimated_departure_utc is row.platform_number is None
    assert row.delay_seconds is None and row.delay_status == "unknown"
    assert row.departure_time_description == "Scheduled time unavailable; real-time estimate unavailable."


def test_different_board_types_in_one_turn_fall_back_to_no_snapshot():
    def extra_ordinary(fixture):
        entry = deepcopy(fixture["responses"][2])
        entry["request"]["query"]["max_results"] = "1"
        fixture["responses"].append(entry)
    steps = [*SCRIPTS["calls"]["one_confirmed"], {"tool": "get_departures_with_disruptions", "arguments": {"stop_id": 1162, "limit": 1}},
             {"answer": "The requested information was retrieved."}]
    presentation = PresentationCollector()
    invoke(presentation=presentation, steps=steps, modify=extra_ordinary)
    assert presentation.snapshot is None


def test_multi_turn_follow_up_uses_new_service_data_and_keeps_old_snapshot_immutable():
    data = json.loads((EVALS / "multiturn_dataset.json").read_text(encoding="utf-8"))
    scenario = next(row for row in data["scenarios"] if row["scenario_id"] == "retain_station_context")
    state, snapshots = ConversationState(), []
    for turn in scenario["turns"]:
        fixture = FixtureTransport.from_file(EVALS / turn["fixture"])
        presentation = PresentationCollector()
        client = Client([*({"tool": call["name"], "arguments": call["arguments"]} for call in turn["expected_calls"]),
                         {"answer": "Fresh services for this turn."}], collector=presentation)
        with fixture.reference_time():
            answer = agent.answer_question(turn["question"], client=client, model="scripted", conversation=state,
                ptv_config=fixture.config, ptv_transport=fixture, presentation=presentation)
        assert answer == "Fresh services for this turn."
        fixture.assert_all_used()
        snapshots.append(presentation.snapshot)
    assert state.station_name == "Richmond" and state.departure_limit == 2
    assert snapshots[0].requested_count == 3 and snapshots[1].requested_count == 2
    assert len(snapshots[0].services) == 3 and len(snapshots[1].services) == 2
    assert {row.run_ref for row in snapshots[0].services}.isdisjoint(row.run_ref for row in snapshots[1].services)
    assert snapshots[0].retrieved_at_utc < snapshots[1].retrieved_at_utc
    assert snapshots[0].origin.stop_name == snapshots[1].origin.stop_name == "Richmond"


def test_independent_conversations_do_not_share_collector_state():
    first, second = PresentationCollector(), PresentationCollector()
    one, two = ConversationState(), ConversationState()
    invoke(presentation=first, conversation=one)
    first_json = first.snapshot.model_dump_json()
    invoke("ordinary_departure_board", presentation=second, conversation=two)
    assert one.destination_name == "Blackburn" and two.destination_name is None
    second.reset()
    assert second.snapshot is None and first.snapshot.model_dump_json() == first_json


@pytest.mark.parametrize("trace_enabled", [False, True])
def test_omitted_collector_remains_the_existing_string_api(trace_enabled):
    trace = AgentTrace() if trace_enabled else None
    answer, client, transport = invoke(trace=trace)
    assert type(answer) is str and len(client.requests) == 4
    transport.assert_all_used()


def test_zero_delay_is_copied_as_a_matching_estimate_not_as_missing():
    def matching(fixture):
        row = fixture["responses"][2]["response"]["body"]["departures"][0]
        row["estimated_departure_utc"] = row["scheduled_departure_utc"]
    presentation = PresentationCollector()
    invoke(presentation=presentation, modify=matching)
    row = presentation.snapshot.services[0]
    assert row.estimated_departure_utc == row.scheduled_departure_utc and row.delay_seconds == 0
    assert row.delay_status == "matches_schedule" and "not a guarantee" in row.passenger_delay_description


def test_backend_failure_recovery_does_not_guess_which_board_to_publish():
    steps = [{"tool": "not_a_tool", "arguments": {}}, *SCRIPTS["calls"]["one_confirmed"], {"answer": "Recovered answer."}]
    presentation = PresentationCollector()
    text, _, _ = invoke(presentation=presentation, steps=steps)
    assert text == "Recovered answer." and presentation.snapshot is None


def test_collector_ignores_non_departure_successes():
    presentation = PresentationCollector()
    context = resolved_context()
    presentation.record_tool("get_line_disruptions", {"line_name": "Belgrave"}, {"ok": True, "status": "no_records"}, context)
    presentation.publish()
    assert presentation.snapshot is None


def test_from_env_client_cleanup_failure_discards_an_already_completed_projection(monkeypatch):
    monkeypatch.setenv("HOPWISE_ALLOWED_MODELS", "scripted")
    fixture = FixtureTransport(answer_quality.build_fixture(CASES["one_confirmed"], DATA))
    presentation = PresentationCollector()
    client = Client([*SCRIPTS["calls"]["one_confirmed"], {"answer": "Completed answer."}], collector=presentation)
    class Session:
        def __enter__(self): return client
        def __exit__(self, *args):
            raise APIError("private-cleanup-error", request=httpx.Request("POST", "https://example.invalid"), body=None)
    original = agent.answer_question
    def configured(*args, **kwargs):
        return original(*args, ptv_config=fixture.config, ptv_transport=fixture, **kwargs)
    monkeypatch.setattr(agent, "answer_question", configured)
    monkeypatch.setattr(agent, "OpenAI", lambda **kwargs: Session())
    monkeypatch.setattr(agent, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setenv("OPENAI_MODEL", "scripted")
    with fixture.reference_time(), pytest.raises(agent.AgentError):
        agent.answer_question_from_env("Next train?", presentation=presentation)
    assert presentation.snapshot is None
