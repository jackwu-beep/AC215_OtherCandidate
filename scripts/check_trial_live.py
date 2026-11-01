import argparse
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]
from inspectbeforebuy_api.messaging import demo_image
from inspectbeforebuy_api.llm import ModelSettings


def main():
    parser = argparse.ArgumentParser(description='At most two real model requests through the deployed API/worker; no seller contact')
    parser.add_argument('--api', default='http://127.0.0.1:8000')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('existing paid evidence is preserved; inspect before retrying')
    with httpx.Client(base_url=args.api, timeout=30, trust_env=False) as client:
        def call(method, path, body=None):
            response = client.request(method, path, json=body)
            response.raise_for_status()
            return response.json()

        def wait(path):
            deadline = time.monotonic() + 210
            while time.monotonic() < deadline:
                run = call('GET', path)
                if run['result_fresh'] and run['phase'] not in ('QUEUED', 'RUNNING'):
                    return run
                time.sleep(.25)
            raise AssertionError('deployed_worker_timeout; no automatic model retry')

        config = call('GET', '/agent/capabilities')['model']
        settings = ModelSettings.from_env()
        if (config['provider'] != 'vertex' or config['model'] != 'deepseek-ai/deepseek-v4.1-flash-maas'
                or settings.google_project != 'ac215-508614' or settings.google_region != 'global'):
            raise ValueError('requested deployed Vertex model is not enabled')
        before = call('GET', '/agent/budget')
        if not before['enabled'] or before['limit'] != 6 or before['used'] != 0:
            raise ValueError('this acceptance requires the unused six-request trial ledger')
        record = call('POST', '/trackers', {'listing_id': 'trial-live-' + uuid4().hex, 'seller': 'simulated-live-smoke',
            'title': 'iPhone 13 · deployed model smoke', 'description': 'Battery health 92%.', 'variant': '128 GB / Midnight',
            'is_simulated': True, 'use_llm': False, 'goals': {'minimum_battery': 90.0},
            'context': {'inventory': 'single', 'access': 'available', 'power': 'available'},
            'images': [demo_image('Maximum Capacity 92%')]})
        tracker_id = record['tracker_id']
        run = call('GET', '/agent/trackers/' + tracker_id)
        run_path = '/agent/runs/' + run['run_id']
        initial = wait(run_path)
        assert initial['current_result']['suitability'] == 'SUITABLE' and initial['model_calls'] == 0
        current = call('GET', '/trackers/' + tracker_id)
        call('POST', run_path + '/evidence', {'event_id': 'trial-live-new-evidence', 'expected_revision': current['revision'],
            'message': "The handset on offer is the one I checked: the battery's health comes in at 88%."})
        stale = call('GET', run_path)
        final = wait(run_path)
        trace = call('GET', run_path + '/trace')
        current = call('GET', '/trackers/' + tracker_id)
        after = call('GET', '/agent/budget')
        calls = [c for c in trace['calls'] if c['tool'].startswith('model.')]
        report = {'origin': 'deployed_docker_vertex_deepseek_live', 'model': config, 'tracker_id': tracker_id,
            'requested_project': settings.google_project, 'requested_region': settings.google_region,
            'run_id': run['run_id'], 'initial': initial, 'after_event_result_fresh': stale['result_fresh'],
            'final': final, 'record': current, 'trace': trace, 'budget_before': before, 'budget_after': after,
            'provider_requests': after['used'] - before['used'], 'real_seller_contact': False}
        checks = {'two_requests_within_trial_ceiling': report['provider_requests'] == 2 and len(calls) == 2,
            'semantic_and_planner_succeeded': {c['tool'] for c in calls} == {'model.semantic_verifier', 'model.plan'}
                and all(c['status'] == 'SUCCEEDED' for c in calls),
            'new_statement_written': current['replies'][-1]['semantic_review'].get('status') == 'SUPPORTED'
                and any(c['value'] == 88 for c in current['replies'][-1]['semantic_review'].get('claims', [])),
            'old_image_retained': any(o.get('value') == 92 for o in current['observations']),
            'conflict_and_reasonable_action': final['current_result']['suitability'] == 'INSUFFICIENTLY_VERIFIED'
                and final['current_result']['findings'][0]['evidence_status'] == 'CONFLICTING'
                and any(t['kind'] == 'manual_send' for t in final['pending_tasks'])}
        report.update(checks=checks, status='passed' if all(checks.values()) else 'failed')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps({'status': report['status'], 'checks': checks, 'new_requests': report['provider_requests'],
            'remaining': after['remaining'], 'requests': [{'tool': c['tool'], 'request_id': c['output'].get('provider_request_id'),
                'usage': c['output'].get('usage')} for c in calls]}, ensure_ascii=False, indent=2))
        if not all(checks.values()):
            raise SystemExit('STOP: diagnose recorded response; no automatic paid retry')
        call('POST', run_path + '/decision', {'event_id': 'trial-live-finish', 'expected_revision': final['revision'], 'decision': 'declined'})


if __name__ == '__main__':
    main()
