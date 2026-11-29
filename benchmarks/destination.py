"""Offline-only destination benchmarks; real HTTP and LLM clients have no entry point."""

import argparse
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

import destination_service
from destination_service import get_departures_to_destination
from evals.fixture_transport import FixtureTransport


CASES_PATH = Path(__file__).with_name('destination_cases.json')
BASELINE_PATH = Path(__file__).with_name('destination_baseline_v0_1.json')
SELECTION_BASELINE_PATH = Path(__file__).with_name('destination_baseline_v0_2.json')
RESULTS_DIR = CASES_PATH.parent.parent / 'evals/results/destination_benchmarks'


class ControlledTimer:
    """Virtual elapsed seconds; advances the aware freshness clock too."""
    def __init__(self):
        self.elapsed = 0.0

    def __call__(self):
        return self.elapsed


class TimedFixtureTransport(FixtureTransport):
    def __init__(self, data, timer, seconds_per_pattern=0.25):
        self.timer = timer
        self.seconds_per_pattern = seconds_per_pattern
        self.paths = []
        super().__init__(data)

    def _respond(self, request):
        # Paths only: never retain the signed query or authentication headers.
        self.paths.append(request.url.path)
        self.timer.elapsed += self.seconds_per_pattern if '/pattern/' in request.url.path else 1.0
        return super()._respond(request)


def fixture_for(case, reference):
    """Construct fixed synthetic PTV structures; no production calculations used."""
    def stamp(offset):
        return (reference + timedelta(seconds=offset)).isoformat().replace('+00:00', 'Z') if offset is not None else None

    def response(path, query, body, status=200):
        return {'request': {'method': 'GET', 'path': path, 'query': query},
                'response': {'status_code': status, 'body': body}}

    board = {'departures': [], 'runs': {}, 'routes': {'2101': {'route_id': 2101, 'route_name': 'Synthetic route'}}, 'disruptions': {}}
    patterns = {}
    for position, identity in enumerate(case.get('record_ids', range(case['source_count']))):
        run = f'bench-{identity}'
        times = case.get('time_overrides', {}).get(str(identity), {})
        scheduled = times.get('scheduled', 60 * (identity + 1))
        estimated = times.get('estimated')
        row = {'stop_id': 1162, 'route_id': 2101, 'direction_id': 4101, 'run_ref': run,
               'scheduled_departure_utc': stamp(scheduled), 'estimated_departure_utc': stamp(estimated),
               'platform_number': ('99' if position == case.get('conflict_index') else
                                   case.get('platforms', {}).get(str(identity), '9')), 'disruption_ids': []}
        board['departures'].append(row)
        details = {'run_ref': run, 'route_id': 2101, 'direction_id': 4101, 'route_type': 0,
                   'final_stop_id': 9003, 'destination_name': case.get('run_labels', {}).get(str(identity), 'Unused run label')}
        board['runs'][run] = details
        if scheduled is None or (run, scheduled) in patterns:
            continue
        outcome = case.get('pattern_outcomes', {}).get(str(identity),
            'not_served' if identity < case.get('nonmatching_first', 0) else 'served')
        rows = [{**row, 'departure_sequence': 10, 'estimated_departure_utc': None, 'skipped_stops': []}]
        if outcome != 'not_served':
            rows.append({**row, 'stop_id': 9002, 'departure_sequence': 40,
                         'scheduled_departure_utc': stamp(scheduled + 300), 'estimated_departure_utc': None, 'skipped_stops': []})
        rows.append({**row, 'stop_id': 9003, 'departure_sequence': 90,
                     'scheduled_departure_utc': stamp(scheduled + 600), 'estimated_departure_utc': None, 'skipped_stops': []})
        if outcome == 'incomplete':
            rows[0].pop('departure_sequence')
        body = {'departures': rows, 'runs': {run: details}, 'status': {'health': 1},
                'stops': {str(item['stop_id']): {'stop_id': item['stop_id'], 'stop_name': f"Synthetic {item['stop_id']}",
                                              'route_type': 0} for item in rows}}
        patterns[(run, scheduled)] = response(f'/v3/pattern/run/{run}/route_type/0', {
            'expand': ['1', '3'], 'date_utc': stamp(scheduled).replace('Z', '+00:00'),
            'include_skipped_stops': 'true', 'include_geopath': 'false', 'include_advertised_interchange': 'false'},
            {'message': 'Synthetic pattern failure'} if outcome == 'unavailable' else body,
            503 if outcome == 'unavailable' else 200)
    for position in case.get('missing_run_indices', []):
        board['departures'][position]['run_ref'] = None
    return {'scenario_id': case['case_id'], 'as_of_utc': stamp(0), 'responses': [
        response('/v3/departures/route_type/0/stop/1162', {'max_results': '20', 'expand': ['5', '2', '3']}, board),
        *patterns.values()]}


def summarize(case, result):
    metadata, diagnostics = result.metadata, result.diagnostics
    order = diagnostics.ordering
    oracle_equal = ([row.departure.run_ref for row in result.matches] == case['oracle_expected_runs']
                    if 'oracle_expected_runs' in case else None)
    return {
        'case_id': case['case_id'], 'requested': result.requested_count,
        'returned': [row.departure.run_ref for row in result.matches],
        'received': diagnostics.departure_records_received, 'eligible': diagnostics.eligible_candidates,
        'unique': diagnostics.unique_candidate_identities, 'duplicates': diagnostics.duplicate_records,
        'conflicts': diagnostics.conflicting_records, 'unidentified': diagnostics.unidentified_candidates,
        'invalid_source': diagnostics.invalid_source_candidates, 'past_excluded': metadata.past_excluded,
        'duplicates_excluded': metadata.duplicates_excluded, 'confirmed_matches': metadata.confirmed_matches,
        'non_matches': metadata.confirmed_non_matches, 'unknown_count': metadata.unknown_verifications,
        'unknown_by_reason': diagnostics.unknown_by_reason, 'pattern_requests': metadata.pattern_requests,
        'patterns_fetched': metadata.patterns_fetched, 'cache_hits': metadata.pattern_cache_hits,
        'budget_skips': metadata.pattern_budget_skips, 'window_excluded': diagnostics.candidate_window_excluded,
        'cutoff_utc': order.model_dump(mode='json')['cutoff_utc'], 'earlier': order.earlier, 'tied': order.tied,
        'later': order.later, 'untimed': order.untimed, 'timed_without_cutoff': order.timed_without_cutoff,
        'relevant_unknowns': order.relevant_unknowns, 'fulfilled': order.requested_count_fulfilled,
        'prefix_resolved': order.prefix_resolved_within_window,
        'status': result.status, 'partial': result.status == 'partial',
        'candidate_limit_reached': metadata.candidate_limit_reached,
        'pattern_limit_reached': metadata.pattern_request_limit_reached,
        'elapsed_seconds': diagnostics.timings.total_seconds,
        'stage_timings': diagnostics.timings.model_dump(),
        'patterns_verified': metadata.patterns_verified,
        'intentionally_unchecked': metadata.intentionally_unchecked,
        'matches_lost': metadata.matches_lost_to_freshness, 'freshness_restarts': metadata.freshness_restarts,
        'ordering_confidence': metadata.ordering_confidence, 'source_coverage': metadata.source_coverage,
        'returned_services': [{'run_ref': row.departure.run_ref, 'destination_name': row.departure.destination_name,
                               'platform_number': row.departure.platform_number,
                               'scheduled_departure_utc': row.departure.scheduled_departure_utc.isoformat(),
                               'estimated_departure_utc': row.departure.estimated_departure_utc.isoformat()
                                  if row.departure.estimated_departure_utc else None,
                               'disruption_ids': row.departure.disruption_ids} for row in result.matches],
        'coverage_scope': order.ordering_scope, 'global_ordering_established': order.global_ordering_established,
        'outside_unknown_by_reason': diagnostics.outside_selection_unknown_by_reason,
        'outside_unknown_count': metadata.outside_selection_unknowns,
        'selected': diagnostics.preselection.selected_candidates if diagnostics.preselection else None,
        'preselection': diagnostics.preselection.model_dump(mode='json') if diagnostics.preselection else None,
        'oracle_identity_match': oracle_equal,
        'earliest_correct': oracle_equal if result.matches and order.prefix_resolved_within_window else None,
    }


def run_case(case, defaults, reference, *, legacy=False):
    timer = ControlledTimer()
    transport = TimedFixtureTransport(fixture_for(case, reference), timer, case.get('seconds_per_pattern', 0.25))
    clock_calls = 0

    def clock():
        nonlocal clock_calls
        clock_calls += 1
        timer.elapsed += case.get('clock_advances', {}).get(str(clock_calls), 0)
        return reference + timedelta(seconds=timer.elapsed)

    ordinary_board = destination_service.get_departures_with_disruptions

    def legacy_board(*args, **kwargs):
        kwargs.pop('record_selector', None)
        return ordinary_board(*args, **kwargs)

    # Offline-only, scoped reproduction of the previous shared-client slice.
    # Both modes use the same HTTP fixtures, verifier, prefix loop and budgets.
    with patch.object(destination_service, 'get_departures_with_disruptions', legacy_board) if legacy else nullcontext():
        result = get_departures_to_destination(1162, 9002, limit=case['requested'], candidate_limit=20,
            max_pattern_requests=10, config=transport.config, transport=transport,
            clock=clock, timer=timer)
    record = summarize(case, result)
    if legacy:
        baseline = json.loads(SELECTION_BASELINE_PATH.read_text(encoding='utf-8'))
        previous = next((row for row in baseline['cases'] if row['case_id'] == case['case_id']), None)
        expected = ({**baseline['expected_defaults'], **previous['expected']} if previous else case['legacy_expected'])
    else:
        expected = {**deepcopy(defaults), **deepcopy(case['expected'])}
    record['expected'] = expected
    record['failed_checks'] = [key for key, value in expected.items() if record.get(key) != value]
    record['passed'] = not record['failed_checks']
    record['fixture_misses'] = transport.miss_count
    record['fixture_match_counts'] = list(transport.match_counts)
    record['pattern_order'] = [path.split('/run/')[1].split('/')[0] for path in transport.paths if '/pattern/' in path]
    record['passenger_warning'] = passenger_warning(result)
    return record


def passenger_warning(result):
    from departure_presentation import passenger_search_description
    return passenger_search_description(unknown_count=result.metadata.unknown_verifications + result.metadata.outside_selection_unknowns,
        limit_reached=result.metadata.search_limit_reached, returned_count=len(result.matches),
        requested_count=result.requested_count, ordering=result.diagnostics.ordering,
        source_coverage=result.metadata.source_coverage)


def run_suite(*, case_id=None, results_dir=RESULTS_DIR):
    data = json.loads(CASES_PATH.read_text(encoding='utf-8'))
    cases = [case for case in data['cases'] if case_id is None or case['case_id'] == case_id]
    if not cases:
        raise ValueError('Unknown destination benchmark case')
    reference = datetime.fromisoformat(data['reference_time_utc'])
    results = []
    for case in cases:
        current = run_case(case, data['expected_defaults'], reference)
        current['previous_selection'] = run_case(case, data['expected_defaults'], reference, legacy=True)
        results.append(current)
    baseline = json.loads(BASELINE_PATH.read_text(encoding='utf-8'))
    previous = {case['case_id']: {**baseline['expected_defaults'], **case['expected']}
                for case in baseline['cases']}
    for result in results:
        old = previous.get(result['case_id'])
        result['baseline'] = old
        result['comparison'] = ({'pattern_requests_saved': old['pattern_requests'] - result['pattern_requests'],
            'virtual_seconds_saved': old['elapsed_seconds'] - result['elapsed_seconds'],
            'same_selected_identities': old['returned'] == result['returned']} if old else None)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '_' + uuid4().hex[:12]
    directory = Path(results_dir) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    summary = {'schema_version': 1, 'run_id': run_id, 'mode': 'offline-synthetic-controlled-time',
               'dataset_version': data['dataset_version'], 'dataset_sha256': sha256(CASES_PATH.read_bytes()).hexdigest(),
               'baseline_version': baseline['dataset_version'], 'baseline_sha256': sha256(BASELINE_PATH.read_bytes()).hexdigest(),
               'cases_attempted': len(results), 'cases_passed': sum(row['passed'] for row in results),
               'fixture_misses': sum(row['fixture_misses'] for row in results), 'results': results,
               'selection_baseline_version': '0.2.0',
               'selection_baseline_sha256': sha256(SELECTION_BASELINE_PATH.read_bytes()).hexdigest(),
               'previous_selection_cases_passed': sum(row['previous_selection']['passed'] for row in results),
               'scope': 'Independent synthetic expectations and virtual latency; no live-network or real-LLM quality measurement.'}
    compared = [row for row in results if row['baseline'] is not None]
    summary['comparison'] = {
        'cases_compared': len(compared),
        'baseline_pattern_requests': sum(row['baseline']['pattern_requests'] for row in compared),
        'current_pattern_requests': sum(row['pattern_requests'] for row in compared),
        'pattern_requests_saved': sum(row['comparison']['pattern_requests_saved'] for row in compared),
        'baseline_virtual_seconds': sum(row['baseline']['elapsed_seconds'] for row in compared),
        'current_virtual_seconds': sum(row['elapsed_seconds'] for row in compared),
        'same_selected_identities': sum(row['comparison']['same_selected_identities'] for row in compared)}
    (directory / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    return summary, directory


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--all', action='store_true', help='Run all cases (the default).')
    selection.add_argument('--case', help='Run one case ID.')
    parser.add_argument('--results-dir', type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)
    summary, directory = run_suite(case_id=args.case, results_dir=args.results_dir)
    for row in summary['results']:
        print(f"{row['case_id']}: returned={len(row['returned'])}/{row['requested']} "
              f"unknown_selected={row['unknown_count']} unknown_outside={row['outside_unknown_count']} "
              f"patterns={row['pattern_requests']} cache={row['cache_hits']} elapsed={row['elapsed_seconds']:g}s "
              f"partial={row['partial']} checks={'pass' if row['passed'] else row['failed_checks']}")
    print(f"Passed: {summary['cases_passed']}/{summary['cases_attempted']}; fixture misses: {summary['fixture_misses']}")
    print(f"Previous-selection checks: {summary['previous_selection_cases_passed']}/{summary['cases_attempted']}")
    print('Results: ' + str(directory / 'summary.json'))
    return 0 if summary['cases_passed'] == summary['previous_selection_cases_passed'] == summary['cases_attempted'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
