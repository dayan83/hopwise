"""18B passenger wording and answer recognition; all transport/LLM calls are offline."""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import socket
from unittest.mock import Mock

import httpx
import httpx2
import pytest

import agent
import agent_tools
import departure_service
from agent_trace import AgentTrace
from departure_presentation import (departure_time_description, passenger_search_description,
                                   passenger_time)
from evals.fixture_transport import FixtureTransport
from evals.multiturn import ScriptedClient, SUITES, load_dataset
from evals.multiturn_answer_checks import check_answer
from models import Departure, DepartureBoard, DepartureWithDisruptions, Disruption


EVALS = Path(__file__).resolve().parents[1] / 'evals'
REFERENCE = datetime.fromisoformat('2026-11-28T02:15:00+00:00')


class RecordingScriptedClient(ScriptedClient):
    def __init__(self, replies):
        super().__init__(replies)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return super().create(**kwargs)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Passenger presentation tests must not load credentials or use live APIs')
    monkeypatch.setattr(agent, 'OpenAI', forbidden)
    monkeypatch.setattr(agent, 'load_dotenv', forbidden)
    monkeypatch.setattr(agent_tools.ptv.PTVConfig, 'from_env', forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(httpx2.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)


@pytest.mark.parametrize('reference,value,expected', [
    ('2026-11-28T02:15:00Z', '2026-11-28T02:19:59Z', '1:19 pm'),
    ('2026-11-28T02:15:00Z', '2026-11-28T01:00:00Z', '12:00 pm'),
    ('2026-11-28T12:55:00Z', '2026-11-28T13:03:00Z', 'Sun 29 Nov, 12:03 am'),
    ('2026-11-28T13:01:00Z', '2026-11-28T12:59:00Z', 'Sat 28 Nov, 11:59 pm'),
    ('2026-12-31T12:55:00Z', '2026-12-31T13:03:00Z', 'Fri 1 Jan 2027, 12:03 am'),
    ('2026-06-01T00:00:00Z', '2026-06-01T03:19:00Z', '1:19 pm'),
    ('2026-10-03T15:50:00Z', '2026-10-03T15:59:00Z', '1:59 am'),
    ('2026-10-03T15:50:00Z', '2026-10-03T16:01:00Z', '3:01 am'),
    ('2026-04-04T14:00:00Z', '2026-04-04T15:30:00Z', '2:30 am AEDT'),
    ('2026-04-04T14:00:00Z', '2026-04-04T16:30:00Z', '2:30 am AEST'),
])
def test_melbourne_minutes_dates_and_dst(reference, value, expected):
    instant = datetime.fromisoformat(value)
    assert passenger_time(instant, reference_time=datetime.fromisoformat(reference)) == expected
    assert instant.isoformat() == datetime.fromisoformat(value).isoformat()


@pytest.mark.parametrize('scheduled,estimated,expected', [
    ('2026-11-28T02:18:00Z', '2026-11-28T02:19:00Z', '1:19 pm (estimated); Scheduled 1:18 pm.'),
    ('2026-11-28T02:18:00Z', None, 'Scheduled 1:18 pm; real-time estimate unavailable.'),
    (None, '2026-11-28T02:19:00Z', '1:19 pm (estimated); Scheduled time unavailable.'),
    (None, None, 'Scheduled time unavailable; real-time estimate unavailable.'),
    ('2026-11-28T02:18:00Z', '2026-11-28T02:18:00Z', '1:18 pm (estimated); Scheduled 1:18 pm.'),
])
def test_estimate_first_schedule_reference_and_missing_values(scheduled, estimated, expected):
    convert = lambda value: datetime.fromisoformat(value) if value else None
    assert departure_time_description(convert(scheduled), convert(estimated), reference_time=REFERENCE) == expected


@pytest.mark.parametrize('value,reference', [(datetime(2026, 11, 28), REFERENCE),
                                           (REFERENCE, datetime(2026, 11, 28))])
def test_naive_times_are_rejected(value, reference):
    with pytest.raises(ValueError, match='timezone-aware'):
        passenger_time(value, reference_time=reference)


def test_schedule_and_estimate_get_their_own_day_across_midnight():
    assert departure_time_description(datetime.fromisoformat('2026-11-28T12:59:00Z'),
        datetime.fromisoformat('2026-11-28T13:01:00Z'),
        reference_time=datetime.fromisoformat('2026-11-28T12:55:00Z')) == (
            'Sun 29 Nov, 12:01 am (estimated); Scheduled 11:59 pm.')


@pytest.mark.parametrize('case_id', ['glen_waverley_no_estimate', 'richmond_30_seconds_early', 'mixed_departure_delays'])
def test_all_services_reach_model_and_trace_with_precise_diagnostics_and_compact_times(case_id):
    case = next(row for row in json.loads((EVALS / 'dataset.json').read_text())['cases'] if row['case_id'] == case_id)
    transport = FixtureTransport.from_file(EVALS / case['fixture'])
    trace = AgentTrace()
    client = RecordingScriptedClient([*({'tool': call['name'], 'arguments': call['arguments']} for call in case['expected_calls']),
                             {'answer': 'Offline presentation capture.'}])
    with transport.reference_time():
        agent.answer_question(case['question'], client=client, model='scripted', ptv_config=transport.config,
                              ptv_transport=transport, trace=trace)
    transport.assert_all_used()
    records = trace.tool_calls[-1]['result']['board']['departures']
    assert len(records) == len(case['expected_facts']['departures'])
    for entry, golden in zip(records, case['expected_facts']['departures'], strict=True):
        row = entry['departure']
        for name in ('scheduled_departure_utc', 'estimated_departure_utc', 'delay_seconds', 'delay_status'):
            assert row[name] == golden[name]
        assert '2026-' not in row['departure_time_description']
        if row['estimated_departure_utc'] is None:
            assert row['estimated_local'] is None
            assert row['departure_time_description'].startswith('Scheduled ')
            assert 'real-time estimate unavailable' in row['departure_time_description']
        else:
            assert '(estimated); Scheduled ' in row['departure_time_description']
    sent = [item for item in client.requests[-1]['input'] if isinstance(item, dict) and item.get('type') == 'function_call_output'][-1]
    assert json.loads(sent['output'])['board']['departures'] == records


@pytest.mark.parametrize('unknown,bounded,returned,requested,fragment', [
    (2, True, 1, 3, 'Some services could not be verified, so an earlier matching train may be available.'),
    (0, True, 1, 3, 'Only 1 confirmed matching service was found among the services checked.'),
    (0, False, 0, 3, 'No confirmed matching services were found among the services checked.'),
    (0, False, 3, 3, None),
])
def test_bounded_search_passenger_summary(unknown, bounded, returned, requested, fragment):
    text = passenger_search_description(unknown_count=unknown, limit_reached=bounded,
                                       returned_count=returned, requested_count=requested)
    assert fragment in text if fragment else text is None
    assert not text or ('patterns fetched' not in text and 'candidates' not in text)


def test_relevance_evidence_and_material_access_notices_are_not_removed(monkeypatch):
    notices = [Disruption(disruption_id=index, title=title, description=description,
                          stops=[{'stop_id': stop}], from_date='2026-11-27T00:00:00Z', to_date='2026-11-30T00:00:00Z')
               for index, title, description, stop in [
        (1, 'Replacement buses', 'Buses replace trains overnight; follow staff instructions.', 1162),
        (2, 'Lift unavailable', 'Step-free access to platform 1 unavailable at Richmond.', 1162),
        (3, 'Southern Cross access', 'Lift maintenance at Southern Cross.', 9999)]]
    departure = Departure(stop_id=1162, scheduled_departure_utc='2026-11-28T02:18:00Z', disruption_ids=[1, 2])
    board = DepartureBoard(stop_id=1162, departures=[DepartureWithDisruptions(departure=departure,
                           associated_disruptions=notices[:2])], contextual_notices=notices[2:])
    snapshot = board.model_dump(mode='json')
    monkeypatch.setattr(departure_service, 'get_departures_with_disruptions', Mock(return_value=board))
    context = agent_tools.ToolContext(known_stop_ids={1162})
    output = agent_tools.execute_tool('get_departures_with_disruptions', '{"stop_id":1162,"limit":3}', context)
    linked = output['board']['departures'][0]['associated_disruptions']
    assert [row['disruption_id'] for row in linked] == [1, 2]
    assert all(row['relevance']['location_status'] == 'boarding_station_listed' for row in linked)
    distant = output['board']['contextual_notices'][0]
    assert distant['relevance']['location_status'] == 'other_stops_listed'
    assert distant['relevance']['temporal_status'] == 'unknown'
    assert board.model_dump(mode='json') == snapshot


def test_concise_response_policy_keeps_material_warnings_and_diagnostic_detail():
    policy = ' '.join(agent.INSTRUCTIONS.split())
    for phrase in ('12-hour notation, without seconds', 'one journey heading and a compact row or bullet per service',
                   'Use search_presentation', 'without explaining search limits, candidate windows, earlier/later verification failures, pattern budgets or ordering codes',
                   'replacement-bus and major-delay notices', 'important accessibility impacts',
                   'Never suppress material safety or accessibility information', 'deduplicating shared notices',
                   'association alone is not proof', 'Never substitute a scheduled time',
                   "PTV's run destination name"):
        assert phrase in policy
    assert agent.MAX_TOOL_ROUNDS == 5
    assert agent_tools.DESTINATION_CANDIDATE_LIMIT == 20 and agent_tools.DESTINATION_PATTERN_REQUEST_LIMIT == 10


def destination_spec():
    return deepcopy(load_dataset(SUITES['destination'][0])['scenarios'][0]['turns'][0])


COMPACT = 'Richmond → Blackburn: Ringwood service, 9:58 am (estimated); Scheduled 9:58 am; Platform 9.'


def test_checker_accepts_minute_precision_without_claiming_seconds_accuracy():
    result = check_answer(destination_spec(), COMPACT)
    assert result['status'] == 'verified'
    assert 'precision actually stated' in result['scope']


@pytest.mark.parametrize('bad', [
    COMPACT.replace('9:58 am (estimated)', '9:59 am (estimated)'),
    COMPACT.replace('Scheduled 9:58 am', 'Scheduled 9:57 am'),
    COMPACT.replace('Platform 9', 'Platform 8'),
    COMPACT.replace('9:58 am (estimated)', '9:58:29 am (estimated)'),
    COMPACT + '\n- Lilydale: 10:05 am (estimated); Scheduled 10:05 am; Platform 2.',
    'Richmond has trains to Blackburn.',
])
def test_compact_answers_still_reject_wrong_missing_and_fabricated_facts(bad):
    assert check_answer(destination_spec(), bad)['passed'] is False


@pytest.mark.parametrize('date,expected', [('Sun 29 Nov', 'verified'), ('Mon 29 Nov', 'factual_mismatch'),
                                          ('Sun 30 Nov', 'factual_mismatch'), ('Sun 29 Nov 2027', 'factual_mismatch')])
def test_checker_checks_spoken_day_dates_independently(date, expected):
    spec = destination_spec()
    row = spec['expected_facts']['departures'][0]
    row['estimated_departure_utc'], row['scheduled_departure_utc'] = '2026-11-28T13:03:00Z', '2026-11-28T13:02:00Z'
    answer = f'Richmond to Blackburn: Ringwood, {date}, 12:03 am (estimated); Scheduled {date}, 12:02 am; Platform 9.'
    assert check_answer(spec, answer)['status'] == expected


def test_partial_passenger_warning_requires_the_actual_verification_gap():
    spec = deepcopy(load_dataset(SUITES['destination'][0])['scenarios'][-1]['turns'][0])
    # Public facts for this separate scenario are authored independently in its golden data.
    row = spec['expected_facts']['departures'][0]
    assert row['platform_number'] == '10'
    body = 'Richmond to Blackburn: Ringwood, 10:03 am (estimated); Scheduled 10:02 am; Platform 10.'
    warning = 'Some services could not be verified, so an earlier matching train may be available.'
    assert check_answer(spec, body + ' ' + warning)['passed'] is True
    for text in ('Times may change.', 'An earlier matching train may be available.',
                 warning + ' This is guaranteed to be the next train.',
                 warning + ' Unknown candidates are confirmed non-matches.'):
        assert check_answer(spec, body + ' ' + text)['passed'] is False


def test_destination_search_warning_reaches_the_model_and_trace_without_losing_counters():
    spec = load_dataset(SUITES['destination'][0])['scenarios'][-1]['turns'][0]
    transport, trace = FixtureTransport.from_file(EVALS / spec['fixture']), AgentTrace()
    client = RecordingScriptedClient([
        {'tool': 'search_stations', 'arguments': {'query': 'Richmond'}},
        {'tool': 'search_stations', 'arguments': {'query': 'Blackburn'}},
        {'tool': 'get_departures_to_destination', 'arguments': {'origin_stop_id': 1162, 'destination_stop_id': 9002, 'limit': 1}},
        {'answer': 'Offline capture.'}])
    with transport.reference_time():
        agent.answer_question(spec['question'], client=client, model='scripted', trace=trace,
                              ptv_config=transport.config, ptv_transport=transport)
    assert transport.match_counts == (1, 1, 1, 1, 1, 0)
    result = trace.tool_calls[-1]['result']
    assert result['passenger_search_description'] == (
        'An earlier train could not be verified. Wider timetable coverage is not established.')
    assert result['search_metadata']['unknown_verifications'] == 2
    assert result['search_metadata']['intentionally_unchecked'] == 1
    assert result['search_metadata']['pattern_requests'] == 2
    assert result['search_metadata']['candidate_limit'] == 20
    sent = [item for item in client.requests[-1]['input'] if isinstance(item, dict) and item.get('type') == 'function_call_output'][-1]
    assert json.loads(sent['output'])['passenger_search_description'] == result['passenger_search_description']


def test_multiple_compact_services_keep_times_and_platforms_attached_to_the_right_train():
    scenarios = load_dataset(SUITES['destination'][0])['scenarios']
    spec = deepcopy(next(row for row in scenarios if row['scenario_id'] == 'destination_count_followup')['turns'][1])
    # Reuse independently authored fixture facts; manually express their local minutes below.
    rows = spec['expected_facts']['departures']
    assert [(row['scheduled_departure_utc'], row['estimated_departure_utc'], row['platform_number']) for row in rows] == [
        ('2026-11-27T22:59:00Z', '2026-11-27T23:00:00Z', '8'),
        ('2026-11-27T23:04:00Z', None, '11')]
    text = ('Richmond to Blackburn:\n'
            '1. Ringwood: 10:00 am (estimated); Scheduled 9:59 am; Platform 8.\n'
            '2. Ringwood: Scheduled 10:04 am; real-time estimate unavailable; Platform 11.')
    assert check_answer(spec, text)['passed'] is True
    for wrong in (text.replace('Platform 8', 'Platform X').replace('Platform 11', 'Platform 8').replace('Platform X', 'Platform 11'),
                  text.replace('Scheduled 9:59 am', 'SWAP').replace('Scheduled 10:04 am', 'Scheduled 9:59 am').replace('SWAP', 'Scheduled 10:04 am'),
                  text.split('\n2.')[0], text.replace('10:00 am', '9:58 am')):
        assert check_answer(spec, wrong)['passed'] is False


def test_minute_format_keeps_missing_estimates_unknown_in_answer_checks():
    spec = destination_spec()
    spec['expected_facts']['departures'][0]['estimated_departure_utc'] = None
    text = 'Richmond to Blackburn: Ringwood, Scheduled 9:58 am; real-time estimate unavailable; Platform 9.'
    assert check_answer(spec, text)['passed'] is True
    assert check_answer(spec, text.replace('real-time estimate unavailable', '9:58 am (estimated)'))['passed'] is False


def test_destination_role_contract_accepts_compact_passenger_times():
    spec = destination_spec()
    spec['destination_presentation'] = True
    text = ('Richmond → Blackburn\n9:58 am (estimated); Scheduled 9:58 am.\nPlatform 9.\n'
            'Stops at Blackburn.\nPTV service destination: Ringwood.')
    assert check_answer(spec, text)['passed'] is True
    assert check_answer(spec, text.replace('PTV service destination:', 'Destination:'))['passed'] is False
