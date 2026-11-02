import argparse
import copy
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from fastapi.testclient import TestClient

from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


def run(folder):
    if folder.exists():
        raise ValueError('acceptance_output_must_be_new')
    folder.mkdir(parents=True)
    store = Store(folder / 'runtime')
    worker = GoalWorker(store, goal_model=GoalFixture(), planner_model=StagingModel(), reviewer_model=StagingModel(),
        market=MarketFixture(), sources=FixtureSources([]))
    app = create_goal_app(store, authenticate=lambda request: 'owner_' + request.headers['x-fixture-owner'], worker_factory=lambda: worker)
    results = []
    worlds = [{'scenario': n, 'owner': str(n // 3), 'prices': [140 + n, 175 + n % 20, 210 + n],
        'threshold': 90 + n % 3, 'positive_battery': 90 + n % 3, 'negative_battery': 86 + n % 3,
        'gold_positive_item': 'v1|123456789010|0'} for n in range(30)]
    (folder / 'frozen-worlds.json').write_text(json.dumps(worlds, indent=2))
    with TestClient(app) as client:
        for world in worlds:
            n = world['scenario']
            worker.market = MarketFixture(tuple(world['prices']))
            client.headers['x-fixture-owner'] = world['owner']
            goal = client.post('/v1/goals', json={'event_id': 'matrix-' + str(n), 'request': 'A phone at most USD 200 before tax, battery at least ' + str(world['threshold']) + '%.',
                'budget_scope': 'before_tax', 'is_simulated': True, 'requirements': [
                    {'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'},
                    {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': world['threshold'], 'evidence_kind': 'observation'}]}).json()
            identity = goal['goal_id']
            for _ in range(40):
                with store.connect() as db:
                    row = db.execute("SELECT id FROM purchase_goal_jobs WHERE goal_id=? AND status='QUEUED' AND kind<>'INVESTIGATE' ORDER BY rowid LIMIT 1", (identity,)).fetchone()
                if not row:
                    break
                worker.run_once(row[0])
            candidates = worker.repo.candidates('owner_' + world['owner'], identity)
            positive = next(c for c in candidates if c['item_id'] == world['gold_positive_item'])
            negative = next(c for c in candidates if c['item_id'] != world['gold_positive_item'] and c['snapshot']['item']['listing_facts']['item_price']['amount_minor'] <= 20000)
            def evidence(candidate, value, event):
                current = client.get('/v1/goals/' + identity).json()
                response = client.post('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/evidence', json={
                    'event_id': event, 'expected_revision': current['revision'], 'evidence': [{'evidence_id': event,
                        'attribute': 'battery_health_pct', 'value': value, 'kind': 'observation',
                        'text': 'Synthetic actual-unit inspection: Maximum Capacity ' + str(value) + '%.',
                        'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}]})
                response.raise_for_status()
            evidence(negative, world['negative_battery'], 'negative-proof')
            for _ in range(50):
                if not worker.run_once():
                    break
            before = client.get('/v1/goals/' + identity).json()
            kept = next(c for c in before['candidates'] if c['candidate_id'] == positive['candidate_id'])
            no_early = positive['candidate_id'] not in before['recommendations']
            retained = (kept.get('result') or {}).get('suitability') != 'UNSUITABLE'
            evidence(positive, world['positive_battery'], 'positive-proof')
            for _ in range(50):
                if not worker.run_once():
                    break
            after = client.get('/v1/goals/' + identity).json()
            checks = {'missing_proof_not_recommended': no_early, 'valuable_unknown_retained': retained,
                'gold_positive_recommended': after['recommendations'] == [positive['candidate_id']],
                'negative_not_recommended': negative['candidate_id'] not in after['recommendations'],
                'criteria_unchanged': after['requirements'] == goal['requirements']}
            results.append({'scenario': n, 'checks': checks, 'passed': all(checks.values()), 'goal_id': identity})
    report = {'scope': '30 deterministic API/worker policy journeys, varied price and battery boundaries; not live model or population recall',
        'passed': all(r['passed'] for r in results), 'goals': 30, 'owners': 10, 'market_candidates': 90,
        'positive_opportunities': 30, 'positives_recommended': sum(r['checks']['gold_positive_recommended'] for r in results),
        'unsafe_negative_recommendations': sum(not r['checks']['negative_not_recommended'] for r in results),
        'real_provider_requests': 0, 'real_seller_sends': 0, 'world_sha256': digest(worlds), 'results': results}
    (folder / 'report.json').write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != 'results'}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    raise SystemExit(run(parser.parse_args().root))
