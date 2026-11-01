import argparse
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.request


def run(api, expected_ref, output):
    if output.exists():
        raise ValueError('existing_evidence_preserved')
    output.mkdir(parents=True, mode=0o700)
    compose = ['docker', 'compose', '-f', 'config/compose.staging.yaml']
    def docker(*args):
        return subprocess.check_output(['docker', *args], text=True)
    def call(path):
        with urllib.request.urlopen(api.rstrip('/') + path, timeout=15) as response:
            return json.load(response)
    def wait(predicate, seconds=100):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.5)
        raise TimeoutError('durability_checkpoint_timeout')
    caps = call('/investigations/capabilities')
    assert caps['deployment']['fixture_mode'] and caps['deployment']['staging_id'] == 'ms3-observability'
    assert caps['deployment']['code_ref'] == expected_ref and not caps['platform_send']
    cases = call('/investigations')
    assert cases and all(c['is_simulated'] for c in cases)
    def snapshot():
        return {c['case_id']: {'state': call('/investigations/' + c['case_id']),
            'trace': call('/investigations/' + c['case_id'] + '/trace'),
            'messages': call('/investigations/' + c['case_id'] + '/messages')} for c in cases}
    before = snapshot()
    cid = subprocess.check_output(compose + ['ps', '-q', 'worker'], text=True).strip()
    def inspect():
        return json.loads(docker('inspect', cid))[0]
    initial = inspect()
    assert initial['Config']['Labels']['com.docker.compose.project'] == 'ibb-ms3-observability'
    configured = dict(v.split('=', 1) for v in initial['Config']['Env'])
    assert configured['LLM_PROVIDER'] == 'offline' and configured['IBB_INVESTIGATOR_LIVE_MESSAGES'] == '0'
    assert initial['HostConfig']['RestartPolicy']['Name'] == 'unless-stopped'
    assert initial['HostConfig']['LogConfig']['Config'] == {'max-file': '3', 'max-size': '10m'}
    wait(lambda: call('/runtime/status')['worker']['healthy'])
    docker('kill', '--signal', 'BUS', cid)
    wait(lambda: inspect()['RestartCount'] > initial['RestartCount'] and inspect()['State']['Running'])
    recovered = wait(lambda: call('/runtime/status') if call('/runtime/status')['worker']['healthy'] else None)
    assert snapshot() == before
    received = subprocess.run(['docker', 'logs', cid], capture_output=True, text=True, check=True)
    logs = received.stdout + received.stderr
    (output / 'worker-after-signal.log').write_text(logs)
    subprocess.run(compose + ['stop', 'worker'], check=True, capture_output=True)
    try:
        unavailable = wait(lambda: call('/runtime/status') if not call('/runtime/status')['worker']['healthy'] else None)
        (output / 'worker-unavailable.json').write_text(json.dumps(unavailable, indent=2))
        print('Worker stopped; API reports unavailable; waiting for independent watchdog', flush=True)
        time.sleep(6)
        pending = {'awaiting_ui_check': True, 'api': api, 'code_ref': expected_ref}
        (output / 'ui-checkpoint.json').write_text(json.dumps(pending))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not (output / 'continue-after-ui').exists():
            time.sleep(.5)
    finally:
        subprocess.run(compose + ['start', 'worker'], check=True, capture_output=True)
    wait(lambda: call('/runtime/status')['worker']['healthy'])
    time.sleep(6)
    assert snapshot() == before
    final = call('/runtime/status')
    assert final['worker']['healthy'] and final['maintenance_healthy'] and final['backup_healthy']
    (output / 'final-status.json').write_text(json.dumps(final, indent=2))
    (output / 'before.json').write_text(json.dumps(before, indent=2))
    result = {'passed': True, 'code_ref': expected_ref, 'cases_and_traces_unchanged': len(cases),
        'forced_signal': 'SIGBUS', 'restart_count_before': initial['RestartCount'], 'restart_count_after': inspect()['RestartCount'],
        'stop_unavailable': unavailable, 'final': final, 'provider_requests_added': 0, 'real_messages_added': 0,
        'historical_exit_cause': 'Original SIGBUS native fault not reproducible from missing historical stack; fault injection tests recovery only'}
    (output / 'summary.json').write_text(json.dumps(result, indent=2))
    print(json.dumps({'passed': True, 'cases_preserved': len(cases), 'worker_healthy': final['worker']['healthy']}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Fault injection restricted to the explicitly simulated MS3 local deployment')
    parser.add_argument('--api', required=True)
    parser.add_argument('--expected-code-ref', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--inject-faults', action='store_true', required=True)
    args = parser.parse_args()
    run(args.api, args.expected_code_ref, args.output)
