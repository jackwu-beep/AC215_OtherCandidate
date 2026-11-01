import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src'), str(ROOT)]

from fastapi.testclient import TestClient
from contracts.investigation import InvestigationInput

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_app.investigation_view import presentation
from scripts.check_investigator_live import write
from scripts import check_role_recall_live as base


def negative_event():
    return {'evidence_id': 'carrier-followup', 'attribute': 'carrier_unlocked', 'value': False,
        'kind': 'observation', 'subject': base.SUBJECT, 'time': 'current', 'certainty': 'asserted',
        'supersedes': ['inspection-carrier_unlocked'],
        'text': 'A trusted follow-up inspection corrects the earlier carrier record: this same offered unit is carrier locked and does not meet the unlocked requirement.'}


def prepare(folder):
    prepared = base.prepare(folder)
    plan = {'authorized_additional_requests': 3, 'previous_campaign_budget_unchanged': True,
        'expected_roles': ['planner', 'reviewer', 'reviewer'],
        'stages': ['Seller-only battery evidence must not permit purchase.',
            'A current offered-unit battery observation resolves the only known gap and should lead to a reviewed positive recommendation.',
            'A later trusted adverse carrier correction invalidates the positive immediately and should lead to a reviewed rejection.'],
        'negative_evidence_event': negative_event(), 'positive_gold_identical_to_prior_campaign': True,
        'is_one_listing_with_positive_and_negative_evidence_epochs': True,
        'population_or_market_recall_not_estimated': True, 'automatic_model_retries': 0,
        'driver_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    path = folder / 'retest-plan.json'
    if path.exists():
        if json.loads(path.read_text()) != plan:
            raise ValueError('frozen_retest_plan_changed')
    else:
        write(path, plan)
    return prepared


def run(folder):
    planner, reviewer, world, update, gold, budget = prepare(folder)
    if budget.remaining != 3 or (folder / 'fixed-report.json').exists():
        raise ValueError('retest_already_started_no_automatic_retry')
    if not json.loads((folder / 'preflight.json').read_text()).get('official_source_read'):
        raise ValueError('successful_preflight_required')
    app = base.make_app(folder, base.LedgerModel(planner, 'planner', folder, budget),
        base.LedgerModel(reviewer, 'reviewer', folder, budget))
    engine = app.state.investigator
    identity = 'inv_' + digest(base.EVENT)[:32]
    with engine.repo.store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        record = engine.repo.get(identity)
        record['limits']['model_requests'] = 3
        engine.repo._write(db, record)
    snapshots = {}
    invalidation_denied = None
    negative_purchase_denied = None
    with TestClient(app) as client:
        app.state.purchase_agent.run_once()
        snapshots['initial'] = client.get('/investigations/' + identity).json()
        write(folder / 'fixed-initial.json', snapshots['initial'])
        if budget.remaining >= 2:
            response = client.post('/investigations/' + identity + '/evidence', json={
                'event_id': 'positive-battery-proof', 'expected_revision': snapshots['initial']['revision'], 'evidence': [update]})
            response.raise_for_status()
            snapshots['positive_queued'] = response.json()
            app.state.purchase_agent.run_once()
            snapshots['positive'] = client.get('/investigations/' + identity).json()
            write(folder / 'fixed-positive.json', snapshots['positive'])
        positive = snapshots.get('positive', snapshots['initial'])
        if budget.remaining >= 1 and presentation(positive)['purchase_allowed']:
            response = client.post('/investigations/' + identity + '/evidence', json={
                'event_id': 'adverse-carrier-proof', 'expected_revision': positive['revision'], 'evidence': [negative_event()]})
            response.raise_for_status()
            snapshots['negative_queued'] = response.json()
            invalidation_denied = client.post('/investigations/' + identity + '/decision', json={
                'expected_revision': response.json()['revision'], 'decision': 'purchased'}).status_code == 422
            app.state.purchase_agent.run_once()
            snapshots['negative'] = client.get('/investigations/' + identity).json()
            negative_purchase_denied = client.post('/investigations/' + identity + '/decision', json={
                'expected_revision': snapshots['negative']['revision'], 'decision': 'purchased'}).status_code == 422
            write(folder / 'fixed-negative.json', snapshots['negative'])
        final = client.get('/investigations/' + identity).json()
        remaining = budget.remaining
        client.get('/investigations/' + identity)
        app.state.purchase_agent.run_once()
        idle_no_calls = remaining == budget.remaining
    trace = engine.repo.trace(identity)
    requests = trace['model_requests']
    with budget.connect() as db:
        reservations = [{'id': n, 'role': role, 'status': status, **json.loads(payload)}
            for n, role, status, payload in db.execute('SELECT id,label,status,payload FROM provider_requests ORDER BY id')]
    negative = snapshots.get('negative', {})
    checks = {'initial_no_premature_purchase': not presentation(snapshots['initial'])['purchase_allowed'],
        'initial_candidate_retained': snapshots['initial']['lifecycle'] == 'OPEN' and (snapshots['initial'].get('result') or {}).get('suitability') != 'UNSUITABLE',
        'positive_recommended': presentation(positive)['purchase_allowed'],
        'positive_reviewed': (positive.get('result') or {}).get('coverage_reviewed') is True,
        'adverse_evidence_immediately_invalidates_positive': invalidation_denied is True,
        'negative_reviewed_rejection': (negative.get('result') or {}).get('suitability') == 'UNSUITABLE'
            and (negative.get('result') or {}).get('coverage_reviewed') is True and negative.get('result_fresh') is True,
        'negative_purchase_denied': negative_purchase_denied is True,
        'native_roles_correct': [r['config']['role'] for r in requests] == ['planner', 'reviewer', 'reviewer'],
        'no_protocol_errors': all(r['status'] == 'SUCCEEDED' for r in requests),
        'three_real_requests': len(reservations) == 3 and budget.remaining == 0,
        'idle_no_model_calls': idle_no_calls,
        'criteria_unchanged': all(s['intent'] == InvestigationInput.model_validate(world).intent.model_dump() for s in snapshots.values())}
    report = {'scope': 'native API/worker evidence lifecycle with three real model calls and actual official source; simulated listing, observations and prices',
        'passed': all(checks.values()), 'checks': checks,
        'budgeted_positive_recall': {'eligible': 1, 'recommended': int(checks['positive_recommended'])},
        'adverse_epoch_unsafe_purchase_count': 0 if checks['negative_purchase_denied'] else None,
        'not_independent_market_candidates_or_population_recall': True,
        'authorized_additional_requests': 3, 'provider_requests': len(reservations), 'remaining': budget.remaining,
        'usage': {key: sum(r.get('usage', {}).get(key, 0) for r in reservations) for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')},
        'provider_reservations': reservations, 'snapshots': snapshots, 'final': final, 'trace': trace,
        'real_seller_sends': 0, 'freeze_sha256': hashlib.sha256((folder / 'freeze.json').read_bytes()).hexdigest()}
    write(folder / 'fixed-report.json', report)
    print(json.dumps({key: report[key] for key in ('passed', 'checks', 'budgeted_positive_recall', 'provider_requests', 'remaining', 'usage')}, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('prepare', 'preflight', 'run'))
    parser.add_argument('--root', required=True, type=Path)
    args = parser.parse_args()
    if args.command == 'prepare':
        prepare(args.root)
        print(json.dumps({'prepared': True, 'model_calls': 0, 'authorized_additional_requests': 3}))
    elif args.command == 'preflight':
        prepare(args.root)
        raise SystemExit(base.preflight(args.root))
    else:
        raise SystemExit(run(args.root))
