"""Exercise the complete purchase lifecycle with bundled photos and no model API.

Run from the repository root:
    uv run --project services/api --locked python scripts/agent_demo.py
"""
import argparse
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/api/src')]
os.environ['LLM_PROVIDER'] = 'offline'

from fastapi.testclient import TestClient
from inspectbeforebuy_api.main import create_app


def demonstrate(root):
    app = create_app(root, 'http://127.0.0.1:9', vision_url='http://127.0.0.1:9', agent_background=False)
    with TestClient(app) as client:
        def request(method, path, body=None):
            response = client.request(method, path, json=body)
            response.raise_for_status()
            return response.json()
        record = request('POST', '/trackers', {'listing_id': 'offline-demo-' + uuid4().hex,
            'seller': 'demo-seller', 'title': 'iPhone 13', 'description': 'Battery health 92%',
            'is_simulated': True, 'goals': {'minimum_battery': 90.},
            'context': {'inventory': 'single', 'access': 'available', 'power': 'available'}})
        tid = record['tracker_id']
        run = request('GET', '/agent/trackers/' + tid)
        stages = []
        def advance(label):
            if not app.state.purchase_agent.run_once():
                raise RuntimeError('expected a queued execution')
            state = request('GET', '/agent/runs/' + run['run_id'])
            if not state['result_fresh']:
                raise RuntimeError('execution failed; inspect saved trace')
            stages.append({'stage': label, 'lifecycle': state['lifecycle'], 'phase': state['phase'],
                           'judgment': state['current_result']['suitability'],
                           'next_actions': [t['kind'] for t in state['pending_tasks']]})
            return state, request('GET', '/trackers/' + tid)
        run, record = advance('Initial analysis and seller draft')
        task = next(t for t in run['pending_tasks'] if t['kind'] == 'manual_send')
        request('POST', '/trackers/' + tid + '/sent', {'event_id': 'demo-sent',
            'expected_revision': record['revision'], 'request_id': task['request_id'],
            'mode': 'simulation', 'confirmation': True})
        run, record = advance('Persisted seller wait')
        photo = ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets/battery_92.png'
        request('POST', '/agent/runs/' + run['run_id'] + '/evidence', {
            'event_id': 'demo-photo', 'expected_revision': record['revision'],
            'request_id': task['request_id'], 'message': 'Here is the current battery screenshot for this phone.',
            'images': [{'data_base64': base64.b64encode(photo.read_bytes()).decode(),
                        'view': 'other', 'association': 'unknown'}]})
        run, record = advance('Automatic OCR and recommendation')
        if run['current_result']['suitability'] != 'SUITABLE' or run['lifecycle'] != 'OPEN':
            raise RuntimeError('expected an open task with a supported recommendation')
        response = request('POST', '/agent/runs/' + run['run_id'] + '/evidence', {
            'event_id': 'demo-new-update', 'expected_revision': record['revision'],
            'message': 'I double checked. The battery health is 87 percent.'})
        if response['run']['result_fresh']:
            raise RuntimeError('new evidence must invalidate the old recommendation immediately')
        run, record = advance('New seller update removes the old recommendation')
        closed = request('POST', '/agent/runs/' + run['run_id'] + '/decision', {
            'event_id': 'demo-declined', 'expected_revision': run['revision'], 'decision': 'declined'})
        stages.append({'stage': 'Buyer decides not to purchase', 'lifecycle': closed['lifecycle'], 'phase': closed['phase']})
        if app.state.purchase_agent.run_once():
            raise RuntimeError('a closed or idle task must not keep executing')
        print(json.dumps({'run_id': run['run_id'], 'stages': stages, 'model_calls': closed['model_calls'],
                          'reserved_model_cost_usd': closed['reserved_cost_usd'],
                          'result_versions': len(request('GET', '/agent/runs/' + run['run_id'] + '/trace')['results'])}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--storage-root', type=Path, help='Retain the demo database and trace here; otherwise use temporary storage.')
    args = parser.parse_args()
    if args.storage_root:
        demonstrate(args.storage_root)
    else:
        with tempfile.TemporaryDirectory(prefix='ibb-agent-demo-') as directory:
            demonstrate(Path(directory))
