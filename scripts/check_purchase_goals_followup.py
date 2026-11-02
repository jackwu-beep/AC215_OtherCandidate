import argparse
import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src'), str(ROOT)]

from fastapi.testclient import TestClient

from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.llm import ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_investigator_live import write
from scripts.check_purchase_goals_live import LedgerModel
from test.test_purchase_goal_worker import MarketFixture


def run(folder):
    prior = json.loads((folder / 'report.json').read_text())
    original = json.loads((folder / 'freeze.json').read_text())
    budget = ProviderBudget(folder / 'provider-budget.sqlite3', limit=5)
    output = folder / 'post-fix-followup'
    if not prior['passed'] or budget.remaining != 1 or output.exists():
        raise ValueError('one_remaining_request_and_unstarted_followup_required')
    configs = {role: replace(ModelSettings.from_env(role), max_output_tokens=8192 if role != 'reviewer' else 4096,
        timeout=90) for role in ('goal', 'planner', 'reviewer')}
    if {r: c.execution_config() for r, c in configs.items()} != original['roles']:
        raise ValueError('live_model_configuration_changed')
    files = [Path(__file__), ROOT / 'scripts/check_purchase_goals_live.py',
        *sorted((ROOT / 'services/api/src/inspectbeforebuy_api').rglob('*.py'))]
    freeze = {'scope': 'final task-key fix plus native evidence-update review, followed by zero-budget adverse-evidence fencing',
        'shared_original_budget': str(folder / 'provider-budget.sqlite3'), 'remaining_requests': 1,
        'source_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'new_positive_battery': 93, 'subsequent_adverse_battery': 87, 'gold_frozen_before_followup': True}
    write(output / 'freeze.json', freeze)
    market = MarketFixture()
    market.items = {c['item_id']: copy.deepcopy(c['snapshot']) for c in prior['final']['candidates']}
    models = {role: LedgerModel(config, role, folder, budget) for role, config in configs.items()}
    store = Store(folder / 'runtime')
    sources = FixtureSources([])
    sources.capabilities = lambda: {'read_source': True, 'search_web': False, 'search_knowledge': False,
        'search_community': False, 'preloaded_official_source': True}
    worker = GoalWorker(store, goal_model=models['goal'], planner_model=models['planner'],
        reviewer_model=models['reviewer'], market=market, sources=sources)
    app = create_goal_app(store, authenticate=lambda request: 'live-acceptance-alice', worker_factory=lambda: worker)
    identity = prior['final']['goal_id']
    candidate = next(c for c in prior['final']['candidates'] if c['item_id'] == original['gold']['recommended_item'])
    with TestClient(app) as client:
        def current():
            response = client.get('/v1/goals/' + identity)
            response.raise_for_status()
            return response.json()
        before = current()
        for action in ('pause', 'resume'):
            response = client.post('/v1/goals/' + identity + '/actions', json={
                'event_id': 'final-' + action, 'expected_revision': current()['revision'], 'action': action})
            response.raise_for_status()
        for _ in range(30):
            if not worker.run_once():
                break
        resumed = current()
        checks = {'resume_restores_recommendation': resumed['recommendations'] == before['recommendations'],
            'resume_uses_saved_model_receipts': budget.remaining == 1}
        def update(value, event, supersedes):
            response = client.post('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/evidence', json={
                'event_id': event, 'expected_revision': current()['revision'], 'evidence': [{'evidence_id': event,
                    'attribute': 'battery_health_pct', 'value': value, 'kind': 'observation',
                    'text': 'A new independent inspection of the same offered unit Battery Health screen shows Maximum Capacity ' + str(value) + '%.',
                    'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted', 'supersedes': supersedes}]})
            response.raise_for_status()
            return response.json()
        updated = update(93, 'fresh-positive-inspection', ['battery-observed'])
        checks['new_evidence_immediately_revokes_old_recommendation'] = candidate['candidate_id'] not in updated['recommendations']
        for _ in range(20):
            if not worker.run_once():
                break
        reviewed = current()
        checks['updated_positive_recommended_after_review'] = candidate['candidate_id'] in reviewed['recommendations']
        checks['exactly_one_additional_request'] = budget.remaining == 0
        adverse = update(87, 'fresh-adverse-inspection', ['fresh-positive-inspection'])
        checks['adverse_evidence_immediately_revokes'] = candidate['candidate_id'] not in adverse['recommendations']
        for _ in range(20):
            if not worker.run_once():
                break
        final = current()
        checks['adverse_never_recommended_at_exhausted_budget'] = candidate['candidate_id'] not in final['recommendations']
        checks['criteria_unchanged'] = final['requirements'] == before['requirements']
        with budget.connect() as db:
            count = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
        checks['no_sixth_request'] = count == 5
        trace = client.get('/v1/goals/' + identity + '/trace').json()
    report = {'passed': all(checks.values()), 'checks': checks, 'provider_requests_total': count, 'remaining': budget.remaining,
        'scope': freeze['scope'], 'resumed': resumed, 'reviewed': reviewed, 'final': final, 'trace': trace, 'real_seller_sends': 0}
    write(output / 'report.json', report)
    print(json.dumps({k: report[k] for k in ('passed', 'checks', 'provider_requests_total', 'remaining', 'scope')}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    try:
        raise SystemExit(run(args.root))
    except Exception as error:
        print(json.dumps({'error': str(error)[:240] if type(error) is ValueError else type(error).__name__, 'automatic_retry': False}))
        raise SystemExit(1)
