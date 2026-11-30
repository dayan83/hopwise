"""Exact whitespace/case normalization, with IDs supplied only by synthetic PTV."""

import json
import socket

import httpx
import pytest

from agent_tools import ToolContext, execute_tool
from conversation import resolve_station
from ptv import PTVConfig, search_stations
from station_names import CANONICAL_MULTIWORD_NAMES, canonical_search_term, station_name_key


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Station normalization must not load credentials or use live HTTP")
    monkeypatch.setattr(PTVConfig, "from_env", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.mark.parametrize("query", ["boxhill", "BOXHILL", "box hill", "  bOx  hIlL ", "box\thill", "Box Hill Station"])
def test_box_hill_uses_one_canonical_search_with_verified_response_id(query):
    requests = []
    def respond(request):
        requests.append(request)
        assert request.url.path == "/v3/search/Box Hill"
        assert request.url.params["route_types"] == "0"
        assert request.url.params["devid"] == "synthetic-developer" and request.url.params["signature"]
        return httpx.Response(200, json={"stops": [{"stop_name": "Box Hill", "stop_id": 9002,
            "stop_suburb": "Box Hill", "route_type": 0}]})
    result = search_stations(query, PTVConfig("synthetic-developer", "synthetic-key", "https://ptv.example"),
                             transport=httpx.MockTransport(respond))
    assert len(requests) == 1 and resolve_station(query, result)["stop_id"] == 9002
    assert result[0]["stop_name"] == "Box Hill"


@pytest.mark.parametrize("name", CANONICAL_MULTIWORD_NAMES)
def test_reviewed_multiword_names_accept_exact_compact_variations(name):
    assert canonical_search_term(name.replace(" ", "").upper()) == name
    assert canonical_search_term("  " + name.replace(" ", "   ") + "  ") == name


@pytest.mark.parametrize("query", ["Rich", "XYZABC", "boxhil", "Box-Hill", "Richmond", "A/B & C?#"])
def test_unknown_or_ordinary_terms_are_not_guessed_or_fuzzily_rewritten(query):
    assert canonical_search_term(query) == query


def test_canonical_collision_is_not_arbitrarily_resolved():
    assert canonical_search_term("boxhill", names=("Box Hill", "Boxhill")) == "boxhill"
    assert resolve_station("boxhill", [{"stop_name": "Box Hill", "stop_id": 1},
                                       {"stop_name": "Boxhill", "stop_id": 2}]) is None
    assert resolve_station("Unknown", []) is None


def test_compact_match_among_results_is_unique_and_preserves_other_matches():
    stops = [{"stop_name": "Box Hill", "stop_id": 9002}, {"stop_name": "Box Hill North", "stop_id": 9003}]
    assert resolve_station("BOXHILL", stops) is stops[0]
    assert len(stops) == 2
    assert resolve_station("Rich", [{"stop_name": "Richmond", "stop_id": 1},
                                    {"stop_name": "East Richmond", "stop_id": 2}]) is None


def test_agent_provenance_uses_returned_ids_not_alias_catalogue_ids():
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"stops": [{"stop_name": "Box Hill", "stop_id": 9002,
                                                   "stop_suburb": "Box Hill", "route_type": 0}]})
    context = ToolContext(config=PTVConfig("synthetic-developer", "synthetic-key", "https://ptv.example"),
                          transport=httpx.MockTransport(respond))
    result = execute_tool("search_stations", json.dumps({"query": "boxhill"}), context)
    assert result["ok"] and context.known_stop_ids == {9002}
    assert context.resolved_stations[9002]["stop_name"] == "Box Hill"
    rejected = execute_tool("get_departures_with_disruptions", '{"stop_id":123456,"limit":3}', context)
    assert not rejected["ok"] and rejected["error"]["code"] == "unverified_stop_id"
    rejected = execute_tool("get_departures_to_destination",
        '{"origin_stop_id":9002,"destination_stop_id":123456,"limit":3}', context)
    assert not rejected["ok"] and rejected["error"]["code"] == "unverified_destination_stop_id"
    assert len(requests) == 1
    assert all(isinstance(name, str) for name in CANONICAL_MULTIWORD_NAMES)


def test_name_key_preserves_punctuation_instead_of_broad_fuzzy_matching():
    assert station_name_key("BOX HILL") == station_name_key("boxhill")
    assert station_name_key("Box-Hill") != station_name_key("Box Hill")
