from copy import deepcopy
from datetime import datetime
import socket

import httpx
import httpx2
import pytest

import agent
import agent_tools
from departure_notices import select_departure_notices
from models import Departure, DepartureBoard, DepartureWithDisruptions, Disruption
from ptv import PTVConfig


REFERENCE = datetime.fromisoformat("2026-11-28T00:00:00Z")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Notice presentation tests must not load credentials or call live APIs")
    monkeypatch.setattr(agent, "OpenAI", forbidden)
    monkeypatch.setattr(agent, "load_dotenv", forbidden)
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def notice(**changes):
    return Disruption.model_validate({"disruption_id": 8101, "title": "Replacement buses",
        "disruption_type": "Replacement buses", "description": "Replacement buses are reported; impact on this train is unconfirmed.",
        "disruption_status": "Current", "from_date": "2026-11-27T00:00:00Z", "to_date": "2026-11-29T00:00:00Z",
        "stops": [{"stop_id": 1162}], "routes": [{"route_id": 2101, "route_type": 0}], **changes})


def board(notices=(), *, contextual=(), route=(), count=1):
    return DepartureBoard(stop_id=1162, departures=[DepartureWithDisruptions(
        departure=Departure(stop_id=1162, route_id=2101, run_ref=f"run-{i}", destination_name="Belgrave",
                            scheduled_departure_utc=f"2026-11-28T00:0{i+1}:00Z", platform_number="9",
                            disruption_ids=[item.disruption_id for item in notices if item.disruption_id is not None]),
        associated_disruptions=list(notices)) for i in range(count)], contextual_notices=list(contextual),
        route_notices={2101: list(route)} if route else {})


@pytest.mark.parametrize("stop", [1162, 9002])
@pytest.mark.parametrize("topic", ["Replacement buses", "Cancellations", "Major delays", "Service alteration"])
def test_endpoint_and_date_evidence_prioritises_service_notice_without_proving_impact(stop, topic):
    source = notice(stops=[{"stop_id": stop}], disruption_type=topic)
    result = select_departure_notices(board([source]), destination_stop_id=9002)
    assert len(result["main"]) == 1 and not result["on_request"]
    item = result["main"][0]
    assert item["category"] == "journey_relevant" and item["reason"] == "endpoint_and_date_evidence"
    assert item["impact_confirmed"] is False and item["associated_run_refs"] == ["run-0"]
    assert source.disruption_status == "Current" and not result["all_clear_supported"]


@pytest.mark.parametrize("changes", [{"stops": None}, {"from_date": None}, {"to_date": None},
    {"stops": [{"stop_id": 9999}]}, {"routes": [{"route_id": 2999}]}])
def test_associated_serious_notices_remain_cautious_with_missing_or_conflicting_scope(changes):
    result = select_departure_notices(board([notice(**changes)]), destination_stop_id=9002)
    assert result["main"][0]["category"] == "serious_uncertain"
    assert result["main"][0]["impact_confirmed"] is False
    assert result["main"][0]["sources"] == ["associated"]


@pytest.mark.parametrize("source", ["contextual", "route"])
def test_serious_route_notice_does_not_become_a_direct_departure_association(source):
    result = select_departure_notices(board(**{source: [notice(stops=None)]}), destination_stop_id=9002)
    item = result["main"][0]
    assert item["category"] == "serious_uncertain" and item["associated_run_refs"] == []
    assert item["sources"] == [source]


@pytest.mark.parametrize("associated", [False, True])
def test_southern_cross_access_notice_does_not_routinely_join_richmond_blackburn_summary(associated):
    source = notice(title="Southern Cross lift maintenance", disruption_type="Accessibility",
        description="No step-free access to Southern Cross platform 1 during these works.", stops=[{"stop_id": 1221}],
        routes=[{"route_id": 2101}, {"route_id": 2102}, {"route_id": 2103}])
    data = board([source]) if associated else board(contextual=[source])
    before = data.model_dump(mode="json")
    result = select_departure_notices(data, destination_stop_id=9002)
    assert result["main"] == [] and result["on_request"][0]["category"] == "general_notice"
    assert data.model_dump(mode="json") == before
    assert result["on_request"][0]["associated_run_refs"] == (["run-0"] if associated else [])
    assert result["all_clear_supported"] is False


@pytest.mark.parametrize("stops,category", [([{"stop_id": 1162}], "journey_relevant"),
    ([{"stop_id": 9002}], "journey_relevant"), (None, "serious_uncertain"),
    ([{"stop_id": 1221}], "general_notice")])
def test_material_accessibility_restrictions_use_endpoint_evidence(stops, category):
    source = notice(title="Lift unavailable", description="Lift out of service; step-free access is unavailable.",
                    disruption_type="Accessibility", stops=stops)
    result = select_departure_notices(board([source]), destination_stop_id=9002)
    items = result["main"] + result["on_request"]
    assert items[0]["category"] == category


@pytest.mark.parametrize("stops", [None, [{"stop_id": 1162}], [{"stop_id": 9002}]])
def test_generic_maintenance_without_a_material_restriction_is_additional_information(stops):
    source = notice(title="Station access improvements", description="Routine access improvements and maintenance.",
                    disruption_type="Station access", stops=stops)
    result = select_departure_notices(board([source]), destination_stop_id=9002)
    assert not result["main"] and result["on_request"][0]["category"] == "general_notice"


def test_title_alone_cannot_establish_journey_impact_against_other_route_and_stop_data():
    source = notice(title="Richmond trains cancelled", disruption_type="Cancellations",
                    stops=[{"stop_id": 9999}], routes=[{"route_id": 2999}])
    result = select_departure_notices(board(contextual=[source]), destination_stop_id=9002)
    assert not result["main"] and result["on_request"][0]["category"] == "contextual"


def test_mixed_access_title_cannot_hide_an_explicitly_typed_serious_service_alert():
    source = notice(title="Lift works and service information", disruption_type="Cancellations",
                    stops=[{"stop_id": 9999}])
    result = select_departure_notices(board([source]), destination_stop_id=9002)
    assert result["main"][0]["category"] == "serious_uncertain"
    assert result["main"][0]["assessments"][0]["impact_kind"] == "cancellation"


def test_direct_endpoint_warning_is_not_dropped_just_because_its_topic_is_unclassified():
    source = notice(title="Platform safety information", disruption_type="Service information",
                    description="Keep clear of the affected platform area and follow staff instructions.")
    result = select_departure_notices(board([source]), destination_stop_id=9002)
    assert result["main"][0]["category"] == "journey_relevant"
    assert result["main"][0]["assessments"][0]["impact_kind"] == "unspecified"
    assert result["main"][0]["impact_confirmed"] is False


@pytest.mark.parametrize("dates,temporal", [
    ({"from_date": "2026-11-29T00:00:00Z", "to_date": "2026-11-30T00:00:00Z"}, "before_window"),
    ({"from_date": "2026-11-26T00:00:00Z", "to_date": "2026-11-27T00:00:00Z"}, "after_window"),
])
def test_outside_date_windows_remain_available_without_clearing_the_association(dates, temporal):
    result = select_departure_notices(board([notice(**dates)]), destination_stop_id=9002)
    assert not result["main"]
    item = result["on_request"][0]
    assert item["associated_run_refs"] == ["run-0"] and item["assessments"][0]["temporal_status"] == temporal
    assert item["impact_confirmed"] is False


def test_free_text_overnight_hours_are_not_parsed_into_an_impact_window():
    source = notice(description="Buses replace trains from 10 pm to 4 am.", disruption_status="Planned")
    result = select_departure_notices(board([source]), destination_stop_id=9002)
    assert result["main"][0]["category"] == "journey_relevant"
    assert result["main"][0]["assessments"][0]["temporal_status"] == "within_window"
    assert result["main"][0]["impact_confirmed"] is False
    assert "operating_hours" not in str(result)


def test_shared_notice_is_selected_once_with_separate_service_assessments():
    source = notice()
    result = select_departure_notices(board([source], contextual=[source], route=[source], count=2), destination_stop_id=9002)
    assert len(result["main"]) == 1
    item = result["main"][0]
    assert item["associated_run_refs"] == ["run-0", "run-1"]
    assert item["sources"] == ["associated", "contextual", "route"]
    assert {row["departure_index"] for row in item["assessments"]} == {0, 1}


def test_missing_ids_are_not_merged_into_one_potentially_different_notice():
    result = select_departure_notices(board([notice(disruption_id=None), notice(disruption_id=None, title="Other warning")]))
    assert len(result["main"]) == 2 and result["main"][0]["notice_ref"] != result["main"][1]["notice_ref"]


def test_empty_board_retains_a_serious_endpoint_warning_without_inventing_a_service():
    result = select_departure_notices(board(contextual=[notice()], count=0), destination_stop_id=9002)
    assert result["main"][0]["category"] == "serious_uncertain"
    assert result["main"][0]["associated_run_refs"] == []
    assert result["main"][0]["assessments"][0]["run_ref"] is None


def test_original_tool_evidence_is_available_for_explicit_details_and_trace(monkeypatch):
    data = board([notice(), notice(disruption_id=8102, title="Southern Cross lift maintenance",
        disruption_type="Accessibility", description="Lift out of service.", stops=[{"stop_id": 1221}])], count=2)
    before = deepcopy(data.model_dump(mode="json"))
    monkeypatch.setattr(agent_tools.departure_service, "get_departures_with_disruptions", lambda *a, **k: data)
    context = agent_tools.ToolContext(known_stop_ids={1162})
    output = agent_tools.execute_tool("get_departures_with_disruptions", '{"stop_id":1162,"limit":2}', context)
    assert output["ok"] and len(output["board"]["departures"]) == 2
    selection = output["board"]["passenger_notice_selection"]
    assert [row["disruption_id"] for row in selection["main"]] == [8101]
    assert [row["disruption_id"] for row in selection["on_request"]] == [8102]
    for index, entry in enumerate(output["board"]["departures"]):
        assert entry["departure"]["run_ref"] == before["departures"][index]["departure"]["run_ref"]
        assert [row["description"] for row in entry["associated_disruptions"]] == [
            row["description"] for row in before["departures"][index]["associated_disruptions"]]
    assert data.model_dump(mode="json") == before


def test_passenger_answer_contract_uses_selection_and_retains_uncertainty():
    policy = " ".join(agent.INSTRUCTIONS.split())
    for text in ("board.passenger_notice_selection", "Do not routinely include these in an ordinary departure answer",
                 "When the user explicitly asks about disruptions or notice details", "An empty main list is not an all-clear",
                 "Present confirmed services in board.departures order", "Do not invent arrival times",
                 "serious_uncertain", "Different described hours do not prove non-impact",
                 "association alone is not proof", "never replace unknown timing with 'on time'"):
        assert text in policy
