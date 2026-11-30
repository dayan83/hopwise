"""19B.1 service identity and question-sensitive ordering; entirely offline."""

from copy import deepcopy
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
from evals.multiturn_answer_checks import _records, check_answer
from ptv import PTVConfig


ROOT = Path(__file__).resolve().parents[1]
TIMES = [('2026-11-28T03:45:00Z', '2026-11-28T03:46:00Z', '9'),
         ('2026-11-28T03:50:00Z', '2026-11-28T03:51:00Z', '10')]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Boarding presentation tests must not load credentials or use live APIs')
    monkeypatch.setattr(agent, 'OpenAI', forbidden)
    monkeypatch.setattr(agent, 'load_dotenv', forbidden)
    monkeypatch.setattr(PTVConfig, 'from_env', forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


def boarding_fixture(labels=('Belgrave',), *, origin=(1162, 'Richmond'), destination=(9502, 'Blackburn'), unknown=False):
    """Fixed synthetic runs; each pattern independently lists the requested stop."""
    def stop(identity):
        return {'stop_id': identity[0], 'stop_name': identity[1], 'stop_suburb': identity[1], 'route_type': 0}

    def response(path, query, body, status=200):
        return {'request': {'method': 'GET', 'path': path, 'query': query},
                'response': {'status_code': status, 'body': body}}

    responses = [response('/v3/search/' + identity[1], {'route_types': '0', 'include_outlets': 'false',
        'match_stop_by_suburb': 'false', 'match_route_by_suburb': 'false'}, {'stops': [stop(identity)]})
        for identity in (origin, destination)]
    board = {'departures': [], 'runs': {}, 'routes': {'2101': {'route_id': 2101, 'route_name': 'Synthetic line'}}, 'disruptions': {}}
    patterns = []
    facts = []
    for index, label in enumerate(labels):
        scheduled, estimated, platform = TIMES[index]
        run = f'boarding-run-{index}'
        endpoint = destination if label == destination[1] else (9600 + index, label or 'Run endpoint')
        departure = {'stop_id': origin[0], 'route_id': 2101, 'direction_id': 4101, 'run_ref': run,
                     'scheduled_departure_utc': scheduled, 'estimated_departure_utc': estimated,
                     'platform_number': platform, 'disruption_ids': []}
        details = {'run_ref': run, 'route_id': 2101, 'route_type': 0, 'direction_id': 4101,
                   'final_stop_id': endpoint[0], 'destination_name': label}
        board['departures'].append(departure)
        board['runs'][run] = details
        pattern = {'departures': [
            {**departure, 'departure_sequence': 10, 'estimated_departure_utc': None, 'skipped_stops': []},
            {**departure, 'stop_id': destination[0], 'departure_sequence': 40,
             'scheduled_departure_utc': '2026-11-28T04:10:00Z', 'estimated_departure_utc': None, 'skipped_stops': []},
            {**departure, 'stop_id': endpoint[0], 'departure_sequence': 90,
             'scheduled_departure_utc': '2026-11-28T04:30:00Z', 'estimated_departure_utc': None, 'skipped_stops': []}],
            'stops': {str(origin[0]): stop(origin), str(destination[0]): stop(destination),
                      str(endpoint[0]): stop(endpoint)},
            'runs': {run: details}, 'status': {'health': 1}}
        if endpoint == destination:
            pattern['departures'].pop()
        patterns.append(response(f'/v3/pattern/run/{run}/route_type/0', {'expand': ['1', '3'],
            'date_utc': scheduled.replace('Z', '+00:00'), 'include_skipped_stops': 'true',
            'include_geopath': 'false', 'include_advertised_interchange': 'false'},
            {'message': 'Synthetic pattern unavailable'} if unknown else pattern, 503 if unknown else 200))
        facts.append({**departure, 'destination_name': label})
    responses.append(response(f'/v3/departures/route_type/0/stop/{origin[0]}',
                             {'max_results': '20', 'expand': ['5', '2', '3']}, board))
    responses.extend(patterns)
    spec = {'destination_presentation': True, 'service_label_first': True,
        'answer_service_identity': 'destination_and_scheduled_time',
        'expected_state_after': {'station_name': origin[1], 'destination_name': destination[1], 'departure_limit': len(labels)},
        'expected_facts': {'departures': [] if unknown else facts},
        'destination_expectations': {'origin': stop(origin), 'destination': stop(destination), 'requires_uncertainty': False,
            'answer_destination_aliases': {row['run_ref']: [destination[1]] for row in facts},
            'candidate_outcomes': [{'run_ref': row['run_ref'], 'status': 'unknown' if unknown else 'served'} for row in facts]}}
    data = {'scenario_id': 'synthetic_boarding_presentation', 'as_of_utc': '2026-11-28T03:40:00Z', 'responses': responses}
    return data, spec


def displayed(labels=('Belgrave',), *, origin='Richmond', destination='Blackburn'):
    blocks = []
    for index, label in enumerate(labels):
        estimated, scheduled, platform = [('2:46 pm', '2:45 pm', '9'), ('2:51 pm', '2:50 pm', '10')][index]
        heading = f'**{label} service**\n' if label else ''
        times = (f'{estimated} (estimated) | Platform {platform}\nScheduled {scheduled} | About 1 minute late (estimated).'
                 if label else f'{estimated} (estimated); Scheduled {scheduled}.\nPlatform {platform}.')
        blocks.append(heading + times + f'\nConfirmed to stop at {destination}.')
    return f'{origin} → {destination}\n\n' + '\n\n'.join(blocks)


class CaptureClient(ScriptedClient):
    def __init__(self, replies):
        super().__init__(replies)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        return super().create(**kwargs)


def run_board(labels=('Belgrave',), *, origin=(1162, 'Richmond'), destination=(9502, 'Blackburn'), unknown=False):
    data, spec = boarding_fixture(labels, origin=origin, destination=destination, unknown=unknown)
    text = (f'No confirmed matching service to {destination[1]} was found. Its stopping pattern could not be verified.' if unknown
            else displayed(labels, origin=origin[1], destination=destination[1]))
    client = CaptureClient([
        {'tool': 'search_stations', 'arguments': {'query': origin[1]}},
        {'tool': 'search_stations', 'arguments': {'query': destination[1]}},
        {'tool': 'get_departures_to_destination', 'arguments': {'origin_stop_id': origin[0], 'destination_stop_id': destination[0], 'limit': len(labels)}},
        {'answer': text}])
    transport, trace = FixtureTransport(data), AgentTrace()
    with transport.reference_time():
        answer = agent.answer_question(f'Next trains from {origin[1]} to {destination[1]}?', client=client, model='scripted',
            trace=trace, ptv_config=transport.config, ptv_transport=transport)
    transport.assert_all_used()
    assert transport.miss_count == 0
    return answer, trace.tool_calls[-1]['result'], spec, client


@pytest.mark.parametrize('origin,destination,labels', [
    ((1162, 'Richmond'), (9502, 'Blackburn'), ('Belgrave',)),
    ((9401, 'Bayswater'), (9402, 'Ringwood'), ('Parliament',)),
    ((1162, 'Richmond'), (9502, 'Blackburn'), ('Belgrave', 'Lilydale')),
    ((1162, 'Richmond'), (9502, 'Blackburn'), ('Belgrave', 'Belgrave')),
    ((1162, 'Richmond'), (9502, 'Blackburn'), ('Blackburn',)),
    ((1162, 'Richmond'), (9502, 'Blackburn'), (None,)),
])
def test_service_labels_times_platforms_and_stop_proof_remain_attached(origin, destination, labels):
    answer, result, spec, client = run_board(labels, origin=origin, destination=destination)
    for index, row in enumerate(result['board']['departures']):
        departure = row['departure']
        expected = ('Synthetic line · Towards city' if labels[index] == 'Parliament' else
                    f'To {labels[index]}' if labels[index] else None)
        assert departure['service_label'] == expected
        assert departure['destination_name'] == labels[index]
        assert departure['scheduled_departure_utc'] == TIMES[index][0]
        assert departure['estimated_departure_utc'] == TIMES[index][1]
        assert departure['platform_number'] == TIMES[index][2] and departure['delay_seconds'] == 60
    assert check_answer(spec, answer)['status'] == 'verified'
    sent = next(row for row in reversed(client.requests[-1]['input']) if isinstance(row, dict) and row.get('type') == 'function_call_output')
    assert [row['departure']['service_label'] for row in json.loads(sent['output'])['board']['departures']] == [
        row['departure']['service_label'] for row in result['board']['departures']]
    assert result['search_metadata']['candidate_limit'] == 20 and result['search_metadata']['max_pattern_requests'] == 10


@pytest.mark.parametrize('labels', [('Belgrave',), ('Blackburn',)])
def test_matching_service_label_cannot_replace_unknown_stopping_pattern(labels):
    answer, result, spec, _ = run_board(labels, unknown=True)
    assert result['board']['departures'] == [] and result['search_metadata']['unknown_verifications'] == 1
    assert check_answer(spec, answer)['status'] == 'verified'
    assert check_answer(spec, answer + ' Confirmed to stop at Blackburn.')['status'] == 'factual_mismatch'


@pytest.mark.parametrize('mutation', ['estimated', 'scheduled', 'platform', 'service', 'swapped_platforms',
                                      'swapped_times', 'missing', 'extra', 'stale', 'wrong_stop'])
def test_identification_layout_does_not_relax_factual_checks(mutation):
    _, spec = boarding_fixture(('Belgrave', 'Belgrave'))
    answer = displayed(('Belgrave', 'Belgrave'))
    if mutation == 'estimated':
        answer = answer.replace('2:46 pm', '2:47 pm')
    elif mutation == 'scheduled':
        answer = answer.replace('2:45 pm', '2:44 pm')
    elif mutation == 'platform':
        answer = answer.replace('Platform 9', 'Platform 8')
    elif mutation == 'service':
        answer = answer.replace('Belgrave service', 'Parliament service', 1)
    elif mutation == 'swapped_platforms':
        answer = answer.replace('Platform 9', 'SWAP').replace('Platform 10', 'Platform 9').replace('SWAP', 'Platform 10')
    elif mutation == 'swapped_times':
        answer = answer.replace('2:46 pm', 'SWAP').replace('2:51 pm', '2:46 pm').replace('SWAP', '2:51 pm')
    elif mutation == 'missing':
        answer = answer.split('\n\n**Belgrave service**')[0] + '\n\n' + displayed().split('\n\n', 1)[1]
    elif mutation == 'extra':
        answer += '\n\n**Lilydale service**\n3:00 pm (estimated) | Platform 11\nScheduled 2:59 pm\nConfirmed to stop at Blackburn.'
    elif mutation == 'stale':
        answer = answer.replace('2:46 pm', '2:40 pm')
    else:
        answer = answer.replace('Confirmed to stop at Blackburn', 'Confirmed to stop at Ringwood')
    assert check_answer(spec, answer)['passed'] is False


def test_service_label_must_be_prominent_only_when_the_new_contract_requests_it():
    _, spec = boarding_fixture()
    text = ('From Richmond to Blackburn:\n2:46 pm (estimated); Scheduled 2:45 pm.\n'
            'Platform 9.\nStops at Blackburn.\nPTV service destination: Belgrave.')
    assert check_answer(spec, text)['passed'] is False
    spec.pop('service_label_first')
    assert check_answer(spec, text)['passed'] is True


def test_missing_service_label_is_not_filled_from_passenger_destination_or_other_data():
    _, spec = boarding_fixture((None,))
    answer = displayed((None,))
    assert check_answer(spec, answer)['passed'] is True
    assert check_answer(spec, answer.replace('2:46 pm', 'Blackburn service\n2:46 pm'))['passed'] is False


def test_two_incomplete_train_blocks_are_not_merged_even_with_identical_service_names():
    _, spec = boarding_fixture(('Belgrave', 'Belgrave'))
    text = ('Richmond to Blackburn\nBelgrave service\n2:46 pm (estimated) | Platform 9\n'
            'Confirmed to stop at Blackburn.\nBelgrave service\nScheduled 2:50 pm | Platform 10\nConfirmed to stop at Blackburn.')
    assert len(_records(text, {'Belgrave', 'Blackburn'}, destination_roles=True)) == 2
    assert check_answer(spec, text)['passed'] is False


@pytest.mark.parametrize('format', ['numbered', 'table'])
def test_common_markdown_formats_preserve_service_associations(format):
    _, spec = boarding_fixture(('Belgrave', 'Belgrave'))
    if format == 'numbered':
        text = ('Richmond to Blackburn\n1. Belgrave service\n   2:46 pm (estimated) | Platform 9\n'
                '   Scheduled 2:45 pm. Confirmed to stop at Blackburn.\n'
                '2. Belgrave service\n   2:51 pm (estimated) | Platform 10\n'
                '   Scheduled 2:50 pm. Confirmed to stop at Blackburn.')
    else:
        text = ('Richmond to Blackburn\n| Service | Estimated | Scheduled | Platform | Stop |\n'
                '| --- | --- | --- | --- | --- |\n'
                '| Belgrave service | 2:46 pm | 2:45 pm | 9 | Confirmed to stop at Blackburn |\n'
                '| Belgrave service | 2:51 pm | 2:50 pm | 10 | Confirmed to stop at Blackburn |')
    assert check_answer(spec, text)['passed'] is True


@pytest.mark.parametrize('question,first,second', [
    ('What planned works are coming up on the Lilydale line?', 'Upcoming planned works', 'Current service changes'),
    ('What current disruptions affect the Lilydale line?', 'Current service changes', 'Upcoming planned works'),
    ('Any disruptions on the Lilydale line?', 'Current service changes', 'Upcoming planned works'),
])
def test_question_specific_ordering_policy_and_source_annotations_reach_the_model(question, first, second):
    # Rename synthetic catalogue entries consistently; never edit the fixed source fixture.
    data = json.loads((ROOT / 'tests/fixtures/line_relevance_frankston.json').read_text())
    data = json.loads(json.dumps(data).replace('Lilydale', 'Other Metro').replace('Frankston', 'Lilydale'))
    text = f'Lilydale\n{first}\n{second}\nAdditional information: step-free access restriction; timing and scope as reported.'
    client = CaptureClient([{'tool': 'get_line_disruptions', 'arguments': {'line_name': 'Lilydale'}}, {'answer': text}])
    transport, trace = FixtureTransport(data), AgentTrace()
    state = ConversationState('Richmond', 2, 'Blackburn')
    with transport.reference_time():
        answer = agent.answer_question(question, client=client, model='scripted', conversation=state,
            ptv_config=transport.config, ptv_transport=transport, trace=trace)
    transport.assert_all_used()
    assert answer == text and answer.index(first) < answer.index(second)
    assert client.requests[0]['input'][-1]['content'] == question
    policy = ' '.join(client.requests[0]['instructions'].split())
    for rule in ('For planned-works queries, lead with relevant upcoming/planned works',
                 'For current-disruption queries, lead with active direct-line service changes',
                 'For general disruption queries, lead with active significant direct-line changes',
                 'Within each requested group, use presentation_priority', 'Preserve material accessibility warnings in every query mode'):
        assert rule in policy
    notices = trace.tool_calls[0]['result']['notices']
    assert any(row['temporal_status'] == 'upcoming' and row['status_group'] == 'planned' for row in notices)
    assert any(row['temporal_status'] == 'active' and row['relevance_category'] == 'direct_line' for row in notices)
    assert any(row['explicit_access_warning'] for row in notices)
    assert state.preferences() == {'station_name': 'Richmond', 'departure_limit': 2, 'destination_name': 'Blackburn'}


def test_train_identification_policy_keeps_passenger_destination_and_proof_distinct():
    policy = ' '.join(agent.INSTRUCTIONS.split())
    for text in ('Python-provided service_label verbatim', 'give each its own prominent label, time, platform',
                 "not independent proof of a physical terminus or train headsign", 'do not manufacture a label',
                 'never group distinct trains into one shared label', 'Only returned confirmed matches',
                 "such as 'Belgrave line · Towards city'", "Do not append '-bound' to the supplied label"):
        assert text in policy


@pytest.mark.parametrize('labels', [('Belgrave',), ('Belgrave', 'Lilydale'), ('Belgrave', 'Belgrave')])
def test_saved_bound_labels_remain_recognised_with_strict_factual_associations(labels):
    _, spec = boarding_fixture(labels)
    text = displayed(labels)
    for label in set(labels):
        text = text.replace(f'{label} service', f'{label}-bound service')
    assert check_answer(spec, text)['passed'] is True
    assert check_answer(spec, text.replace('Platform 9', 'Platform 8'))['passed'] is False
    assert check_answer(spec, text.replace('2:46 pm', '2:47 pm'))['passed'] is False
