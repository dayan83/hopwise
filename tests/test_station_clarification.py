"""Role-bound conversation resumption through real services and fixed HTTP responses."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
from types import SimpleNamespace

import httpx
import httpx2
import pytest

import agent
from agent_trace import AgentTrace
from conversation import (ConversationState, PendingClarification, clarification_reply,
                          DESTINATION_CLARIFICATION, ORIGIN_CLARIFICATION)
from departure_time import DepartureWindow
from evals.fixture_transport import FixtureTransport
from ptv import PTVConfig


FIXTURE = Path(__file__).with_name("fixtures") / "station_clarification.json"
NAMES = {5001: "Ringwood", 9001: "Flinders Street", 9002: "Blackburn", 1162: "Richmond"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Clarification regressions must never use credentials or live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def call(name, **arguments):
    return (name, arguments)


class Client:
    def __init__(self, script):
        self.responses = self
        self.script = iter(script)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        item = next(self.script)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return SimpleNamespace(status="completed", output=[], output_text=item)
        name, arguments = item
        return SimpleNamespace(status="completed", output_text="", output=[SimpleNamespace(
            type="function_call", name=name, arguments=json.dumps(arguments), call_id=f"call-{len(self.requests)}")])


def data(revision=0):
    text = FIXTURE.read_text(encoding="utf-8")
    if revision:
        # Independent changed board: new run identity, 00:07 UTC and platform 7.
        text = text.replace("clarification-5001-1", "clarification-5001-2")
        text = text.replace("00:05:00", "00:07:00").replace('"platform_number": "1"', '"platform_number": "7"')
    return json.loads(text)


def run(state, question, script, fixture=None):
    transport = FixtureTransport(fixture or data())
    client, trace = Client(script), AgentTrace()
    with transport.reference_time():
        answer = agent.answer_question(question, client=client, model="scripted", conversation=state,
            ptv_config=transport.config, ptv_transport=transport, trace=trace)
    assert transport.miss_count == 0
    return answer, client, trace, transport


def general(origin=5001):
    return [call("search_stations", query=NAMES[origin]),
            call("get_departures_with_disruptions", stop_id=origin, limit=3), "Fresh departure information."]


def journey(origin=5001, destination=9001):
    return [call("search_stations", query=NAMES[origin]), call("search_stations", query=NAMES[destination]),
            call("get_departures_to_destination", origin_stop_id=origin, destination_stop_id=destination, limit=3),
            "Ringwood to Flinders Street. The associated Ringwood lift notice reports an access restriction. "
            "It does not establish that this train is delayed or cancelled; wider journey impact is unknown."]


def pending(role="destination", intent="journey_disruptions", origin="Ringwood", destination=None):
    return PendingClarification(role, intent, origin, destination)


def clarification_payload(client):
    return next(json.loads(item["content"].split(": ", 1)[1]) for item in client.requests[0]["input"]
                if item.get("role") == "developer" and item["content"].startswith("Pending station clarification"))


def test_exact_three_turn_reported_conversation_retains_destination_role_and_disruption_intent():
    state = ConversationState()
    _, _, first, _ = run(state, "What are the next trains from Ringwood?", general())
    assert state.station_name == "Ringwood" and state.destination_name is None
    question = "Are there any disruptions and how will they affect my journey if I'm going to the city?"
    answer, _, second, transport = run(state, question, [DESTINATION_CLARIFICATION])
    assert answer == DESTINATION_CLARIFICATION
    assert state.pending_clarification == pending()
    assert not second.tool_calls and not any(transport.match_counts)

    answer, client, trace, transport = run(state, "Flinders Street", journey(), data(revision=1))
    assert state.station_name == "Ringwood" and state.destination_name == "Flinders Street"
    assert state.pending_clarification is None
    assert client.requests[0]["input"][-1] == {"role": "user", "content": "Flinders Street"}
    payload = clarification_payload(client)
    assert payload["reply_role"] == "destination" and payload["outstanding_intent"] == "journey_disruptions"
    assert payload["station_names_to_revalidate"] == {"origin": "Ringwood", "destination": "Flinders Street"}
    assert [item["tool_name"] for item in trace.tool_calls] == [
        "search_stations", "search_stations", "get_departures_to_destination"]
    result = trace.tool_calls[-1]["result"]
    departure = result["board"]["departures"][0]
    assert departure["departure"]["run_ref"] == "clarification-5001-2"
    assert departure["departure"]["scheduled_departure_utc"] == "2026-11-30T00:07:00Z"
    assert departure["departure"]["platform_number"] == "7"
    assert departure["departure"]["estimated_departure_utc"] is None
    assert [notice["disruption_id"] for notice in departure["associated_disruptions"]] == [7101]
    assert "unknown" in answer and "not establish" in answer
    assert "Departures from Flinders Street" not in answer
    assert len(first.tool_calls) == 2 and len(trace.tool_calls) == 3
    assert sum(transport.match_counts) == 4  # Two searches, one board, one pattern.
    assert "scheduled_departure_utc" not in json.dumps(client.requests[0]["input"])


@pytest.mark.parametrize("role, reply_text, origin, destination", [
    ("destination", "Flinders Street", 5001, 9001),
    ("destination", "Flinders", 5001, 9001),  # A sole fresh search result validates an abbreviation.
    ("origin", "Ringwood", 5001, 9001),
    ("destination", "Actually, I'm leaving from Flinders Street", 9001, 9002),
    ("origin", "Actually, I'm going to Blackburn", 5001, 9002),
])
def test_short_role_replies_and_explicit_corrections(role, reply_text, origin, destination):
    context = pending(role, origin="Ringwood" if role == "destination" or destination == 9002 else None,
                      destination="Blackburn" if origin == 9001 else "Flinders Street" if role == "origin" else None)
    if reply_text.startswith("Actually") and role == "origin":
        context = pending(role, origin="Ringwood", destination="Flinders Street")
    state = ConversationState(context.origin_name, 5, context.destination_name, pending_clarification=context)
    script = journey(origin, destination)
    if reply_text == "Flinders":
        script[1] = call("search_stations", query="Flinders")
    _, client, _, _ = run(state, reply_text, script)
    assert (state.station_name, state.destination_name) == (NAMES[origin], NAMES[destination])
    assert state.pending_clarification is None
    assert clarification_payload(client)["reply_role"] == ("origin" if "leaving" in reply_text else
                                                          "destination" if "going" in reply_text else role)


@pytest.mark.parametrize("wrong_call", [
    call("get_departures_with_disruptions", stop_id=9001, limit=5),
    call("get_departures_to_destination", origin_stop_id=9001, destination_stop_id=5001, limit=5),
    call("get_line_disruptions", line_name="Belgrave"),
])
def test_role_confused_tools_are_rejected_before_backend_retrieval_and_can_recover(wrong_call):
    state = ConversationState("Ringwood", 5, pending_clarification=pending())
    script = journey()
    script.insert(2, wrong_call)
    _, _, trace, transport = run(state, "Flinders Street", script)
    assert trace.tool_calls[2]["result"]["error"]["code"] == "clarification_role_mismatch"
    assert sum(transport.match_counts) == 4
    assert (state.station_name, state.destination_name) == ("Ringwood", "Flinders Street")


@pytest.mark.parametrize("question", ["Next trains from Richmond?", "Show me the next trains from Richmond"])
def test_new_general_request_clears_pending_question_without_applying_old_destination(question):
    state = ConversationState("Ringwood", 5, pending_clarification=pending())
    _, client, _, _ = run(state, question, general(1162))
    assert state.station_name == "Richmond" and state.destination_name is None
    assert state.pending_clarification is None
    assert not any("Pending station clarification" in item.get("content", "") for item in client.requests[0]["input"])


@pytest.mark.parametrize("role, question, clarification", [
    ("origin", "Next trains?", ORIGIN_CLARIFICATION),
    ("destination", "Are there disruptions affecting my journey to the city?", DESTINATION_CLARIFICATION),
])
def test_missing_station_role_is_recorded_without_transport_facts(role, question, clarification):
    state = ConversationState("Ringwood" if role == "destination" else None)
    answer, _, _, transport = run(state, question, [clarification])
    assert answer == clarification and state.pending_clarification.role == role
    assert not any(transport.match_counts)
    assert not hasattr(state.pending_clarification, "stop_id")
    assert not hasattr(state.pending_clarification, "question")


@pytest.mark.parametrize("failure", ["ambiguous", "empty", "api_error", "invalid_arguments"])
def test_unresolved_destination_keeps_validated_origin_and_pending_intent(failure):
    state = ConversationState("Ringwood", 5, pending_clarification=pending())
    fixture = data()
    query = "Rich" if failure == "ambiguous" else "XYZABC" if failure == "empty" else "Flinders Street"
    if failure == "api_error":
        next(item for item in fixture["responses"] if item["request"]["path"] == "/v3/search/Flinders Street")["response"]["status_code"] = 503
    arguments = {"query": query} if failure != "invalid_arguments" else {"query": 12}
    answer, _, trace, transport = run(state, query, [("search_stations", arguments)], fixture)
    assert state.station_name == "Ringwood" and state.destination_name is None
    assert state.pending_clarification == pending()
    assert len(trace.tool_calls) == 1 and sum(transport.match_counts) <= 1
    assert "Which station" in answer or "No matching" in answer or "could not be retrieved" in answer


def test_new_ambiguous_destination_retains_freshly_validated_origin_without_guessing():
    state = ConversationState()
    _, _, _, _ = run(state, "Next trains from Ringwood to Rich?", [
        call("search_stations", query="Ringwood"), call("search_stations", query="Rich")])
    assert state.station_name is None and state.destination_name is None
    assert state.pending_clarification == pending(intent="departures")


def test_failed_departure_lookup_keeps_clarification_for_retry_and_does_not_reuse_old_facts():
    state = ConversationState("Ringwood", 5, pending_clarification=pending())
    fixture = data()
    next(item for item in fixture["responses"] if item["request"]["path"].endswith("/stop/5001")
         and item["request"]["query"]["max_results"] == "20")["response"]["status_code"] = 503
    script = journey()
    script[-1] = "Journey information is unavailable; I cannot establish disruption impact."
    _, _, trace, _ = run(state, "Flinders Street", script, fixture)
    assert state.pending_clarification == pending()
    assert trace.tool_calls[-1]["result"]["ok"] is False
    assert "board" not in trace.tool_calls[-1]["result"]


def test_destination_reply_with_missing_origin_asks_for_origin_and_keeps_validated_destination():
    state = ConversationState(pending_clarification=pending(origin=None))
    answer, _, _, transport = run(state, "Flinders Street", [
        call("search_stations", query="Flinders Street"), ORIGIN_CLARIFICATION])
    assert answer == ORIGIN_CLARIFICATION and sum(transport.match_counts) == 1
    assert state.pending_clarification == pending("origin", origin=None, destination="Flinders Street")
    _, _, _, _ = run(state, "Ringwood", journey())
    assert state.station_name == "Ringwood" and state.destination_name == "Flinders Street"
    assert state.pending_clarification is None


def test_origin_only_reply_resumes_general_departures_without_inventing_a_destination():
    state = ConversationState(pending_clarification=pending("origin", "departures", origin=None))
    _, client, trace, _ = run(state, "Ringwood", general())
    assert state.station_name == "Ringwood" and state.destination_name is None
    assert state.pending_clarification is None
    assert clarification_payload(client)["destination_required"] is False
    assert trace.tool_calls[-1]["tool_name"] == "get_departures_with_disruptions"


def test_origin_clarification_for_station_disruptions_does_not_require_an_unrequested_destination():
    state = ConversationState()
    run(state, "Are there any disruptions affecting departures at my station?", [ORIGIN_CLARIFICATION])
    assert state.pending_clarification.intent == "journey_disruptions"
    _, client, trace, _ = run(state, "Ringwood", general())
    assert clarification_payload(client)["destination_required"] is False
    assert state.station_name == "Ringwood" and state.pending_clarification is None
    assert trace.tool_calls[-1]["result"]["board"]["departures"][0]["associated_disruptions"]


def test_standalone_line_request_replaces_pending_question_without_changing_journey_preferences():
    state = ConversationState("Ringwood", 5, "Blackburn", pending_clarification=pending())
    before = state.preferences()
    fixture = json.loads(FIXTURE.with_name("line_disruptions.json").read_text(encoding="utf-8"))
    _, client, trace, transport = run(state, "Any disruptions on the Belgrave line?", [
        call("get_line_disruptions", line_name="Belgrave"), "Fresh route notices, not proof about every train."], fixture)
    assert state.preferences() == before and state.pending_clarification is None
    assert len(trace.tool_calls) == 1 and sum(transport.match_counts) == 2
    assert not any("Pending station clarification" in item.get("content", "") for item in client.requests[0]["input"])


def test_unknown_stopping_pattern_cannot_be_promoted_to_confirmed_journey_service():
    state = ConversationState("Ringwood", 5, pending_clarification=pending())
    fixture = data()
    next(item for item in fixture["responses"] if "/pattern/run/clarification-5001-1/" in item["request"]["path"])["response"]["body"]["departures"] = []
    script = journey()
    script[-1] = "No service could be confirmed for this journey; stopping information and specific disruption impact are unknown."
    answer, _, trace, _ = run(state, "Flinders Street", script, fixture)
    result = trace.tool_calls[-1]["result"]
    assert result["board"]["departures"] == []
    assert result["search_metadata"]["unknown_verifications"] == 1
    assert "unknown" in answer


def test_explicit_origin_correction_preserves_missing_destination_question_until_resolved():
    state = ConversationState("Ringwood", 5, pending_clarification=pending())
    answer, _, _, _ = run(state, "Actually, I'm leaving from Flinders Street", [
        call("search_stations", query="Flinders Street"), DESTINATION_CLARIFICATION])
    assert answer == DESTINATION_CLARIFICATION
    assert state.pending_clarification == pending(origin="Flinders Street")
    _, _, trace, _ = run(state, "Blackburn", journey(9001, 9002))
    assert trace.tool_calls[-1]["arguments"]["origin_stop_id"] == 9001
    assert (state.station_name, state.destination_name) == ("Flinders Street", "Blackburn")


@pytest.mark.parametrize("error", [RuntimeError("synthetic failure"), KeyboardInterrupt()])
def test_failed_or_cancelled_model_turn_restores_original_pending_state(error):
    original = pending()
    state = ConversationState("Ringwood", 5, pending_clarification=original)
    with pytest.raises(type(error)):
        run(state, "Next trains from Richmond?", [error])
    assert state.pending_clarification is original


def test_reset_and_independent_sessions_do_not_share_pending_clarification():
    first = ConversationState("Ringwood", 5, pending_clarification=pending())
    second = ConversationState()
    run(second, "Next trains from Richmond?", general(1162))
    assert first.pending_clarification == pending() and second.pending_clarification is None
    with pytest.raises(FrozenInstanceError):
        first.pending_clarification.role = "origin"
    first.reset()
    assert first.pending_clarification is None and first.station_name is None
    assert second.station_name == "Richmond"


def test_pending_clarification_preserves_existing_time_window_and_still_fetches_fresh_data():
    start = datetime(2026, 11, 30, 0, 1, tzinfo=timezone.utc)
    window = DepartureWindow(start_utc=start, end_utc=start + timedelta(hours=8), strictly_after=True)
    state = ConversationState("Ringwood", 5, departure_window=window, pending_clarification=pending())
    fixture = data()
    for item in fixture["responses"]:
        if "/departures/" in item["request"]["path"]:
            item["request"]["query"]["date_utc"] = start.isoformat()
    _, _, trace, _ = run(state, "Flinders Street", journey(), fixture)
    assert state.departure_window is window
    assert trace.tool_calls[-1]["result"]["board"]["departures"]


@pytest.mark.parametrize("question", ["What about the next two?", "Any disruptions on the Belgrave line?",
    "Actually, show trains from Richmond to Blackburn", "Try again", "Cancel that", "12345"])
def test_full_requests_and_identifiers_are_not_treated_as_station_only_replies(question):
    assert clarification_reply(question, pending()) is None


@pytest.mark.parametrize("question", ["Try again", "12345", "the second one", "What about the next two?"])
def test_non_station_reply_reasks_pending_role_without_losing_intent_or_making_api_calls(question):
    state = ConversationState("Ringwood", 5, pending_clarification=pending())
    answer, client, _, transport = run(state, question, [])
    expected = PendingClarification("destination", "journey_disruptions", "Ringwood", requested_count=2) if "next two" in question else pending()
    assert answer == DESTINATION_CLARIFICATION and state.pending_clarification == expected
    assert not client.requests and not any(transport.match_counts)


def test_disruption_resumption_policy_preserves_grounding_and_requires_current_evidence():
    assert "journey disruption questions" in agent.CONVERSATION_INSTRUCTIONS
    assert "unknown journey impact" in agent.CONVERSATION_INSTRUCTIONS
    assert "association is not proof" in agent.CONVERSATION_INSTRUCTIONS
    assert "fresh destination results" in agent.CONVERSATION_INSTRUCTIONS

