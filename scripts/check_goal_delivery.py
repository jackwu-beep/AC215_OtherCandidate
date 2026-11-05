import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]


def check(image, output):
    output.mkdir(parents=True, exist_ok=False)
    suffix = uuid4().hex[:10]
    fixture_init = output / 'fixture_init.py'
    fixture_init.write_text('')
    name, volume = 'ibb-sa-api-' + suffix, 'ibb-sa-files-' + suffix
    tokens = {owner: 'local-fixture-' + owner + '-' + 'x' * 40 for owner in ('one', 'two', 'three')}
    code = '''import uvicorn
from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture,MarketFixture
store=Store('/app/runtime')
app=create_goal_app(store,worker_factory=lambda:GoalWorker(store,goal_model=GoalFixture(),planner_model=StagingModel(),reviewer_model=StagingModel(),market=MarketFixture(),sources=FixtureSources([])),background_workers=2)
uvicorn.run(app,host='0.0.0.0',port=8000,access_log=False)
'''
    command = ['docker', 'run', '-d', '--name', name, '-p', '127.0.0.1:18191:8000',
        '-e', 'IBB_DATABASE_URL=postgresql://postgres:ibb-local-test-only@host.docker.internal:54775/ibbtest',
        '-e', 'IBB_DATABASE_SCHEMA=ibb_sa_delivery_' + suffix, '-e', 'IBB_ENV_FILE=/dev/null', '-e', 'LLM_PROVIDER=offline',
        '-e', 'IBB_GOAL_USER_TOKENS=' + json.dumps(tokens), '-v', volume + ':/app/runtime',
        '-v', str(fixture_init.resolve()) + ':/app/test/__init__.py:ro',
        '-v', str(ROOT / 'test/test_purchase_goal_worker.py') + ':/app/test/test_purchase_goal_worker.py:ro',
        '--entrypoint', 'python', image, '-c', code]
    logs, results = [], {}
    def ready():
        for _ in range(50):
            try:
                value = httpx.get('http://127.0.0.1:18191/ready', timeout=2, trust_env=False)
                if value.status_code == 200:
                    return value.json()
            except httpx.HTTPError:
                pass
            time.sleep(.2)
        raise ValueError('local_delivery_not_ready')
    def call(owner, method, path, body=None):
        response = httpx.request(method, 'http://127.0.0.1:18191' + path, headers={'Authorization': 'Bearer ' + tokens[owner]}, json=body, timeout=10, trust_env=False)
        response.raise_for_status()
        return response.json()
    def create(owner):
        return owner, call(owner, 'POST', '/v1/goals', {'event_id': owner, 'request': 'A phone at most USD 200, battery at least 90%, at least 128 GB',
            'category': 'phone', 'budget_scope': 'before_tax', 'is_simulated': True, 'requirements': [
                {'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'},
                {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90, 'evidence_kind': 'observation'},
                {'requirement_id': 'storage', 'attribute': 'storage_gb', 'operator': 'gte', 'target': 128, 'evidence_kind': 'observation'}]})
    def stop():
        log = subprocess.run(['docker', 'logs', name], capture_output=True, text=True)
        logs.append(log.stdout + log.stderr)
        subprocess.run(['docker', 'stop', name], check=False, capture_output=True)
        subprocess.run(['docker', 'rm', name], check=False, capture_output=True)
    try:
        subprocess.run(command, check=True, capture_output=True)
        results['first_ready'] = ready()
        with ThreadPoolExecutor(max_workers=3) as pool:
            created = dict(pool.map(create, tokens))
        for _ in range(80):
            saved = {owner: call(owner, 'GET', '/v1/goals/' + g['goal_id']) for owner, g in created.items()}
            if all(g['phase'] == 'WAITING' and len(g['candidates']) == 2 for g in saved.values()):
                break
            time.sleep(.1)
        if not all(g['phase'] == 'WAITING' and len(g['candidates']) == 2 for g in saved.values()):
            raise ValueError('three_owner_goals_did_not_progress')
        owner = 'one'
        quality_goal = created[owner]['goal_id']
        quality_candidates = saved[owner]['candidates']
        positive, negative = [c['candidate_id'] for c in quality_candidates]
        for candidate, battery in zip(quality_candidates, (93, 87)):
            current = call(owner, 'GET', '/v1/goals/' + quality_goal)
            evidence = [{'evidence_id': 'http-' + attribute, 'attribute': attribute, 'value': amount,
                'text': text, 'kind': 'observation', 'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}
                for attribute, amount, text in [('battery_health_pct', battery, 'The same offered phone Battery Health screen shows Maximum Capacity ' + str(battery) + '%.'),
                    ('storage_gb', 128, 'The same offered phone storage settings show 128 GB.')]]
            call(owner, 'POST', '/v1/goals/' + quality_goal + '/candidates/' + candidate['candidate_id'] + '/evidence',
                {'event_id': 'http-inspection-' + candidate['candidate_id'], 'expected_revision': current['revision'], 'evidence': evidence})
        for _ in range(80):
            saved = {owner: call(owner, 'GET', '/v1/goals/' + g['goal_id']) for owner, g in created.items()}
            if saved['one']['recommendations'] == [positive] and all(c.get('result', {}).get('coverage_reviewed') for c in saved['one']['candidates']):
                break
            time.sleep(.1)
        assert saved['one']['recommendations'] == [positive]
        assert negative not in saved['one']['recommendations']
        assert next(c for c in saved['one']['candidates'] if c['candidate_id'] == negative)['result']['suitability'] == 'UNSUITABLE'
        memories = {owner: call(owner, 'GET', '/v1/goals/' + g['goal_id'] + '/working-memory') for owner, g in created.items()}
        snapshots = {}
        for owner, g in created.items():
            trace = call(owner, 'GET', '/v1/goals/' + g['goal_id'] + '/trace')
            assert {r['config']['role'] for r in trace['requests']} == ({'goal', 'planner', 'reviewer'} if owner == 'one' else {'goal', 'planner'})
            snapshots[owner] = [r['config']['working_memory_id'] for r in trace['requests']]
            assert all(json.loads(r['messages'][-1]['content'])['goal_working_memory']['goal_id'] == g['goal_id'] for r in trace['requests'])
        for owner in tokens:
            assert len(call(owner, 'GET', '/v1/goals')) == 1
            foreign = next(g for other, g in created.items() if owner != other)
            response = httpx.get('http://127.0.0.1:18191/v1/goals/' + foreign['goal_id'], headers={'Authorization': 'Bearer ' + tokens[owner]}, trust_env=False)
            assert response.status_code == 404
            response = httpx.get('http://127.0.0.1:18191/v1/goals/' + foreign['goal_id'] + '/working-memory', headers={'Authorization': 'Bearer ' + tokens[owner]}, trust_env=False)
            assert response.status_code == 404
        stop()
        subprocess.run(command, check=True, capture_output=True)
        results['replacement_ready'] = ready()
        restored = {owner: call(owner, 'GET', '/v1/goals/' + g['goal_id']) for owner, g in created.items()}
        for owner in saved:
            assert restored[owner]['model_requests_used'] == saved[owner]['model_requests_used']
            assert [c['case_id'] for c in restored[owner]['candidates']] == [c['case_id'] for c in saved[owner]['candidates']]
            current_memory = call(owner, 'GET', '/v1/goals/' + created[owner]['goal_id'] + '/working-memory')
            assert current_memory['candidates'] == memories[owner]['candidates']
            assert current_memory['allowances'] == memories[owner]['allowances']
            for context_id in snapshots[owner]:
                historical = call(owner, 'GET', '/v1/goals/' + created[owner]['goal_id'] + '/working-memory/' + context_id)
                assert historical['historical_snapshot'] and historical['memory']['context_id'] == context_id
        results.update(passed=True, scope='Local built-image HTTP runtime with real PostgreSQL and three fixture identities; not hosted account acceptance',
            real_provider_requests=0, fixture_owners=3, independent_goals=3, persisted_cases=6,
            shared_working_memory_survives_replacement=True, prompt_memory_receipts_verified=True,
            controlled_recommendation_quality={'scope': 'One fixture HTTP goal with two labelled candidates, not real-market quality',
                'positive_recalled': True, 'negative_withheld': True, 'recommendation_recall': 1.0, 'precision': 1.0,
                'all_three_model_roles_observed': True},
            requests_before={owner: g['model_requests_used'] for owner, g in saved.items()},
            requests_after={owner: g['model_requests_used'] for owner, g in restored.items()},
            image_id=subprocess.check_output(['docker', 'image', 'inspect', image, '--format={{.Id}}'], text=True).strip())
        return results
    finally:
        stop()
        subprocess.run(['docker', 'volume', 'rm', volume], check=False, capture_output=True)
        (output / 'report.json').write_text(json.dumps(results, indent=2))
        (output / 'container.log').write_text('\n'.join(logs))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.image, args.output)))
