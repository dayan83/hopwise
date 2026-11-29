"""Synthetic line-disruption HTTP fixtures and scripted LLMs; no live APIs."""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import socket

import httpx
import httpx2
import pytest

import agent
import agent_tools
from agent_trace import AgentTrace
from conversation import ConversationState
from evals.fixture_transport import FixtureMiss, FixtureTransport
from evals.multiturn import ScriptedClient
from evals.run import RecordingClient
from line_disruption_service import get_line_disruptions
from ptv import PTVConfig, PTVRequestError, get_train_routes


FIXTURES = Path(__file__).parent / 'fixtures'
BASE = json.loads((FIXTURES / 'line_disruptions.json').read_text(encoding='utf-8'))
REFERENCE = datetime.fromisoformat(BASE['as_of_utc'])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Line disruption tests must use synthetic fixtures, never live APIs or credentials')
    monkeypatch.setattr(agent, 'OpenAI', forbidden)
    monkeypatch.setattr(agent, 'load_dotenv', forbidden)
    monkeypatch.setattr(PTVConfig, 'from_env', forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


def fixture(groups=None, *, route_id=7301):
    data = deepcopy(BASE)
    data['responses'][1]['request']['path'] = f'/v3/disruptions/route/{route_id}'
    if groups is not None:
        data['responses'][1]['response']['body']['disruptions'] = groups
    return data


def service(data=None, name='Belgrave'):
    transport = FixtureTransport(data or fixture())
    result = get_line_disruptions(name, config=transport.config, transport=transport, clock=lambda: REFERENCE)
    return result, transport


class RecordingScriptedClient(ScriptedClient):
    def __init__(self, replies):
        super().__init__(replies)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return super().create(**kwargs)


def run(data=None, *, question='Any disruptions on the Belgrave line?', line='Belgrave', state=None, text=None):
    transport, trace = FixtureTransport(data or fixture()), AgentTrace()
    model = RecordingScriptedClient([
        {'tool': 'get_line_disruptions', 'arguments': {'line_name': line}},
        {'answer': text or 'Belgrave — Current: selected services cancelled; step-free access unavailable. Planned: replacement buses.'}])
    recording = RecordingClient(model)
    with transport.reference_time():
        answer = agent.answer_question(question, client=recording, model='scripted', conversation=state,
            trace=trace, ptv_config=transport.config, ptv_transport=transport)
    return answer, transport, trace, model, recording


def test_routes_are_signed_and_filtered_by_mode():
    transport = FixtureTransport(fixture())
    routes = get_train_routes(transport.config, transport=transport)
    assert [(route.route_id, route.route_name) for route in routes] == [(7301, 'Belgrave'), (7302, 'Frankston'), (7303, 'Lilydale')]
    assert transport.match_counts == (1, 0)


@pytest.mark.parametrize('name', ['Belgrave', 'Belgrave Line', '  BELGRAVE  line ', 'belgrave'])
def test_name_resolution_uses_actual_route_catalogue_and_preserves_statuses(name):
    result, transport = service(name=name)
    transport.assert_all_used()
    assert transport.match_counts == (1, 1) and transport.miss_count == 0
    assert result.line.route_id == 7301 and result.line.route_name == 'Belgrave'
    assert result.status == 'resolved'
    by_id = {entry.disruption.disruption_id: entry for entry in result.notices}
    assert len(by_id) == 5 and 7499 not in by_id
    assert by_id[7401].status_group == 'current' and by_id[7401].date_relation == 'within_window'
    assert by_id[7401].disruption.disruption_status == 'Current'
    assert by_id[7401].disruption.source_groups == ['metro_train', 'general']
    assert by_id[7402].status_group == 'planned' and by_id[7402].date_relation == 'before_window'
    assert by_id[7403].disruption.to_date is None and by_id[7403].date_relation == 'unknown'
    assert by_id[7401].route_scope == by_id[7403].route_scope == 'explicit_route_match'
    assert by_id[7404].route_scope == 'other_routes_listed'
    assert by_id[7405].route_scope == 'unspecified' and by_id[7405].status_group == 'other'
    assert by_id[7401].disruption.url == 'https://ptv.example/notices/synthetic-7401'


def test_route_ids_are_not_hardcoded():
    data = fixture(route_id=765432)
    data['responses'][0]['response']['body']['routes'][0]['route_id'] = 765432
    result, transport = service(data)
    transport.assert_all_used()
    assert result.line.route_id == 765432
    assert result.notices[0].route_scope == 'other_routes_listed'  # Never rewrite notice route IDs to agree.


def test_planned_works_only_are_not_reclassified_current():
    planned = deepcopy(BASE['responses'][1]['response']['body']['disruptions']['metro_train'][1])
    result, transport = service(fixture({'metro_train': [planned]}))
    transport.assert_all_used()
    assert len(result.notices) == 1 and result.notices[0].status_group == 'planned'
    assert result.notices[0].disruption.from_date.isoformat() == '2026-11-29T11:00:00+00:00'


@pytest.mark.parametrize('status,start,end,relation,group', [
    ('Current', '2026-11-29T00:00:00Z', '2026-11-30T00:00:00Z', 'before_window', 'current'),
    ('Current', '2026-11-25T00:00:00Z', '2026-11-26T00:00:00Z', 'after_window', 'current'),
    ('Planned', '2026-11-25T00:00:00Z', '2026-11-26T00:00:00Z', 'after_window', 'planned'),
    ('Resolved', None, None, 'unknown', 'other'),
    (None, None, None, 'unknown', 'other'),
    ('Current', '2026-11-29T00:00:00Z', '2026-11-26T00:00:00Z', 'invalid_window', 'current'),
    ('Planned', '2026-11-29T00:00:00Z', None, 'unknown', 'planned'),
])
def test_status_and_date_evidence_do_not_invent_activity(status, start, end, relation, group):
    notice = {'disruption_id': 7440, 'disruption_status': status, 'from_date': start, 'to_date': end}
    result, transport = service(fixture({'metro_train': [notice]}))
    transport.assert_all_used()
    assert result.notices[0].disruption.disruption_status == status
    assert result.notices[0].status_group == group and result.notices[0].date_relation == relation


def test_notice_with_conflicting_transport_mode_is_not_an_explicit_train_route_match():
    result, _ = service(fixture({'general': [{'disruption_id': 7441, 'routes': [{'route_id': 7301, 'route_type': 1}]}]}))
    assert result.notices[0].route_scope == 'other_routes_listed'


@pytest.mark.parametrize('groups', [{}, {'metro_train': [], 'general': []}])
def test_explicit_empty_response_is_no_records_not_api_failure(groups):
    result, transport = service(fixture(groups))
    transport.assert_all_used()
    assert result.status == 'no_records' and result.notices == [] and result.line.route_id == 7301


def test_incomplete_notice_fields_remain_unknown():
    result, transport = service(fixture({'metro_train': [{'disruption_id': 7410}]}))
    transport.assert_all_used()
    notice = result.notices[0]
    assert notice.disruption.title is notice.disruption.disruption_status is notice.disruption.to_date is None
    assert notice.status_group == 'other' and notice.route_scope == 'unspecified' and notice.date_relation == 'unknown'


@pytest.mark.parametrize('kind', ['unknown', 'ambiguous', 'duplicate_exact', 'single_partial'])
def test_unknown_and_ambiguous_lines_clarify_without_disruption_requests_or_state_changes(kind):
    data = fixture()
    routes = data['responses'][0]['response']['body']['routes']
    name = 'XYZABC' if kind == 'unknown' else 'Bel'
    if kind == 'ambiguous':
        routes.append({'route_id': 7398, 'route_name': 'Belmont', 'route_type': 0})
    if kind == 'duplicate_exact':
        name = 'Belgrave'
        routes.append({'route_id': 7398, 'route_name': 'Belgrave Line', 'route_type': 0})
    state = ConversationState('Richmond', 2, 'Blackburn')
    before = state.preferences()
    answer, transport, trace, model, _ = run(data, line=name, state=state)
    assert 'Which' in answer and 'line' in answer
    assert transport.match_counts == (1, 0) and model.index == 1
    assert trace.tool_calls[0]['result']['status'] == ('unknown_line' if kind == 'unknown' else 'ambiguous_line')
    assert state.preferences() == before


@pytest.mark.parametrize('name', ['', '  ', '12', '7301', 'x' * 101, 'Belgrave\nline', 7301, None])
def test_invalid_tool_arguments_are_rejected_before_http(name):
    transport = FixtureTransport(fixture())
    result = agent_tools.execute_tool('get_line_disruptions', json.dumps({'line_name': name}),
                                      agent_tools.ToolContext(config=transport.config, transport=transport))
    assert result['ok'] is False and result['error']['code'] == 'invalid_arguments'
    assert transport.match_counts == (0, 0)


def test_tool_schema_exposes_a_name_and_cannot_accept_route_ids():
    schema = next(tool for tool in agent_tools.TOOL_DEFINITIONS if tool['name'] == 'get_line_disruptions')['parameters']
    assert schema['required'] == ['line_name'] and set(schema['properties']) == {'line_name'}
    assert schema['additionalProperties'] is False
    transport = FixtureTransport(fixture())
    result = agent_tools.execute_tool('get_line_disruptions', '{"line_name":"Belgrave","route_id":7301}',
        agent_tools.ToolContext(config=transport.config, transport=transport))
    assert result['error']['code'] == 'invalid_arguments' and transport.match_counts == (0, 0)


@pytest.mark.parametrize('failure', ['routes_http', 'disruptions_http', 'missing_group', 'null_group', 'bad_timestamp', 'bad_record', 'offline'])
def test_failures_are_controlled_and_never_report_an_empty_success(failure, caplog, capsys):
    data = fixture()
    response = data['responses'][1]['response']
    if failure == 'routes_http':
        data['responses'][0]['response']['status_code'] = 503
    elif failure == 'disruptions_http':
        response['status_code'] = 503
        response['body'] = {'message': 'private-key https://ptv.example/v3/route?signature=private-signature'}
    elif failure == 'missing_group':
        response['body'] = {'status': {'health': 1}}
    elif failure == 'null_group':
        response['body']['disruptions'] = None
    elif failure == 'bad_timestamp':
        response['body']['disruptions']['metro_train'][0]['from_date'] = 'not-a-date'
    elif failure == 'bad_record':
        response['body']['disruptions']['metro_train'].append(17)
    else:
        response['body']['status']['health'] = 0
    state = ConversationState('Richmond', 2, 'Blackburn')
    before = state.preferences()
    answer, transport, trace, _, _ = run(data, state=state, text='Line disruption information is unavailable; try again later.')
    assert 'unavailable' in answer and trace.status == 'completed'
    result = trace.tool_calls[0]['result']
    assert result['ok'] is False and result['error']['code'] == 'data_unavailable'
    assert 'notices' not in result and state.preferences() == before
    rendered = json.dumps(trace.as_dict()) + caplog.text + capsys.readouterr().out
    for secret in ('fixture-key', 'private-key', 'private-signature', 'signature='):
        assert secret not in rendered
    assert transport.miss_count == 0


@pytest.mark.parametrize('question,line,route_id', [
    ('Any disruptions on the Belgrave line?', 'Belgrave', 7301),
    ("What's happening on the Lilydale line?", 'Lilydale', 7303),
    ('Are there cancellations on the Frankston line?', 'Frankston', 7302),
])
@pytest.mark.parametrize('with_state', [False, True])
def test_line_tool_sequence_requires_no_station_and_preserves_preferences(question, line, route_id, with_state):
    state = ConversationState('Richmond', 2, 'Blackburn') if with_state else None
    before = state.preferences() if state else None
    answer, transport, trace, model, recording = run(fixture({}, route_id=route_id),
        question=question, line=line, state=state, text=f'No disruption records were returned for {line} in this lookup; normal operation is not guaranteed.')
    transport.assert_all_used()
    assert 'Which Melbourne train station' not in answer
    assert [call['tool_name'] for call in trace.tool_calls] == ['get_line_disruptions']
    assert trace.tool_calls[0]['arguments'] == {'line_name': line}
    assert recording.requested_tool_calls[0]['arguments'] == {'line_name': line}
    assert recording.requested_tool_calls[0]['omitted_argument_fields'] is False
    assert model.index == 2 and (state.preferences() if state else None) == before


def test_material_accessibility_and_context_reach_tools_traces_and_model_without_suppression():
    _, transport, trace, model, _ = run(state=ConversationState())
    transport.assert_all_used()
    notices = trace.tool_calls[0]['result']['notices']
    assert [row['disruption']['disruption_id'] for row in notices] == [7401, 7402, 7403, 7404, 7405]
    assert notices[2]['disruption']['title'] == 'Belgrave step-free access unavailable'
    assert notices[2]['disruption']['to_date'] is None
    assert notices[1]['disruption']['from_date_local'] == '2026-11-29 22:00:00 AEDT'
    assert notices[3]['route_scope'] == 'other_routes_listed'
    sent = next(item for item in reversed(model.requests[-1]['input']) if isinstance(item, dict) and item.get('type') == 'function_call_output')
    assert sent['call_id'] == trace.tool_calls[0]['call_id']
    payload = json.loads(sent['output'])
    assert payload['notices'][0]['disruption']['url'].endswith('/synthetic-7401')
    assert 'url' not in notices[0]['disruption']  # Trace policy still omits URLs.
    assert payload['line']['route_id'] == 7301 and trace.tool_calls[0]['result']['line']['route_id'] == 7301


def test_departure_freshness_guard_cannot_be_bypassed_without_a_validated_tool():
    for script in ([{'answer': 'Here are some trains.'}],
                   [{'tool': 'get_line_disruptions', 'arguments': {'line_name': 17}}, {'answer': 'Here are some trains.'}]):
        client, state = ScriptedClient(script), ConversationState('Richmond', 2)
        with pytest.raises(agent.AgentError, match='Fresh departure information'):
            agent.answer_question('Next trains?', client=client, model='scripted', conversation=state)


def test_a_new_line_query_does_not_reuse_a_previous_result_or_leak_session_preferences():
    first, second = ConversationState('Richmond', 2, 'Blackburn'), ConversationState()
    _, one, _, _, _ = run(state=first)
    _, two, _, _, _ = run(fixture({}), state=first)
    _, three, _, _, _ = run(fixture({}), state=second)
    assert one.match_counts == two.match_counts == three.match_counts == (1, 1)
    assert first.preferences() == {'station_name': 'Richmond', 'departure_limit': 2, 'destination_name': 'Blackburn'}
    assert second.preferences() == {'station_name': None, 'departure_limit': None}


def test_destination_follow_up_still_uses_fresh_station_validation_after_an_intervening_line_query():
    evals = Path(__file__).resolve().parents[1] / 'evals'
    scenario = next(row for row in json.loads((evals / 'destination_dataset.json').read_text())['scenarios']
                    if row['scenario_id'] == 'change_origin_retain_destination')
    state = ConversationState()
    for index, turn in enumerate(scenario['turns']):
        transport = FixtureTransport.from_file(evals / turn['fixture'])
        trace = AgentTrace()
        client = ScriptedClient([*({'tool': call['name'], 'arguments': call['arguments']} for call in turn['expected_calls']),
                                 {'answer': 'Fresh fixture-backed destination information.'}])
        with transport.reference_time():
            agent.answer_question(turn['question'], client=client, model='scripted', conversation=state,
                trace=trace, ptv_config=transport.config, ptv_transport=transport)
        assert transport.match_counts == (1, 1, 1, 1, 0, 0)
        assert state.preferences() == turn['expected_state_after']
        assert [call['tool_name'] for call in trace.tool_calls] == ['search_stations', 'search_stations', 'get_departures_to_destination']
        if index == 0:
            before = state.preferences()
            _, line_http, _, _, _ = run(state=state)
            line_http.assert_all_used()
            assert state.preferences() == before


@pytest.mark.parametrize('malformed', [None, {}, 'bad', [{'route_id': True, 'route_name': 'Belgrave', 'route_type': 0}],
                                      [{'route_id': 7301, 'route_name': '', 'route_type': 0}],
                                      [{'route_id': 7301, 'route_name': 'Belgrave', 'route_type': False}]])
def test_malformed_route_catalogue_is_unavailable_not_an_unknown_line(malformed):
    data = fixture()
    data['responses'][0]['response']['body']['routes'] = malformed
    transport = FixtureTransport(data)
    with pytest.raises(PTVRequestError):
        get_line_disruptions('Belgrave', config=transport.config, transport=transport)
    assert transport.match_counts == (1, 0)


def test_fixture_misses_never_fall_back_to_live_ptv():
    data = fixture()
    data['responses'][1]['request']['path'] = '/v3/disruptions/route/99999'
    transport = FixtureTransport(data)
    with pytest.raises(FixtureMiss):
        get_line_disruptions('Belgrave', config=transport.config, transport=transport)
    assert transport.miss_count == 1


def test_policy_routes_line_questions_and_preserves_grounding_and_departure_rules():
    policy = ' '.join(agent.INSTRUCTIONS.split())
    for phrase in ('call get_line_disruptions with the line_name', 'these questions require no station',
                   'For no_records say no disruption records were returned', 'never guarantee normal operation',
                   'A route-level notice does not prove every train is affected', 'Keep material safety/accessibility warnings available',
                   'other_routes_listed and unspecified scope remain broader context', 'Use Upcoming only when the returned dates support future timing',
                   'For a general departure question, call get_departures_with_disruptions', 'then call get_departures_to_destination'):
        assert phrase in policy
    assert agent.MAX_TOOL_ROUNDS == 5
    assert agent_tools.DESTINATION_CANDIDATE_LIMIT == 20 and agent_tools.DESTINATION_PATTERN_REQUEST_LIMIT == 10
