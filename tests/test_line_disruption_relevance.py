"""19B synthetic notice facts, aware clocks and offline agent integration."""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import socket

import httpx
import httpx2
import pytest

import agent
from agent_trace import AgentTrace
from conversation import ConversationState
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient
from line_disruption_service import get_line_disruptions
from ptv import PTVConfig, PTVRequestError


ROOT = Path(__file__).resolve().parents[1]
BASE = json.loads((ROOT / 'tests/fixtures/line_relevance_frankston.json').read_text(encoding='utf-8'))
REFERENCE = datetime.fromisoformat(BASE['as_of_utc'])  # 3:00 pm AEDT, independently fixed.


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('19B tests must not load credentials or call live APIs')
    monkeypatch.setattr(agent, 'OpenAI', forbidden)
    monkeypatch.setattr(agent, 'load_dotenv', forbidden)
    monkeypatch.setattr(PTVConfig, 'from_env', forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


def service(data=None, *, reference=REFERENCE, name='Frankston'):
    transport = FixtureTransport(data or deepcopy(BASE))
    result = get_line_disruptions(name, config=transport.config, transport=transport, clock=lambda: reference)
    transport.assert_all_used()
    assert transport.miss_count == 0 and transport.match_counts == (1, 1)
    return result


def one_notice(**fields):
    data = deepcopy(BASE)
    data['responses'][1]['response']['body']['disruptions'] = {'metro_train': [{
        'disruption_id': 8190, 'title': 'Frankston: service changes', 'disruption_status': 'Current',
        'routes': [{'route_id': 8901, 'route_name': 'Frankston', 'route_type': 0}], **fields}]}
    return data


def test_fixed_fixture_prioritises_actual_line_changes_and_keeps_every_record():
    result = service()
    rows = {entry.disruption.disruption_id: entry for entry in result.notices}
    assert [entry.disruption.disruption_id for entry in result.notices] == [8101, 8109, 8103, 8106, 8104, 8108, 8107, 8105, 8102]
    assert rows[8101].temporal_status == 'active' and rows[8101].relevance_category == 'direct_line'
    assert rows[8109].impact_kind == 'replacement_buses'
    assert rows[8103].temporal_status == 'upcoming' and rows[8103].disruption.disruption_status == 'Planned'
    assert rows[8102].temporal_status == 'ended' and rows[8102].disruption.disruption_status == 'Current'
    assert rows[8102].disruption.to_date.isoformat() == '2026-11-28T03:30:00+00:00'
    assert rows[8107].temporal_status == 'timing_unknown'
    assert rows[8101].disruption.source_groups == ['metro_train', 'general']
    assert rows[8101].disruption.url.endswith('/synthetic-8101')
    assert len(rows) == 9  # The duplicate ID was merged; no unique notice was discarded.


@pytest.mark.parametrize('start,end,reference,expected', [
    ('2026-11-28T03:00:00Z', '2026-11-28T05:00:00Z', '2026-11-28T04:00:00Z', 'active'),
    ('2026-11-28T05:00:00Z', '2026-11-28T06:00:00Z', '2026-11-28T04:00:00Z', 'upcoming'),
    ('2026-11-28T02:29:00Z', '2026-11-28T03:30:00Z', '2026-11-28T04:00:00Z', 'ended'),
    ('2026-11-28T03:00:00Z', '2026-11-28T05:00:00Z', '2026-11-28T03:00:00Z', 'active'),
    ('2026-11-28T03:00:00Z', '2026-11-28T05:00:00Z', '2026-11-28T05:00:00Z', 'ended'),
    (None, None, '2026-11-28T04:00:00Z', 'timing_unknown'),
    ('2026-11-28T03:00:00Z', None, '2026-11-28T04:00:00Z', 'timing_unknown'),
    (None, '2026-11-28T03:00:00Z', '2026-11-28T04:00:00Z', 'timing_unknown'),
    ('2026-11-28T05:00:00Z', '2026-11-28T03:00:00Z', '2026-11-28T04:00:00Z', 'timing_unknown'),
    ('2026-11-28T04:00:00Z', '2026-11-28T04:00:00Z', '2026-11-28T04:00:00Z', 'timing_unknown'),
    # 11:50 pm to 12:10 am Melbourne, evaluated at midnight.
    ('2026-11-28T12:50:00Z', '2026-11-28T13:10:00Z', '2026-11-28T13:00:00Z', 'active'),
    # Melbourne fall-back: 2:50 am AEDT to 2:10 am AEST is a forward UTC interval.
    ('2026-04-04T15:50:00Z', '2026-04-04T16:10:00Z', '2026-04-04T16:00:00Z', 'active'),
    # Melbourne spring-forward: 1:55 am AEST to 3:05 am AEDT.
    ('2026-10-03T15:55:00Z', '2026-10-03T16:05:00Z', '2026-10-03T16:00:00Z', 'active'),
    ('2026-11-28T14:00:00+11:00', '2026-11-28T16:00:00+11:00', '2026-11-28T15:00:00+11:00', 'active'),
])
def test_time_windows_are_aware_half_open_and_independent_of_ptv_current(start, end, reference, expected):
    result = service(one_notice(from_date=start, to_date=end), reference=datetime.fromisoformat(reference))
    entry = result.notices[0]
    assert entry.temporal_status == expected
    assert entry.disruption.disruption_status == 'Current' and entry.status_group == 'current'
    if expected == 'ended':
        assert entry.presentation_priority == 90


def test_stony_point_focus_is_secondary_despite_matching_frankston_route_id():
    entry = next(row for row in service().notices if row.disruption.disruption_id == 8104)
    assert entry.route_scope == 'explicit_route_match'
    assert entry.relevance_category == 'connecting_service'
    assert entry.relevance_reason == 'other_associated_line_named_in_title'
    assert entry.focus_line_names == ['Stony Point']
    assert {route['route_id'] for route in entry.disruption.routes} == {8901, 8902}


@pytest.mark.parametrize('name,route_id', [('Frankston', 8901), ('Belgrave', 8903), ('Lilydale', 8904)])
def test_shared_southern_cross_maintenance_remains_available_as_context_across_lines(name, route_id):
    data = deepcopy(BASE)
    broad = deepcopy(data['responses'][1]['response']['body']['disruptions']['general'][1])
    data['responses'][1]['request']['path'] = f'/v3/disruptions/route/{route_id}'
    data['responses'][1]['response']['body']['disruptions'] = {'general': [broad]}
    entry = service(data, name=name).notices[0]
    assert entry.relevance_category == 'contextual' and entry.impact_kind == 'access'
    assert entry.relevance_reason == 'shared_or_unspecified_station_access'
    assert entry.explicit_access_warning is False and entry.presentation_priority == 80
    assert entry.disruption.stops[0]['stop_name'] == 'Southern Cross'


def test_accessibility_warnings_remain_visible_with_known_or_unknown_scope_and_dates():
    rows = {entry.disruption.disruption_id: entry for entry in service().notices}
    assert rows[8106].relevance_category == 'station_access' and rows[8106].explicit_access_warning
    assert rows[8106].presentation_priority == 40
    assert rows[8108].relevance_category == 'uncertain' and rows[8108].explicit_access_warning
    assert rows[8108].temporal_status == 'timing_unknown' and rows[8108].presentation_priority == 60
    assert rows[8108].disruption.description.startswith('No step-free access')


@pytest.mark.parametrize('description,warning', [
    ('Step-free access is not restricted.', False),
    ('The lift is not out of service.', False),
    ('The lift is out of service.', True),
    ('No step-free access is available.', True),
])
def test_access_warning_hint_distinguishes_explicit_restrictions_from_denials(description, warning):
    entry = service(one_notice(title='Station access update', description=description)).notices[0]
    assert entry.explicit_access_warning is warning


@pytest.mark.parametrize('fields,category,reason', [
    ({'title': 'Service information', 'disruption_type': None}, 'uncertain', 'association_without_clear_service_focus'),
    ({'routes': None}, 'uncertain', 'no_explicit_requested_route'),
    ({'routes': [{'route_id': 8902, 'route_type': 0}]}, 'contextual', 'no_explicit_requested_route'),
    ({'title': 'Frankston and Stony Point: service changes', 'routes': [{'route_id': 8901}, {'route_id': 8902}]}, 'uncertain', 'multiple_lines_named_in_title'),
    ({'title': 'Stony Point: replacement buses', 'routes': [{'route_id': 8901}]}, 'uncertain', 'title_route_not_associated'),
])
def test_unclear_associations_are_not_guessed(fields, category, reason):
    entry = service(one_notice(**fields)).notices[0]
    assert entry.relevance_category == category and entry.relevance_reason == reason


@pytest.mark.parametrize('title,kind', [('No cancellations reported', 'unspecified'),
                                      ('Replacement buses are not required', 'unspecified'),
                                      ('Major delays on Frankston', 'major_delay'),
                                      ('Minor delays on Frankston', 'unspecified'),
                                      ('Do not infer cancellations', 'unspecified')])
def test_topic_hints_do_not_invent_severity_or_specific_service_facts(title, kind):
    entry = service(one_notice(title=title)).notices[0]
    assert entry.impact_kind == kind
    # A topic is not a generated assertion of cancellation/delay or service identity.
    assert entry.disruption.title == title and not hasattr(entry, 'run_ref')


@pytest.mark.parametrize('value', ['invalid date', '2026-11-28', '2026-11-28T15:00:00'])
def test_malformed_dates_use_the_existing_controlled_client_failure(value):
    data = one_notice(from_date=value, to_date='2026-11-28T05:00:00Z')
    transport = FixtureTransport(data)
    with pytest.raises(PTVRequestError, match='timestamp'):
        get_line_disruptions('Frankston', config=transport.config, transport=transport)


class CaptureClient(ScriptedClient):
    def __init__(self, replies):
        super().__init__(replies)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return super().create(**kwargs)


def agent_run(data, *, state=None):
    transport, trace = FixtureTransport(data), AgentTrace()
    client = CaptureClient([{'tool': 'get_line_disruptions', 'arguments': {'line_name': 'Frankston'}},
                            {'answer': 'Captured offline notice summary.'}])
    with transport.reference_time():
        answer = agent.answer_question('Any disruptions on the Frankston line?', client=client,
            model='scripted', trace=trace, conversation=state, ptv_config=transport.config, ptv_transport=transport)
    return answer, transport, trace, client


def test_reference_time_annotations_original_records_and_order_reach_model_and_sanitized_trace():
    original = deepcopy(BASE)
    _, transport, trace, client = agent_run(deepcopy(BASE), state=ConversationState())
    transport.assert_all_used()
    result = trace.tool_calls[0]['result']
    assert result['retrieved_at_local'] == '2026-11-28 15:00:00 AEDT'
    sent = next(row for row in reversed(client.requests[-1]['input']) if isinstance(row, dict) and row.get('type') == 'function_call_output')
    output = json.loads(sent['output'])
    assert len(output['notices']) == len(result['notices']) == 9
    for full, sanitized in zip(output['notices'], result['notices'], strict=True):
        for key in ('temporal_status', 'relevance_category', 'relevance_reason', 'impact_kind',
                    'focus_line_names', 'explicit_access_warning', 'presentation_priority'):
            assert full[key] == sanitized[key]
    assert BASE == original
    assert output['notices'][0]['disruption']['url'].endswith('synthetic-8101')
    assert 'url' not in result['notices'][0]['disruption']
    assert 'fixture-key' not in json.dumps(trace.as_dict())
    ended = next(row for row in result['notices'] if row['disruption']['disruption_id'] == 8102)
    assert ended['temporal_status'] == 'ended' and ended['disruption']['disruption_status'] == 'Current'


@pytest.mark.parametrize('failure', ['http', 'missing_payload', 'bad_date'])
def test_api_or_incomplete_data_is_unavailable_not_no_disruptions(failure):
    data = deepcopy(BASE)
    response = data['responses'][1]['response']
    if failure == 'http':
        response['status_code'] = 503
    elif failure == 'missing_payload':
        response['body'] = {'status': {'health': 1}}
    else:
        response['body']['disruptions']['metro_train'][0]['from_date'] = 'bad-date'
    state = ConversationState('Richmond', 2, 'Blackburn')
    _, transport, trace, _ = agent_run(data, state=state)
    transport.assert_all_used()
    result = trace.tool_calls[0]['result']
    assert result['ok'] is False and result['error']['code'] == 'data_unavailable'
    assert 'notices' not in result
    assert state.preferences() == {'station_name': 'Richmond', 'departure_limit': 2, 'destination_name': 'Blackburn'}


def test_explicit_empty_records_do_not_mean_ended_or_network_wide_all_clear():
    data = deepcopy(BASE)
    data['responses'][1]['response']['body']['disruptions'] = {'metro_train': [], 'general': []}
    _, transport, trace, _ = agent_run(data)
    transport.assert_all_used()
    result = trace.tool_calls[0]['result']
    assert result['ok'] is True and result['status'] == 'no_records' and result['notices'] == []


def test_line_query_then_destination_follow_up_retains_preferences_and_fetches_fresh_data():
    state = ConversationState('Richmond', 1, 'Blackburn')
    _, line_http, _, _ = agent_run(deepcopy(BASE), state=state)
    line_http.assert_all_used()
    scenarios = json.loads((ROOT / 'evals/destination_dataset.json').read_text())['scenarios']
    spec = next(row for row in scenarios if row['scenario_id'] == 'change_origin_retain_destination')['turns'][1]
    transport, trace = FixtureTransport.from_file(ROOT / 'evals' / spec['fixture']), AgentTrace()
    client = ScriptedClient([*({'tool': call['name'], 'arguments': call['arguments']} for call in spec['expected_calls']),
                             {'answer': 'Fresh destination information.'}])
    with transport.reference_time():
        agent.answer_question(spec['question'], client=client, model='scripted', conversation=state,
            ptv_config=transport.config, ptv_transport=transport, trace=trace)
    assert transport.match_counts == (1, 1, 1, 1, 0, 0)
    assert state.preferences() == spec['expected_state_after']
    assert [row['tool_name'] for row in trace.tool_calls] == ['search_stations', 'search_stations', 'get_departures_to_destination']


def test_policy_uses_deterministic_time_and_relevance_without_discarding_material_warnings():
    policy = ' '.join(agent.INSTRUCTIONS.split())
    for phrase in ('temporal_status for objective time classification', 'An ended notice must not appear as an active disruption',
                   'timing_unknown is not ended', 'Connecting / other services', 'Do not present it as a direct Frankston cancellation',
                   'contextual notices such as shared Southern Cross maintenance', 'Keep explicit_access_warning notices visible once',
                   'does not establish a transfer point or network connection', 'impact_kind is only an explicit-source topic/sorting hint',
                   'A route-level notice does not prove every train is affected', 'never guarantee normal operation',
                   'describe that limited result rather than claiming there are no disruptions'):
        assert phrase in policy
