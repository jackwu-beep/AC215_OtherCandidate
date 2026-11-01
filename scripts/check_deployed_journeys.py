import argparse
import json
from pathlib import Path
import time
from uuid import uuid4
import urllib.request


def run(base, expected_ref, output):
    if output.exists():
        raise ValueError('existing_evidence_preserved')
    output.mkdir(parents=True)
    output.chmod(0o700)
    receipts = []
    def call(method, path, body=None):
        request = urllib.request.Request(base.rstrip('/') + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type': 'application/json', 'X-Request-ID': uuid4().hex})
        with urllib.request.urlopen(request, timeout=15) as response:
            value = json.load(response)
            receipts.append({'method': method, 'path': path, 'status': response.status,
                'request_id': response.headers.get('X-Request-ID'), 'request': body, 'response': value})
        return value
    def wait(identity, predicate):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            state = call('GET', '/investigations/' + identity)
            if predicate(state):
                return state
            if state['status'] in ('NEEDS_REVIEW', 'BUDGET_EXHAUSTED', 'NEEDS_CONTINUATION', 'RESPONSE_INCOMPLETE'):
                raise AssertionError(json.dumps({'status': state['status'], 'error': state.get('last_error')}))
            time.sleep(.3)
        raise TimeoutError('deployed_case_did_not_reach_checkpoint')
    capabilities = call('GET', '/investigations/capabilities')
    assert capabilities['deployment']['code_ref'] == expected_ref
    assert capabilities['deployment']['fixture_mode'] and capabilities['model']['mode'] == 'fixture'
    assert not capabilities['platform_send']
    results = []
    for scenario in ('purchase', 'decline', 'conflict'):
        created = call('POST', '/investigations', {'event_id': 'deployed-' + scenario + '-' + uuid4().hex,
            'product': {'title': 'Simulated iPhone 13 128GB', 'category': 'phone', 'model': 'iPhone 13', 'subject': 'simulated-' + scenario,
                'attributes': {'selected_variant': '128GB / unlocked'}},
            'intent': {'use': 'Battery health at least 90 percent, with evidence of the actual unit.',
                'requirements': [{'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90,
                    'unit': 'percent', 'evidence_kind': 'observation'}]}, 'is_simulated': True})
        identity = created['case_id']
        state = wait(identity, lambda s: s['status'] == 'WAITING' and s['result_fresh'])
        stages = [{'stage': 'question_ready', 'state': state}]
        for number in range(2 if scenario == 'conflict' else 1):
            task = next(t for t in state['pending_tasks'] if t['kind'] == 'seller_contact' and t['status'] == 'PENDING')
            call('POST', '/investigations/' + identity + '/messages/simulate', {'expected_revision': state['revision'],
                'task_id': task['task_id'], 'confirmation': True, 'scenario': scenario})
            revision = state['revision']
            state = wait(identity, lambda s: s['revision'] > revision and s['result_fresh'])
            stages.append({'stage': 'reply_' + str(number + 1), 'state': state})
            if scenario == 'conflict' and number == 0:
                assert state['status'] == 'WAITING' and state['result']['suitability'] == 'INSUFFICIENTLY_VERIFIED'
                assert next(iter(state['checks'].values()))['evidence_status'] == 'CONFLICTING'
                assert any(a['value'] == 88 for a in state['assertions'])
                assert any(e['kind'] == 'observation' and e['value'] == 92 for e in state['evidence'])
        expected = 'UNSUITABLE' if scenario == 'decline' else 'SUITABLE'
        assert state['result']['suitability'] == expected and state['result']['coverage_reviewed']
        if scenario != 'conflict':
            state = call('POST', '/investigations/' + identity + '/decision', {'expected_revision': state['revision'],
                'decision': 'declined' if scenario == 'decline' else 'purchased'})
        stages.append({'stage': 'final', 'state': state})
        messages = call('GET', '/investigations/' + identity + '/messages')
        assert len(messages['outbox']) == (2 if scenario == 'conflict' else 1)
        assert all(m['receipt']['real_platform_send'] is False for m in messages['outbox'])
        trace = call('GET', '/investigations/' + identity + '/trace')
        time.sleep(1)
        assert trace == call('GET', '/investigations/' + identity + '/trace')
        report = {'scenario': scenario, 'passed': True, 'case_id': identity, 'stages': stages,
            'messages': messages, 'trace': trace, 'model_origin': 'deterministic_fixture', 'provider_requests': 0,
            'real_seller_sends': 0, 'image_evidence': 'simulated_typed_observations_not_OCR_or_Vision'}
        (output / (scenario + '.json')).write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        results.append({'scenario': scenario, 'case_id': identity, 'passed': True, 'final_lifecycle': state['lifecycle']})
        print(json.dumps(results[-1]), flush=True)
    (output / 'http-receipts.json').write_text(json.dumps(receipts, ensure_ascii=False, indent=2) + '\n')
    (output / 'summary.json').write_text(json.dumps({'passed': True, 'api': base, 'code_ref': expected_ref,
        'results': results, 'provider_requests': 0, 'real_seller_sends': 0}, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--api', required=True)
    parser.add_argument('--expected-code-ref', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(args.api, args.expected_code_ref, args.output)
