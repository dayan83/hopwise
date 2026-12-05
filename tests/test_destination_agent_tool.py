from copy import deepcopy
import json
from pathlib import Path
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import httpx2
from openai import APIError
import pytest

import agent
import agent_tools
from agent_trace import AgentTrace
from conversation import ConversationState
import destination_service
from evals.fixture_transport import FixtureTransport
from evals.run import RecordingClient
from ptv import PTVConfig


ORIGIN, BLACKBURN, GLEN = 1162, 9002, 9006
A, B, C, D = "synthetic-BL-early", "synthetic-GW-nonmatch", "synthetic-BL-next", "synthetic-BL-failure"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Agent destination tests must not create live clients, load credentials or use networking")

    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def station(name, stop_id):
    return {"stop_name": name, "stop_id": stop_id, "stop_suburb": name, "route_type": 0}


def data(destination="Blackburn", destination_id=BLACKBURN):
    fixture = json.loads((Path(__file__).parent / "fixtures" / "destination_departures.json").read_text(encoding="utf-8"))
    fixture["responses"][:0] = [
        {"request": {"method": "GET", "path": f"/v3/search/{name}", "query": {
            "route_types": "0", "include_outlets": "false", "match_stop_by_suburb": "false", "match_route_by_suburb": "false"}},
         "response": {"status_code": 200, "body": {"stops": [station(name, stop_id)]}}}
        for name, stop_id in (("Richmond", ORIGIN), (destination, destination_id))]
    return fixture


def call(name, arguments, call_id):
    return SimpleNamespace(type="function_call", name=name, arguments=json.dumps(arguments), call_id=call_id)


class FakeClient:
    api_key = "private-fake-openai-key"

    def __init__(self, calls):
        self.responses = self
        self.calls = iter(calls)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        value = next(self.calls)
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(id=f"fake-{len(self.requests)}", model="fake-model", usage=None,
                               status="completed", output_text=value if isinstance(value, str) else "",
                               output=[] if isinstance(value, str) else [value])


def normal_calls(destination="Blackburn", destination_id=BLACKBURN, limit=3):
    return [call("search_stations", {"query": "Richmond"}, "origin-search"),
            call("search_stations", {"query": destination}, "destination-search"),
            call("get_departures_to_destination", {"origin_stop_id": ORIGIN, "destination_stop_id": destination_id,
                                                   "limit": limit}, "destination-departures"),
            "Confirmed fixture-backed services; the search is bounded and some candidates remain unverified."]


def outputs(client):
    return [item for item in client.requests[-1]["input"]
            if isinstance(item, dict) and item.get("type") == "function_call_output"]


def run(fixture, calls=None, *, conversation=None, trace=None,
        question="Show me the next three trains from Richmond to Blackburn."):
    transport = FixtureTransport(fixture)
    client = RecordingClient(FakeClient(calls or normal_calls()))
    with transport.reference_time():
        answer = agent.answer_question(question,
                                       client=client, model="fake-model", trace=trace, conversation=conversation,
                                       ptv_config=transport.config, ptv_transport=transport)
    return answer, client, transport


@pytest.mark.parametrize("name, target, expected_runs", [("Blackburn", BLACKBURN, [C, A]), ("Glen Waverley", GLEN, [B])])
def test_destination_query_resolves_both_stations_and_uses_existing_service(name, target, expected_runs, monkeypatch):
    fetch = Mock(wraps=destination_service.get_departures_to_destination)
    monkeypatch.setattr(destination_service, "get_departures_to_destination", fetch)
    trace = AgentTrace()
    _, recording, transport = run(data(name, target), normal_calls(name, target), trace=trace,
                                  question=f"Show me the next three trains from Richmond to {name}.")
    client = recording._client
    assert len(client.requests) == 4 and agent.MAX_TOOL_ROUNDS == 5
    assert [item["tool_name"] for item in trace.tool_calls] == ["search_stations", "search_stations", "get_departures_to_destination"]
    sent = json.loads(outputs(client)[-1]["output"])
    assert outputs(client)[-1]["call_id"] == "destination-departures"
    assert [row["departure"]["run_ref"] for row in sent["board"]["departures"]] == expected_runs
    assert sent["origin"]["stop_id"] == ORIGIN and sent["destination"]["stop_id"] == target
    assert sent["limit"] == 3 and sent["status"] == "partial"
    assert sent["search_metadata"]["candidates_examined"] == 4
    assert sent["search_metadata"]["unknown_verifications"] == 1
    assert "candidates" not in sent and "departures" not in sent["search_metadata"]
    assert all(set(row) == {"departure", "associated_disruptions", "unresolved_disruption_ids"}
               for row in sent["board"]["departures"])
    assert transport.match_counts == (1,) * 8
    args = fetch.call_args
    assert args.args == (ORIGIN, target)
    assert args.kwargs["limit"] == 3 and args.kwargs["candidate_limit"] == 20 and args.kwargs["max_pattern_requests"] == 10
    assert args.kwargs["config"] == transport.config and args.kwargs["transport"] is transport
    assert trace.tool_calls[-1]["arguments"] == {"origin_stop_id": ORIGIN, "destination_stop_id": target, "limit": 3}
    assert recording.requested_tool_calls[-1]["arguments"] == trace.tool_calls[-1]["arguments"]
    assert recording.requested_tool_calls[-1]["omitted_argument_fields"] is False
    assert trace.tool_calls[-1]["result"]["search_metadata"] == sent["search_metadata"]


def test_timing_notice_and_relevance_serializer_is_reused_without_losing_uncertainty():
    _, recording, _ = run(data())
    sent = json.loads(outputs(recording._client)[-1]["output"])
    first, second = sent["board"]["departures"]
    assert first["departure"]["estimated_departure_utc"] is None
    assert "real-time estimate unavailable" in first["departure"]["departure_time_description"]
    assert first["unresolved_disruption_ids"] == [7999]
    assert second["departure"]["scheduled_local"] == "2026-11-25 17:05:00 AEDT"
    assert second["departure"]["estimated_local"] == "2026-11-25 17:07:00 AEDT"
    assert second["departure"]["platform_number"] == "10"
    assert second["departure"]["passenger_delay_description"] == "About 2 minutes late (estimated)."
    notice = second["associated_disruptions"][0]
    assert notice["disruption_id"] == 7001 and notice["disruption_status"] == "Current"
    assert notice["relevance"]["location_status"] == "boarding_station_listed"
    assert sent["board"]["contextual_notices"][0]["disruption_id"] == 7002
    assert sent["board"]["route_notices"]["2101"][0]["disruption_id"] == 7003


@pytest.mark.parametrize("role, code", [("origin_stop_id", "unverified_origin_stop_id"),
                                      ("destination_stop_id", "unverified_destination_stop_id")])
def test_invented_station_ids_are_rejected_before_any_departure_or_pattern_request(role, code):
    calls = normal_calls()
    args = {"origin_stop_id": ORIGIN, "destination_stop_id": BLACKBURN, "limit": 3, role: 999999}
    calls[2] = call("get_departures_to_destination", args, "invalid")
    trace = AgentTrace()
    _, recording, transport = run(data(), calls, trace=trace)
    assert json.loads(outputs(recording._client)[-1]["output"])["error"]["code"] == code
    assert transport.match_counts == (1, 1, 0, 0, 0, 0, 0, 0)
    assert trace.tool_calls[-1]["ok"] is False


@pytest.mark.parametrize("role", ["origin", "destination"])
def test_ambiguous_station_ends_turn_with_clarification_and_no_departure_request(role):
    fixture = data()
    index = 0 if role == "origin" else 1
    query = "Ric" if role == "origin" else "Black"
    fixture["responses"][index]["request"]["path"] = "/v3/search/" + query
    fixture["responses"][index]["response"]["body"]["stops"] = [station(query + " East", 8001), station(query + " West", 8002)]
    calls = normal_calls()
    calls[index] = call("search_stations", {"query": query}, "ambiguous")
    trace = AgentTrace()
    answer, recording, transport = run(fixture, calls, trace=trace)
    assert "Which station do you mean" in answer and query + " East" in answer and query + " West" in answer
    assert len(recording._client.requests) == index + 1
    assert sum(transport.match_counts[2:]) == 0
    assert trace.status == "completed"


def test_known_ids_alone_do_not_authorize_destination_tool_and_both_searches_are_required():
    context = agent_tools.ToolContext(known_stop_ids={ORIGIN, BLACKBURN})
    result = agent_tools.execute_tool("get_departures_to_destination", json.dumps({
        "origin_stop_id": ORIGIN, "destination_stop_id": BLACKBURN}), context)
    assert result["error"]["code"] == "unverified_origin_stop_id"


def test_nonselected_ids_from_an_exact_match_search_are_not_authorized():
    fixture = data()
    fixture["responses"][0]["response"]["body"]["stops"].append(station("East Richmond", 8001))
    calls = normal_calls()
    calls[2] = call("get_departures_to_destination", {"origin_stop_id": 8001, "destination_stop_id": BLACKBURN, "limit": 3}, "wrong-choice")
    _, recording, transport = run(fixture, calls)
    assert json.loads(outputs(recording._client)[-1]["output"])["error"]["code"] == "unverified_origin_stop_id"
    assert sum(transport.match_counts[2:]) == 0


def test_unknown_earlier_candidate_is_counted_without_sending_its_departure_records():
    fixture = data()
    source = fixture["responses"][2]["response"]["body"]
    source["departures"] = [row for row in source["departures"] if row["run_ref"] in (A, D)]
    _, recording, _ = run(fixture, normal_calls(limit=1), question="When is the next train from Richmond to Blackburn?")
    sent = json.loads(outputs(recording._client)[-1]["output"])
    assert [row["departure"]["run_ref"] for row in sent["board"]["departures"]] == [A]
    assert sent["search_metadata"]["unknown_verifications"] == 1
    assert D not in json.dumps(sent)
    assert sent["ordering_scope"] == "confirmed_matches_within_inspected_candidates"
    policy = " ".join(agent.INSTRUCTIONS.split())
    assert "that these are globally the next matching trains" in policy
    assert "Intentionally unchecked later candidates do not imply an earlier unverified match" in policy


def test_duplicate_only_buffer_does_not_exhaust_unique_selection_or_claim_global_absence():
    fixture = data()
    source = fixture["responses"][2]["response"]["body"]
    nonmatching = next(row for row in source["departures"] if row["run_ref"] == B)
    source["departures"] = [deepcopy(nonmatching) for _ in range(20)]
    trace = AgentTrace()
    _, recording, _ = run(fixture, trace=trace)
    sent = json.loads(outputs(recording._client)[-1]["output"])
    assert sent["ok"] is True and sent["status"] == "ok" and sent["board"]["departures"] == []
    assert sent["reason"] == "no_confirmed_matches_within_search"
    assert sent["search_metadata"]["search_limit_reached"] is False
    assert sent["search_metadata"]["source_coverage"] == "unknown"
    assert sent["search_metadata"]["confirmed_non_matches"] == 1
    assert trace.tool_calls[-1]["diagnostics"]["preselection"]["duplicate_excluded"] == 19
    assert trace.tool_calls[-1]["diagnostics"]["ordering"]["global_ordering_established"] is False


def test_all_pattern_failures_are_an_inconclusive_search_not_no_service():
    fixture = data()
    for entry in fixture["responses"]:
        if entry["request"]["path"].startswith("/v3/pattern/"):
            entry["response"] = {"status_code": 503, "body": {"message": "Unavailable"}}
    _, recording, _ = run(fixture)
    sent = json.loads(outputs(recording._client)[-1]["output"])
    assert sent["ok"] is True and sent["status"] == "partial" and sent["board"]["departures"] == []
    assert sent["reason"] == "no_confirmed_matches_unverifiable"
    assert sent["search_metadata"]["unknown_verifications"] == 4
    assert sent["search_metadata"]["confirmed_non_matches"] == 0


def test_unverified_direct_search_preserves_unknowns_without_claiming_transfers_are_required():
    fixture = data()
    for entry in fixture["responses"]:
        if entry["request"]["path"].startswith("/v3/pattern/"):
            for departure in entry["response"]["body"].get("departures", []):
                departure.pop("departure_sequence", None)
    explanation = "No matching trains could be confirmed in this lookup. Other services may be available."
    calls = normal_calls()
    calls[-1] = explanation
    answer, recording, transport = run(fixture, calls)
    result = json.loads(outputs(recording._client)[-1]["output"])
    assert result["status"] == "partial" and result["board"]["departures"] == []
    assert result["search_metadata"]["unknown_verifications"] == 4
    assert result["search_metadata"]["confirmed_non_matches"] == 0
    assert answer == explanation and answer != agent.JOURNEY_PLANNING_LIMITATION
    assert "no direct service exists" not in answer and "change trains" not in answer
    assert [item["tool_name"] for item in recording.requested_tool_calls] == [
        "search_stations", "search_stations", "get_departures_to_destination"]
    for request in recording._client.requests:
        assert "not proof that no direct service exists or that no trains operate" in " ".join(request["instructions"].split())
    transport.assert_all_used()
    assert transport.miss_count == 0


def test_source_board_failure_returns_controlled_error_without_an_empty_success_board():
    fixture = data()
    fixture["responses"][2]["response"] = {"status_code": 503, "body": {"message": "Unavailable"}}
    _, recording, transport = run(fixture)
    sent = json.loads(outputs(recording._client)[-1]["output"])
    assert sent["ok"] is False and sent["status"] == "unavailable" and sent["error"]["code"] == "data_unavailable"
    assert sent["reason"] == "departure_board_unavailable" and "board" not in sent
    assert sent["search_metadata"]["candidates_received"] is None
    assert sum(transport.match_counts[3:]) == 0


def test_destination_query_with_conversation_stores_validated_origin_destination_and_count():
    state = ConversationState("Flinders Street", 5)
    run(data(), conversation=state)
    assert state.preferences() == {"station_name": "Richmond", "departure_limit": 3, "destination_name": "Blackburn"}
    # The optional time preference is omitted from unfiltered prompt data.
    assert set(vars(state)) == {"station_name", "departure_limit", "destination_name", "departure_window", "continuation", "pending_clarification"}
    assert state.departure_window is None and state.continuation is not None
    assert state.pending_clarification is None


@pytest.mark.parametrize("destination_first", [False, True])
def test_model_failure_after_destination_search_never_remembers_destination(destination_first):
    state = ConversationState("Flinders Street", 5)
    fixture = data()
    transport = FixtureTransport(fixture)
    searches = normal_calls()[:2]
    if destination_first:
        searches.reverse()
    client = FakeClient([*searches, APIError("private-sdk-body", request=httpx.Request("POST", "https://private.invalid"), body=None)])
    with transport.reference_time(), pytest.raises(agent.AgentError):
        agent.answer_question("Richmond to Blackburn?", client=client, model="fake", conversation=state,
                              ptv_config=transport.config, ptv_transport=transport)
    assert state.preferences() == {"station_name": "Flinders Street", "departure_limit": 5}
    assert sum(transport.match_counts[2:]) == 0


def test_two_rejected_ids_can_be_corrected_without_increasing_five_round_limit():
    calls = normal_calls()
    calls[2:2] = [call("get_departures_to_destination", {"origin_stop_id": 999, "destination_stop_id": BLACKBURN, "limit": 3}, "bad-origin"),
                  call("get_departures_to_destination", {"origin_stop_id": ORIGIN, "destination_stop_id": 999, "limit": 3}, "bad-destination")]
    _, recording, transport = run(data(), calls)
    assert len(recording._client.requests) == 6
    assert recording._client.requests[-1]["tool_choice"] == "none"
    assert transport.match_counts == (1,) * 8


@pytest.mark.parametrize("extra", [{"candidate_limit": 1000}, {"max_pattern_requests": 1000}, {"limit": True},
                                  {"limit": 11}, {"origin_stop_id": "1162"}, {"destination_stop_id": False}])
def test_invalid_or_unrestricted_tool_arguments_are_rejected_without_any_api(extra):
    args = {"origin_stop_id": ORIGIN, "destination_stop_id": BLACKBURN, "limit": 3, **extra}
    result = agent_tools.execute_tool("get_departures_to_destination", json.dumps(args), agent_tools.ToolContext())
    assert result["error"]["code"] == "invalid_arguments"


def test_runtime_default_three_and_strict_model_schema_do_not_expose_budgets():
    args = agent_tools.DestinationDeparturesArguments(origin_stop_id=ORIGIN, destination_stop_id=BLACKBURN)
    assert args.limit == 3
    definition = next(tool for tool in agent_tools.TOOL_DEFINITIONS if tool["name"] == "get_departures_to_destination")
    assert set(definition["parameters"]["properties"]) == {"origin_stop_id", "destination_stop_id", "limit"}
    assert set(definition["parameters"]["required"]) == {"origin_stop_id", "destination_stop_id", "limit"}
    assert definition["parameters"]["additionalProperties"] is False
    assert agent_tools.TOOL_DEFINITIONS[0]["parameters"] == agent_tools.SearchStationsArguments.model_json_schema()
    assert agent_tools.TOOL_DEFINITIONS[1]["parameters"] == agent_tools.DeparturesArguments.model_json_schema()


def test_omitted_runtime_count_is_validated_as_three_and_recorded_separately_from_request():
    calls = normal_calls()
    calls[2] = call("get_departures_to_destination", {"origin_stop_id": ORIGIN, "destination_stop_id": BLACKBURN}, "default-count")
    trace = AgentTrace()
    _, recording, _ = run(data(), calls, trace=trace)
    assert "limit" not in recording.requested_tool_calls[-1]["arguments"]
    assert trace.tool_calls[-1]["arguments"]["limit"] == 3
    assert json.loads(outputs(recording._client)[-1]["output"])["limit"] == 3


def test_successful_destination_search_order_does_not_determine_persistent_origin():
    calls = normal_calls()
    calls[0], calls[1] = calls[1], calls[0]
    state = ConversationState()
    run(data(), calls, conversation=state)
    assert state.preferences() == {"station_name": "Richmond", "departure_limit": 3, "destination_name": "Blackburn"}


def test_two_station_ids_from_previous_turn_are_not_reused_in_a_new_question():
    calls = normal_calls()
    state = ConversationState()
    run(data(), calls, conversation=state)
    trace = AgentTrace()
    transport = FixtureTransport(data())
    client = FakeClient([calls[2], "Stale station IDs are unavailable."])
    with transport.reference_time(), pytest.raises(agent.AgentError, match="Fresh departure information"):
        agent.answer_question("Next Richmond to Blackburn trains?", client=client, model="fake", conversation=state,
                              trace=trace, ptv_config=transport.config, ptv_transport=transport)
    assert trace.tool_calls[0]["result"]["error"]["code"] == "unverified_origin_stop_id"
    assert sum(transport.match_counts) == 0


def test_general_question_continues_using_existing_departure_tool():
    fixture = data()
    fixture["responses"][2]["request"]["query"]["max_results"] = "3"
    calls = [normal_calls()[0], call("get_departures_with_disruptions", {"stop_id": ORIGIN, "limit": 3}, "general"), "General departures."]
    _, recording, transport = run(fixture, calls, question="What are the next trains from Richmond?")
    sent = json.loads(outputs(recording._client)[-1]["output"])
    assert sent["ok"] is True and len(sent["board"]["departures"]) == 3
    assert [item["tool_name"] for item in recording.requested_tool_calls] == ["search_stations", "get_departures_with_disruptions"]
    assert sum(transport.match_counts[4:]) == 0


def test_policy_keeps_destination_specific_grounding_and_existing_passenger_guardrails():
    policy = " ".join(agent.INSTRUCTIONS.split())
    for text in ("For a general departure question, call get_departures_with_disruptions",
                 "first search the boarding station and then the destination separately",
                 "Zero confirmed matches is not proof that no trains serve the destination",
                 "Use search_presentation for passenger coverage messages",
                 "For routine uncertainty, use only the supplied caption: Other services may be available.",
                 "Preserve any supplied information_warning and material disruption/accessibility warnings",
                 "without explaining search limits, candidate windows, earlier/later verification failures",
                 "passenger_delay_description verbatim", "When conversation preferences are supplied",
                 "association alone is not proof that a train is delayed or cancelled"):
        assert text in policy


def test_destination_traces_keep_validated_ids_and_counts_without_secrets_or_sdk_bodies(caplog, capsys):
    fixture = data()
    config = FixtureTransport(fixture).config
    for entry in fixture["responses"]:
        if entry["request"]["path"].endswith(f"/{D}/route_type/0"):
            entry["response"]["body"] = {"message": f"{config.api_key} {config.dev_id} {config.base_url}/v3/test?signature=private-signature"}
    trace = AgentTrace()
    with caplog.at_level("DEBUG"):
        _, recording, _ = run(fixture, trace=trace)
    diagnostic = json.dumps(trace.as_dict()) + json.dumps(recording.requested_tool_calls) + caplog.text
    for secret in (config.api_key, config.dev_id, config.base_url, "signature=", "private-signature", recording.api_key):
        assert secret not in diagnostic
    assert capsys.readouterr() == ("", "")


def test_a_failed_station_search_invalidates_prior_two_station_authorization(monkeypatch):
    transport = FixtureTransport(data())
    context = agent_tools.ToolContext(config=transport.config, transport=transport)
    agent_tools.execute_tool("search_stations", '{"query":"Richmond"}', context)
    agent_tools.execute_tool("search_stations", '{"query":"Blackburn"}', context)
    assert set(context.resolved_stations) == {ORIGIN, BLACKBURN}
    monkeypatch.setattr(agent_tools.ptv, "search_stations", Mock(side_effect=agent_tools.ptv.PTVRequestError("unavailable")))
    agent_tools.execute_tool("search_stations", '{"query":"Another station"}', context)
    result = agent_tools.execute_tool("get_departures_to_destination", json.dumps({
        "origin_stop_id": ORIGIN, "destination_stop_id": BLACKBURN, "limit": 3}), context)
    assert result["error"]["code"] == "unverified_origin_stop_id"
    assert sum(transport.match_counts[2:]) == 0
