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
        for owner in tokens:
            assert len(call(owner, 'GET', '/v1/goals')) == 1
            foreign = next(g for other, g in created.items() if owner != other)
            response = httpx.get('http://127.0.0.1:18191/v1/goals/' + foreign['goal_id'], headers={'Authorization': 'Bearer ' + tokens[owner]}, trust_env=False)
            assert response.status_code == 404
        stop()
        subprocess.run(command, check=True, capture_output=True)
        results['replacement_ready'] = ready()
        restored = {owner: call(owner, 'GET', '/v1/goals/' + g['goal_id']) for owner, g in created.items()}
        for owner in saved:
            assert restored[owner]['model_requests_used'] == saved[owner]['model_requests_used']
            assert [c['case_id'] for c in restored[owner]['candidates']] == [c['case_id'] for c in saved[owner]['candidates']]
        results.update(passed=True, scope='Local built-image HTTP runtime with real PostgreSQL and three fixture identities; not hosted account acceptance',
            real_provider_requests=0, fixture_owners=3, independent_goals=3, persisted_cases=6,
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
