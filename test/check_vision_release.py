"""Replay fixed predictions through HTTP; optionally exercise an isolated tracker.

--workflow creates a simulated tracker. Use it only against a disposable API workspace.
This verifies serving equivalence, not model quality or checkpoint selection.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import time

import httpx

from inspectbeforebuy_api.goal_vision import GoalVision
from inspectbeforebuy_api.vision_evidence import inspect_vision
from test.agent_helpers import payload

ROOT = Path(__file__).resolve().parents[1]


def check(api, vision, workflow=False):
    pointer = json.loads((ROOT / 'artifacts/vision/current.json').read_text())
    manifest = json.loads((ROOT / pointer['model_dir'] / 'manifest.json').read_text())
    version = manifest['model_version']
    records = json.loads((ROOT / 'test/output/vision-expansion-evaluation/test-predictions.json').read_text())
    differences, timings, submitted = [], [], []
    with httpx.Client(base_url=api, timeout=30, trust_env=False) as client:
        assert client.get('/ready').status_code == 200
        for row in records:
            raw = (ROOT / row['source_path']).read_bytes()
            assert hashlib.sha256(raw).hexdigest() == row['source_sha256']
            if len(raw) > 5 * 1024 * 1024:
                continue
            body = {'image_id': row['sample_id'], 'view_type': 'front_screen',
                    'data_base64': base64.b64encode(raw).decode()}
            started = time.perf_counter()
            response = client.post('/vision/predict', json=body)
            timings.append((time.perf_counter() - started) * 1000)
            response.raise_for_status()
            result = response.json()
            assert result['model_version'] == version and result['head_sha256'] == manifest['head_sha256']
            assert result['preprocessing_version'] == manifest['config']['preprocessing']['version']
            assert result['image_sha256'] == row['source_sha256'] and result['image_id'] == row['sample_id']
            assert result['finding'] == row['predicted_label']
            differences.extend(abs(result['probabilities'][k] - row['probabilities'][k]) for k in ('no_crack', 'crack'))
            assert max(differences) <= 1e-5
            submitted.append((row, body))
        row, body = next((r, b) for r, b in submitted if r['label'] == r['predicted_label'] == 'no_crack')
        metadata = {'image_id': row['sample_id'], 'sha256': row['source_sha256'], 'view': 'front_screen',
                    'relevance': 'phone_front', 'coverage': 'full', 'association': 'seller_asserted_unit'}
        observation = inspect_vision(metadata, body['data_base64'], vision, 'local-release-smoke', True)
        assert observation['model_provenance']['model_version'] == version
        assert observation['status'] in ('provisional', 'uncertain')
        goal = GoalVision(env={'VISION_URL': vision}).predict(body, row['sample_id'], row['source_sha256'])
        assert goal['model_version'] == version
        workflow_checks = []
        if workflow:
            entry = {**{k: metadata[k] for k in ('view', 'relevance', 'coverage', 'association')}, 'data_base64': body['data_base64']}
            response = client.post('/trackers', json=payload(title='Local vision release smoke (simulated)',
                listing_id='vision-release-smoke', goals={'no_cracks': True}, images=[entry]))
            response.raise_for_status()
            tracker = response.json()
            assert tracker['images'][0]['vision']['model_provenance']['model_version'] == version
            for number in range(2):
                response = client.post('/inspections', json={'event_id': 'release-inspection-' + str(number),
                    'tracker_id': tracker['tracker_id'], 'expected_revision': tracker['revision']})
                response.raise_for_status()
                run_id = response.json()['run_id']
                deadline = time.monotonic() + 15
                while True:
                    run = client.get('/inspections/' + run_id).json()
                    if run['status'] not in ('running', 'queued'):
                        break
                    assert time.monotonic() < deadline, 'inspection did not finish'
                    time.sleep(.1)
                assert run['status'] == 'completed', run
                assert run['engine_versions']['vision'] == version
                assert run['images'][0]['vision']['model_provenance']['model_version'] == version
                assert run['images'][0]['findings'][0]['engine_version'] == version
                tracker = client.get('/trackers/' + tracker['tracker_id']).json()
            workflow_checks = ['tracker stores live release provenance', 'two explicit inspections report actual model identity']
    return {'status': 'passed', 'model_version': version, 'http_predictions_match_saved': len(submitted),
            'oversized_source_files_excluded_from_http': len(records) - len(submitted),
            'maximum_probability_difference': max(differences),
            'http_ms': {'median': sorted(timings)[len(timings)//2], 'max': max(timings)},
            'checks': ['backend prediction parity', 'conservative evidence adapter', 'goal vision adapter', *workflow_checks],
            'scope': 'local serving regression replay; no new evaluation or selection'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api', default='http://127.0.0.1:8000')
    parser.add_argument('--vision', default='http://127.0.0.1:8002')
    parser.add_argument('--workflow', action='store_true', help='create a simulated tracker in a disposable API workspace')
    args = parser.parse_args()
    result = check(args.api, args.vision, args.workflow)
    (ROOT / 'test/output/vision-serving-live.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
