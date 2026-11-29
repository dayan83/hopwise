"""Passenger rendering and collector integration, using only fixed PTV fixtures."""

from copy import deepcopy
import json
from pathlib import Path
import socket
from unittest.mock import Mock

import httpx
import httpx2
from openai import APIError
import pytest
from streamlit.testing.v1 import AppTest

import agent
from agent_presentation import DepartureSnapshot, PresentationCollector
from evals import answer_quality
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
from streamlit_diagnostics import CAPTURES_KEY


ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads(answer_quality.DATASET.read_text(encoding="utf-8"))
SCRIPTS = json.loads(answer_quality.SCRIPTS.read_text(encoding="utf-8"))
CASES = {case["case_id"]: case for case in DATA["cases"]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Departure cards must not load credentials or use live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(agent.PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.delenv("HOPWISE_DESTINATION_PATTERN_POLICY", raising=False)
    monkeypatch.delenv("HOPWISE_DESTINATION_EXTENSION_SECONDS", raising=False)


def plan(case_id="one_confirmed"):
    case = CASES[case_id]
    return {"question": case["question"], "fixture": answer_quality.build_fixture(case, DATA),
            "steps": [*deepcopy(SCRIPTS["calls"][case_id]), {"answer": SCRIPTS["answers"][case_id]}]}


class Client(ScriptedClient):
    def __init__(self, steps, *, fail_final=False):
        super().__init__(steps)
        self.fail_final = fail_final
        self.requests = []
        self.final_request = len(steps)

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        if self.fail_final and len(self.requests) == self.final_request:
            raise APIError("private-sdk-error", request=httpx.Request("POST", "https://example.invalid"), body=None)
        return super().create(**kwargs)


def execute(item, *, presentation, conversation=None, trace=None):
    transport = FixtureTransport(item["fixture"])
    client = Client(item["steps"], fail_final=item.get("fail_final", False))
    with transport.reference_time():
        answer = agent.answer_question(item["question"], client=client, model="scripted-offline",
            ptv_config=transport.config, ptv_transport=transport, presentation=presentation,
            conversation=conversation, trace=trace)
    return answer, client, transport


def install(monkeypatch, items):
    executions = []

    def answer(question, *, conversation, presentation, trace=None):
        item = items[len(executions)]
        assert question == item["question"]
        assert isinstance(presentation, PresentationCollector) and presentation.snapshot is None
        record = {"collector": presentation, "conversation": conversation}
        executions.append(record)
        result, client, transport = execute(item, presentation=presentation, conversation=conversation, trace=trace)
        record.update(answer=result, client=client, transport=transport)
        return result

    fake = Mock(side_effect=answer)
    monkeypatch.setattr(agent, "answer_question_from_env", fake)
    return fake, executions


def app():
    application = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=10).run()
    assert not application.exception
    return application


def ask(application, question):
    application.chat_input[0].set_value(question).run()
    assert not application.exception
    return application


def details(application, index=1):
    tabs = application.chat_message[index].tabs
    assert [tab.label for tab in tabs] == ["Answer", "Train details"]
    return tabs[1]


def text(block):
    return "\n".join(item.value for kind in ("markdown", "caption", "subheader", "info", "warning")
                     for item in block.get(kind))


def cards(board):
    return [block for block in board.container if block.proto.flex_container.border]


def history(monkeypatch, view):
    fake = Mock(side_effect=AssertionError("Rendering saved cards must not execute the agent"))
    monkeypatch.setattr(agent, "answer_question_from_env", fake)
    application = app()
    application.session_state["chat_messages"] = [{"role": "assistant", "content": "Original **answer**.", "departure_view": view}]
    application.run()
    assert not application.exception
    fake.assert_not_called()
    return application


def saved(case_id="one_confirmed"):
    collector = PresentationCollector()
    execute(plan(case_id), presentation=collector)
    return collector.snapshot.model_dump(mode="json")


@pytest.mark.parametrize("case_id", CASES)
def test_submission_saves_finalized_json_and_preserves_answer_without_extra_calls(monkeypatch, case_id):
    item = plan(case_id)
    fake, executions = install(monkeypatch, [item])
    application = ask(app(), item["question"])
    execution = executions[0]
    snapshot = execution["collector"].snapshot
    message = application.session_state["chat_messages"][-1]
    assert message == {"role": "assistant", "content": execution["answer"], "departure_view": snapshot.model_dump(mode="json")}
    assert json.loads(json.dumps(message)) == message
    assert DepartureSnapshot.model_validate_json(json.dumps(message["departure_view"])) == snapshot
    assert application.chat_message[1].tabs[0].markdown[0].value == SCRIPTS["answers"][case_id]
    board = details(application)
    assert len(board.subheader) == 1 + len(snapshot.services)
    assert snapshot.services[0].passenger_delay_description in text(board)
    counts = execution["transport"].match_counts
    assert counts == (1,) * len(item["fixture"]["responses"])
    calls = len(execution["client"].requests)
    execution["transport"].assert_all_used()
    for _ in range(2):
        application.run()
        assert not application.exception
        assert application.session_state["chat_messages"][-1] == message
    fake.assert_called_once()
    assert execution["transport"].miss_count == 0 and execution["transport"].match_counts == counts
    assert len(execution["client"].requests) == calls == len(item["steps"])
    assert application.session_state[CAPTURES_KEY] == []  # Cards are independent of debug capture.


def test_estimate_is_prominent_with_schedule_platform_label_and_confirmed_requested_stop(monkeypatch):
    application = history(monkeypatch, saved())
    board = details(application, 0)
    assert [item.value for item in board.subheader] == ["Richmond → Blackburn", "11:02 am (estimated)"]
    assert "Belgrave service" in text(board) and "Platform 9" in text(board)
    assert "Scheduled 11:01 am" in text(board) and "Confirmed to stop at Blackburn." in text(board)
    assert "Confirmed to stop at Belgrave" not in text(board)
    assert "About 1 minute late (estimated)." in text(board)
    assert "Snapshot checked Sat 28 Nov 2026, 11:00 am (Australia/Melbourne, AEDT). Not automatically refreshed." in text(board)


def test_ordinary_board_preserves_source_order_and_makes_no_destination_claims(monkeypatch):
    view = saved("ordinary_departure_board")
    view["services"].reverse()  # Rendering must not sort or reinterpret the saved board.
    board = details(history(monkeypatch, view), 0)
    assert [item.value for item in board.subheader] == ["Departures from Richmond", "11:04 am (estimated)", "11:02 am (estimated)"]
    first, second = cards(board)
    assert "Lilydale service" in text(first) and "Platform 10" in text(first) and "Scheduled 11:03 am" in text(first)
    assert "Belgrave service" in text(second) and "Platform 9" in text(second) and "Scheduled 11:01 am" in text(second)
    assert "Confirmed to stop" not in text(board) and "No disruptions" not in text(board)


def test_services_sharing_a_label_keep_their_own_times_and_platforms(monkeypatch):
    view = saved("multiple_confirmed")
    for row in view["services"]:
        row.update(service_label="Belgrave service", destination_name="Belgrave")
    board = details(history(monkeypatch, view), 0)
    assert [item.value for item in board.subheader] == ["Richmond → Blackburn", "11:02 am (estimated)", "11:04 am (estimated)"]
    first, second = cards(board)
    assert "Belgrave service" in text(first) and "Platform 9" in text(first) and "Scheduled 11:01 am" in text(first)
    assert "Belgrave service" in text(second) and "Platform 10" in text(second) and "Scheduled 11:03 am" in text(second)


def test_compact_cards_use_wrapping_columns_and_readable_secondary_text(monkeypatch):
    view = saved("multiple_confirmed")
    board = details(history(monkeypatch, view), 0)
    assert not board.caption  # Timing, verification and metadata use normal-size text.
    assert len(cards(board)) == 2
    for card, service, time, platform in zip(cards(board), view["services"],
            ("11:02 am (estimated)", "11:04 am (estimated)"), ("Platform 9", "Platform 10"), strict=True):
        assert len(card.columns) == 2
        time_column, platform_column = card.columns
        assert time_column.subheader[0].value == time
        assert platform_column.markdown[0].value == platform
        assert time_column.weight > platform_column.weight
        rows = [block for block in card.get("flex_container")
                if any(child.type == "column" for child in block.children.values())]
        assert len(rows) == 1 and rows[0].proto.flex_container.wrap
        supporting = [item.value for item in card.markdown if service["passenger_delay_description"] in item.value]
        assert len(supporting) == 1 and "Scheduled " in supporting[0] and "Confirmed to stop at Blackburn." in supporting[0]
        assert service["service_label"] in text(card) and not card.caption


@pytest.mark.parametrize("case_id,one_row,summary", [
    ("one_confirmed", False, "1 confirmed service shown"),
    ("multiple_confirmed", False, "2 confirmed services shown"),
    ("ordinary_departure_board", False, "2 departures shown"),
    ("ordinary_departure_board", True, "1 departure shown"),
])
def test_board_summary_counts_only_displayed_services_without_completeness_claims(monkeypatch, case_id, one_row, summary):
    view = saved(case_id)
    if one_row:
        view["services"] = view["services"][:1]
    board = details(history(monkeypatch, view), 0)
    assert board.markdown[0].value.startswith(f"**{summary}**")
    assert "Snapshot checked" in board.markdown[0].value and "Not automatically refreshed." in board.markdown[0].value
    if view["board_type"] == "ordinary_departures":
        assert "confirmed" not in board.markdown[0].value and "Confirmed to stop" not in text(board)
    assert "globally" not in text(board) and "all trains" not in text(board)


def test_missing_estimate_and_platform_are_explicit_without_invented_values(monkeypatch):
    board = details(history(monkeypatch, saved("missing_platform_and_estimate")), 0)
    assert board.subheader[1].value == "Scheduled 11:01 am"
    assert "Real-time estimate unavailable." in text(board) and "Platform unavailable." in text(board)
    assert "11:01 am (estimated)" not in text(board) and "on time" not in text(board).lower()


def test_missing_service_label_and_all_times_have_neutral_fallbacks(monkeypatch):
    view = saved("missing_platform_and_estimate")
    row = view["services"][0]
    row.update(service_label=None, destination_name=None, scheduled_departure_utc=None)
    board = details(history(monkeypatch, view), 0)
    assert "Service label unavailable." in text(board) and "Departure time unavailable" in text(board)
    assert "Real-time estimate unavailable." in text(board)
    assert "Belgrave service" not in text(board) and "None" not in text(board)


def test_zero_delay_displays_supplied_qualification_without_guaranteeing_on_time(monkeypatch):
    item = plan("ordinary_departure_board")
    for response in item["fixture"]["responses"]:
        for row in response["response"]["body"].get("departures", []):
            row["estimated_departure_utc"] = row["scheduled_departure_utc"]
    install(monkeypatch, [item])
    application = ask(app(), item["question"])
    board = details(application)
    assert "The estimate matches the schedule; this is not a guarantee of on-time operation." in text(board)
    assert "11:01 am (estimated)" in text(board)


@pytest.mark.parametrize("reference,scheduled,estimated,expected", [
    ("2026-11-28T12:55:00Z", "2026-11-28T13:01:00Z", "2026-11-28T13:02:00Z", "Sun 29 Nov, 12:02 am (estimated)"),
    ("2026-04-04T14:00:00Z", "2026-04-04T15:30:00Z", "2026-04-04T16:30:00Z", "2:30 am AEST (estimated)"),
])
def test_saved_times_use_melbourne_helper_and_original_reference_date(monkeypatch, reference, scheduled, estimated, expected):
    view = saved()
    view["retrieved_at_utc"] = reference
    view["services"][0].update(scheduled_departure_utc=scheduled, estimated_departure_utc=estimated)
    board = details(history(monkeypatch, view), 0)
    assert board.subheader[1].value == expected
    assert "Scheduled " in text(board)
    if "AEST" in expected:
        assert "Scheduled 2:30 am AEDT" in text(board)


def test_partial_search_qualification_is_shown_once_and_only_confirmed_services_get_cards(monkeypatch):
    view = saved("shortfall_earlier_unknown")
    board = details(history(monkeypatch, view), 0)
    assert [item.value for item in board.info] == [view["passenger_search_description"]]
    assert "earlier" in board.info[0].value
    assert len(board.subheader) == 2 and "Lilydale service" in text(board)
    assert "Belgrave service" not in text(board)


@pytest.mark.parametrize("scenario,expected", [
    ("earlier", "An earlier train could not be verified."),
    ("same_time", "Some services at the same departure time could not be verified."),
    ("later", "Some later services could not be verified."),
    ("limited_source", "The search covered a limited set of services."),
])
def test_search_uncertainty_is_preserved_verbatim_from_the_published_snapshot(monkeypatch, scenario, expected):
    case = deepcopy(CASES["shortfall_earlier_unknown"])
    if scenario in ("same_time", "later"):
        offset = 180 if scenario == "same_time" else 300
        case["fixture_input"]["time_overrides"]["0"] = {"scheduled": offset, "estimated": offset + 60}
    if scenario == "limited_source":
        case["fixture_input"]["source_count"] = 21
    item = plan("shortfall_earlier_unknown")
    item["fixture"] = answer_quality.build_fixture(case, DATA)
    _, executions = install(monkeypatch, [item])
    application = ask(app(), item["question"])
    snapshot = executions[0]["collector"].snapshot
    assert expected in snapshot.passenger_search_description
    board = details(application)
    assert [item.value for item in board.info] == [snapshot.passenger_search_description]
    assert text(board).count(snapshot.passenger_search_description) == 1
    assert executions[0]["transport"].miss_count == 0
    assert "globally earliest" not in text(board)


@pytest.mark.parametrize("case_id", ["ordinary_departure_board", "one_confirmed"])
def test_successful_empty_boards_have_meaningful_details_without_all_clear(monkeypatch, case_id):
    item = plan(case_id)
    for response in item["fixture"]["responses"]:
        if "/departures/" in response["request"]["path"]:
            response["response"]["body"]["departures"] = []
    install(monkeypatch, [item])
    board = details(ask(app(), item["question"]))
    assert len(board.subheader) == 1 and board.info
    assert ("0 departures shown" if case_id == "ordinary_departure_board" else "0 confirmed services shown") in board.markdown[0].value
    assert "No departures were returned" in text(board) or "No confirmed matching services" in text(board)
    assert "no disruptions" not in text(board).lower()


@pytest.mark.parametrize("case_id,qualification", [
    ("relevant_access_warning", "Journey-relevant notice"),
    ("serious_alert_uncertain", "Potentially serious notice"),
])
def test_selected_warning_is_visible_with_category_and_original_uncertainty(monkeypatch, case_id, qualification):
    view = saved(case_id)
    board = details(history(monkeypatch, view), 0)
    assert len(board.warning) == 1 and not board.expander
    warning = board.warning[0].value
    assert qualification in warning and view["notices"][0]["description"] in warning
    assert view["notices"][0]["title"] in warning
    assert "Reported notice status: " + view["notices"][0]["disruption_status"] in text(board)
    assert "not confirmed" in warning or "uncertain" in warning
    assert "Reported notice status: " + view["notices"][0]["disruption_status"] in warning
    assert not board.caption


def test_shared_notice_is_not_repeated_for_each_service(monkeypatch):
    item = plan("multiple_confirmed")
    for response in item["fixture"]["responses"]:
        if "/departures/" in response["request"]["path"]:
            body = response["response"]["body"]
            body["disruptions"] = {"8101": DATA["notices"]["8101"]}
            for row in body["departures"]:
                row["disruption_ids"] = [8101]
    install(monkeypatch, [item])
    board = details(ask(app(), item["question"]))
    assert len(board.subheader) == 3 and len(board.warning) == 1


@pytest.mark.parametrize("case_id", ["southern_cross_additional", "explicit_notice_details", "journey_disruption_question"])
def test_broad_notices_are_not_restored_in_cards_from_ids_or_answer_text(monkeypatch, case_id):
    view = saved(case_id)
    assert view["notices"] == [] and 8103 in view["services"][0]["disruption_ids"]
    board = details(history(monkeypatch, view), 0)
    assert not board.warning and "Southern Cross" not in text(board)
    assert "no disruptions" not in text(board).lower() and "details are unavailable" not in text(board)


def test_unresolved_notice_ids_preserve_uncertainty_without_invented_details(monkeypatch):
    data = json.loads((ROOT / "evals/dataset.json").read_text(encoding="utf-8"))
    case = next(row for row in data["cases"] if row["case_id"] == "unresolved_disruption_id")
    item = {"question": case["question"],
            "fixture": json.loads((ROOT / "evals" / case["fixture"]).read_text(encoding="utf-8")),
            "steps": [*({"tool": call["name"], "arguments": call["arguments"]} for call in case["expected_calls"]),
                      {"answer": "Notice details are unavailable."}]}
    install(monkeypatch, [item])
    application = ask(app(), item["question"])
    assert application.session_state["chat_messages"][-1]["departure_view"]["services"][0]["unresolved_disruption_ids"]
    board = details(application)
    assert "Some associated disruption notice details are unavailable" in text(board)
    assert not board.warning


@pytest.mark.parametrize("view", [None, {}, {"retrieved_at_utc": "private-invalid-value"}, "invalid"])
def test_legacy_and_invalid_views_render_only_the_original_answer(monkeypatch, view):
    application = history(monkeypatch, view)
    assert not application.tabs and application.chat_message[0].markdown[0].value == "Original **answer**."
    assert not application.error


def test_zero_confirmed_services_with_unknown_pattern_is_not_an_error_or_all_clear(monkeypatch):
    item = plan()
    item["fixture"]["responses"][3]["response"]["body"]["departures"][0].pop("departure_sequence")
    install(monkeypatch, [item])
    application = ask(app(), item["question"])
    view = application.session_state["chat_messages"][-1]["departure_view"]
    board = details(application)
    assert view["status"] == "partial" and not view["services"]
    assert len(board.subheader) == 1 and len(board.info) == 1
    assert "could not be verified" in board.info[0].value
    assert not board.error and "no disruptions" not in text(board).lower()


@pytest.mark.parametrize("kind", ["clarification", "non_departure", "tool_failure", "model_failure", "competing_boards"])
def test_no_view_is_saved_for_clarification_errors_or_competing_boards(monkeypatch, kind):
    item = plan()
    if kind == "clarification":
        item.update(question="What about the next two?", steps=[{"answer": "Which station?"}])
    elif kind == "non_departure":
        item.update(question="Hello", steps=[{"answer": "How can I help with your train journey?"}])
    elif kind == "tool_failure":
        item["fixture"]["responses"][2]["response"] = {"status_code": 503, "body": {"message": "Synthetic failure"}}
        item["steps"][-1] = {"answer": "Departure data is unavailable."}
    elif kind == "model_failure":
        item["fail_final"] = True
    else:
        item["steps"].insert(-1, deepcopy(item["steps"][-2]))
    fake, executions = install(monkeypatch, [item])
    application = ask(app(), item["question"])
    assert not application.tabs and "departure_view" not in application.session_state["chat_messages"][-1]
    assert executions[0]["collector"].snapshot is None
    if kind == "model_failure":
        assert "couldn't retrieve train information" in application.error[0].value
        assert "private-sdk-error" not in repr(application.session_state["chat_messages"])
    application.run()
    fake.assert_called_once()


def scenario_plans(dataset_name, scenario_id):
    data = json.loads((ROOT / "evals" / f"{dataset_name}_dataset.json").read_text(encoding="utf-8"))
    scripts = json.loads((ROOT / "evals" / f"{dataset_name}_scripts.json").read_text(encoding="utf-8"))
    scenario = next(row for row in data["scenarios"] if row["scenario_id"] == scenario_id)
    return [{"question": turn["question"],
             "fixture": json.loads((ROOT / "evals" / turn["fixture"]).read_text(encoding="utf-8")),
             "steps": scripts["scenarios"][scenario_id][turn["turn_id"]]} for turn in scenario["turns"]]


def test_ambiguous_station_response_has_no_cards_or_arbitrary_selection(monkeypatch):
    items = scenario_plans("multiturn", "ambiguous_station")
    _, executions = install(monkeypatch, items)
    application = ask(app(), items[0]["question"])
    assert not application.tabs and "departure_view" not in application.session_state["chat_messages"][-1]
    assert "Which station" in application.chat_message[1].markdown[0].value
    assert application.session_state["conversation_state"].station_name is None
    assert executions[0]["transport"].match_counts == (1,)


@pytest.mark.parametrize("dataset,scenario", [
    ("multiturn", "retain_station_context"),
    ("destination", "change_origin_retain_destination"),
    ("destination", "change_destination_retain_origin"),
    ("destination", "destination_count_followup"),
    ("destination", "return_to_general_departures"),
])
def test_followups_save_their_own_fresh_boards_without_mutating_history(monkeypatch, dataset, scenario):
    items = scenario_plans(dataset, scenario)
    fake, executions = install(monkeypatch, items)
    application = app()
    previous = []
    for index, item in enumerate(items):
        ask(application, item["question"])
        assert application.session_state["chat_messages"][:-2] == previous
        previous = deepcopy(application.session_state["chat_messages"])
        message = previous[-1]
        snapshot = executions[-1]["collector"].snapshot
        assert message["departure_view"] == snapshot.model_dump(mode="json")
        assert application.chat_message[index * 2 + 1].tabs[0].markdown[0].value == message["content"]
        assert len(application.tabs) == (index + 1) * 2
        assert executions[-1]["transport"].miss_count == 0
        assert sum(executions[-1]["transport"].match_counts) > 0
        assert "Not automatically refreshed" in text(details(application, index * 2 + 1))
        application.run()
        assert fake.call_count == index + 1
    assert len({id(row["collector"]) for row in executions}) == len(items)
    first, last = previous[1]["departure_view"], previous[-1]["departure_view"]
    if scenario == "retain_station_context":
        assert first["requested_count"] == 5 and last["requested_count"] == 2
        assert first["services"][0]["run_ref"] != last["services"][0]["run_ref"]
        assert first["retrieved_at_utc"] != last["retrieved_at_utc"]
    elif scenario == "change_origin_retain_destination":
        assert first["origin"]["stop_name"] == "Richmond" and last["origin"]["stop_name"] == "Flinders Street"
        assert first["destination"] == last["destination"]
    elif scenario == "change_destination_retain_origin":
        assert first["origin"] == last["origin"]
        assert first["destination"]["stop_name"] == "Blackburn" and last["destination"]["stop_name"] == "Glen Waverley"
    elif scenario == "destination_count_followup":
        assert first["requested_count"] == 1 and last["requested_count"] == 2 and len(last["services"]) == 2
    else:
        assert last["board_type"] == "ordinary_departures" and last["destination"] is None


def test_historical_board_keeps_its_original_visible_timestamp_after_followup_and_rerun(monkeypatch):
    items = scenario_plans("multiturn", "retain_station_context")
    fake, executions = install(monkeypatch, items)
    application = ask(app(), items[0]["question"])
    first_header = details(application).markdown[0].value
    first_message = deepcopy(application.session_state["chat_messages"][1])
    ask(application, items[1]["question"])
    assert details(application).markdown[0].value == first_header
    assert details(application, 3).markdown[0].value != first_header
    assert "3 departures shown" in first_header and "2 departures shown" in details(application, 3).markdown[0].value
    counts = [row["transport"].match_counts for row in executions]
    application.run()
    assert not application.exception and fake.call_count == 2
    assert application.session_state["chat_messages"][1] == first_message
    assert details(application).markdown[0].value == first_header
    assert [row["transport"].match_counts for row in executions] == counts


def test_no_previous_board_is_attached_to_a_later_plain_answer_or_error(monkeypatch):
    initial = plan()
    failed = plan()
    failed.update(question="Try again", fail_final=True)
    plain = plan()
    plain.update(question="Hello", steps=[{"answer": "Hello passenger."}])
    install(monkeypatch, [initial, failed, plain])
    application = ask(app(), initial["question"])
    original = deepcopy(application.session_state["chat_messages"][1])
    ask(application, failed["question"])
    ask(application, plain["question"])
    messages = application.session_state["chat_messages"]
    assert messages[1] == original and "departure_view" not in messages[3] and "departure_view" not in messages[5]
    assert len(application.tabs) == 2 and not application.chat_message[3].tabs and not application.chat_message[5].tabs


def test_followup_missing_estimate_never_reuses_the_previous_estimate(monkeypatch):
    first, followup = plan(), plan("missing_platform_and_estimate")
    followup["question"] = "Just the next one, please."
    fake, executions = install(monkeypatch, [first, followup])
    application = ask(app(), first["question"])
    old = deepcopy(application.session_state["chat_messages"][1])
    ask(application, followup["question"])
    assert application.session_state["chat_messages"][1] == old
    assert details(application).subheader[1].value == "11:02 am (estimated)"
    assert details(application, 3).subheader[1].value == "Scheduled 11:01 am"
    assert "Real-time estimate unavailable." in text(details(application, 3))
    assert application.session_state["chat_messages"][-1]["departure_view"]["services"][0]["estimated_departure_utc"] is None
    assert len(executions) == 2 and executions[0]["collector"] is not executions[1]["collector"]
    assert all(row["transport"].match_counts == (1,) * len(item["fixture"]["responses"])
               for row, item in zip(executions, (first, followup), strict=True))
    application.run()
    assert fake.call_count == 2


def test_reset_clears_messages_views_and_preferences_but_preserves_unrelated_state(monkeypatch):
    item = plan()
    fake, _ = install(monkeypatch, [item])
    application = ask(app(), item["question"])
    application.session_state["unrelated"] = {"preserve": True}
    assert len(application.tabs) == 2
    application.button(key="new_conversation").click().run()
    assert not application.exception and not application.tabs
    assert application.session_state["chat_messages"] == []
    context = application.session_state["conversation_state"]
    assert context.station_name is context.destination_name is context.departure_limit is None
    assert application.session_state["unrelated"] == {"preserve": True}
    application.run()
    fake.assert_called_once()


def test_cards_and_context_remain_isolated_between_browser_sessions(monkeypatch):
    first, second = plan(), plan("ordinary_departure_board")
    install(monkeypatch, [first, second])
    one = ask(app(), first["question"])
    old = deepcopy(one.session_state["chat_messages"])
    two = app()
    assert two.session_state["chat_messages"] == [] and not two.tabs
    ask(two, second["question"])
    assert one.session_state["chat_messages"] == old
    assert details(one).subheader[0].value == "Richmond → Blackburn"
    assert details(two).subheader[0].value == "Departures from Richmond"
    two.button(key="new_conversation").click().run()
    assert one.session_state["chat_messages"] == old and not two.tabs


def test_diagnostic_toggle_keeps_saved_cards_and_does_not_refetch(monkeypatch):
    item = plan()
    fake, executions = install(monkeypatch, [item])
    application = app()
    application.checkbox(key="capture_agent_diagnostics").check().run()
    ask(application, item["question"])
    original = deepcopy(application.session_state["chat_messages"])
    assert len(application.session_state[CAPTURES_KEY]) == 1
    assert application.get("download_button") and details(application)
    counts = executions[0]["transport"].match_counts
    application.checkbox(key="capture_agent_diagnostics").uncheck().run()
    assert application.session_state[CAPTURES_KEY] == []
    assert application.session_state["chat_messages"] == original and details(application)
    fake.assert_called_once()
    assert executions[0]["transport"].match_counts == counts
