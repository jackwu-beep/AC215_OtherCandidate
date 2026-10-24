"""Isolated TCP acceptance for the built API image and independent workers."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.run(['docker', *args], capture_output=True, text=True, check=True, timeout=90).stdout.strip()


def check(image, output, ui_python=None):
    prefix = 'ibb-accept-' + uuid4().hex[:10]
    network, containers, volumes = prefix + '-net', [], []
    report = {'started_at_utc': datetime.now(timezone.utc).isoformat(), 'status': 'running',
              'transport': 'real_http_tcp', 'model_mode': 'offline', 'image': image,
              'image_id': docker('image', 'inspect', image, '--format', '{{.Id}}'), 'backends': {}}
    output.parent.mkdir(parents=True, exist_ok=True)
    docker('network', 'create', network)
    try:
        pg = prefix + '-pg'
        docker('run', '-d', '--name', pg, '--network', network,
               '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', '-e', 'POSTGRES_DB=acceptance', 'postgres:15-alpine')
        containers.append(pg)
        for _ in range(100):
            try:
                docker('exec', pg, 'pg_isready', '-U', 'postgres', '-d', 'acceptance')
                break
            except subprocess.CalledProcessError:
                time.sleep(.1)
        else:
            raise AssertionError('postgres_not_ready')
        report['postgres_version'] = docker('exec', pg, 'postgres', '--version')
        for backend in ('sqlite', 'postgres'):
            name = prefix + '-' + backend
            volume = name + '-runtime'
            docker('volume', 'create', volume)
            volumes.append(volume)
            options = ['--network', network, '-v', volume + ':/app/runtime']
            env = {'LLM_PROVIDER': 'offline', 'LLM_AUTH_MODE': 'api_key', 'AGENT_EMBEDDED_WORKER': '0',
                   'RAG_URL': 'http://127.0.0.1:9', 'VISION_URL': 'http://127.0.0.1:9',
                   'IBB_DATABASE_URL': 'postgresql://postgres@' + pg + ':5432/acceptance' if backend == 'postgres' else '',
                   'IBB_DATABASE_SCHEMA': 'accept_' + backend, 'IBB_GCS_BUCKET': ''}
            for key, value in env.items():
                options.extend(['-e', key + '=' + value])
            api = name + '-api'
            docker('run', '-d', '--name', api, *options, '-p', '127.0.0.1::8000', image)
            containers.append(api)
            address = docker('port', api, '8000/tcp').splitlines()[0]
            with httpx.Client(base_url='http://' + address, trust_env=False, timeout=20) as client:
                def request(method, path, body=None):
                    response = client.request(method, path, json=body)
                    response.raise_for_status()
                    return response.json()

                def wait_for(operation, predicate, description):
                    deadline = time.monotonic() + 45
                    while time.monotonic() < deadline:
                        try:
                            result = operation()
                            if predicate(result):
                                return result
                        except httpx.HTTPError:
                            pass
                        time.sleep(.1)
                    raise AssertionError(description)

                wait_for(lambda: request('GET', '/ready'), lambda row: bool(row), 'api_not_ready')
                record = request('POST', '/trackers', {'listing_id': name, 'seller': 'synthetic',
                    'title': 'iPhone 13', 'description': 'Battery health 92%', 'is_simulated': True,
                    'goals': {'minimum_battery': 90},
                    'context': {'inventory': 'single', 'access': 'available', 'power': 'available'}})
                path = '/agent/runs/' + request('GET', '/agent/trackers/' + record['tracker_id'])['run_id']
                workers = []
                for number in range(2):
                    worker = name + '-worker-' + str(number)
                    docker('run', '-d', '--name', worker, *options, image,
                           'python', '-m', 'inspectbeforebuy_api.agent.worker')
                    containers.append(worker)
                    workers.append(worker)
                run = wait_for(lambda: request('GET', path), lambda row: row['result_fresh'], 'creation_not_consumed')
                trace = request('GET', path + '/trace')
                assert len(trace['results']) == len(trace['attempts']) == 1
                manual = next(t for t in run['pending_tasks'] if t['kind'] == 'manual_send')
                record = request('GET', '/trackers/' + record['tracker_id'])
                request('POST', '/trackers/' + record['tracker_id'] + '/sent', {
                    'event_id': 'sent', 'expected_revision': record['revision'],
                    'request_id': manual['request_id'], 'mode': 'simulation', 'confirmation': True})
                wait_for(lambda: request('GET', path),
                         lambda row: row['result_fresh'] and any(t['kind'] == 'seller_reply' for t in row['pending_tasks']),
                         'send_not_consumed')
                trace = request('GET', path + '/trace')
                time.sleep(1)
                for _ in range(3):
                    assert request('GET', path + '/trace') == trace
                for worker in workers:
                    docker('stop', '-t', '2', worker)
                record = request('GET', '/trackers/' + record['tracker_id'])
                body = {'event_id': 'natural-update', 'expected_revision': record['revision'],
                        'request_id': manual['request_id'], 'message': 'The battery health is 87 percent.'}
                request('POST', path + '/evidence', body)
                request('POST', path + '/evidence', body)
                assert not request('GET', path)['result_fresh']
                docker('start', workers[0])
                run = wait_for(lambda: request('GET', path),
                    lambda row: row['result_fresh'] and row['current_result']['suitability'] == 'UNSUITABLE',
                    'worker_restart_did_not_consume_update')
                assert run['model_calls'] == 0
                closed = request('POST', path + '/decision', {
                    'event_id': 'declined', 'expected_revision': run['revision'], 'decision': 'declined'})
                trace = request('GET', path + '/trace')
                assert len(trace['results']) == 3
                docker('restart', api)
                client.base_url = 'http://' + docker('port', api, '8000/tcp').splitlines()[0]
                restored = wait_for(lambda: request('GET', path), lambda row: row['lifecycle'] == 'DECLINED', 'api_not_restored')
                assert restored == closed and request('GET', path + '/trace') == trace
                raw = (ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets/battery_92.png').read_bytes()
                suitable = request('POST', '/trackers', {'listing_id': name + '-purchase', 'seller': 'synthetic',
                    'title': 'iPhone 13', 'description': 'Battery health 92%', 'is_simulated': True,
                    'goals': {'minimum_battery': 90},
                    'context': {'inventory': 'single', 'access': 'available', 'power': 'available'},
                    'images': [{'data_base64': base64.b64encode(raw).decode(),
                                'view': 'other', 'association': 'seller_asserted_unit'}]})
                bought_path = '/agent/runs/' + request('GET', '/agent/trackers/' + suitable['tracker_id'])['run_id']
                ready = wait_for(lambda: request('GET', bought_path),
                    lambda row: row['result_fresh'] and row['current_result']['suitability'] == 'SUITABLE', 'ocr_not_suitable')
                assert [t['kind'] for t in ready['pending_tasks']] == ['purchase_decision']
                record = request('GET', '/trackers/' + suitable['tracker_id'])
                image_record = record['images'][0]
                image_response = client.get('/trackers/' + suitable['tracker_id'] + '/images/' + image_record['image_id'])
                image_response.raise_for_status()
                assert image_response.content == raw and image_record['sha256'] == hashlib.sha256(raw).hexdigest()
                bought = request('POST', bought_path + '/decision', {
                    'event_id': 'purchased', 'expected_revision': ready['revision'], 'decision': 'purchased'})
                assert bought['lifecycle'] == 'PURCHASED' and bought['model_calls'] == 0
                if ui_python and backend == 'sqlite':
                    ui_output = output.parent / 'purchase-ui.json'
                    ui = subprocess.run([ui_python, '-m', 'test.check_purchase_ui', '--api', str(client.base_url).rstrip('/'),
                        '--output', str(ui_output)], cwd=ROOT, env={**os.environ,
                        'PYTHONPATH': str(ROOT / 'services/app/src') + os.pathsep + str(ROOT)},
                        capture_output=True, text=True, timeout=90)
                    (output.parent / 'purchase-ui.log').write_text(ui.stdout + ui.stderr)
                    ui.check_returncode()
                    report['purchase_ui'] = json.loads(ui_output.read_text())
                report['backends'][backend] = {'status': 'passed', 'checks': {
                    'independent_api_and_two_workers': True, 'one_claim_one_result': True,
                    'committed_send_event_wakes_worker': True, 'get_and_idle_wait_do_not_execute': True,
                    'evidence_replay_is_idempotent': True, 'worker_restart_consumes_queued_evidence': True,
                    'natural_92_to_87_invalidates_and_reassesses': True, 'declined': True,
                    'api_restart_restores_complete_trace': True, 'real_tesseract_ocr': True,
                    'original_image_sha256_and_http_read': True, 'buyer_only_purchase_decision': True,
                    'purchased': True, 'zero_model_calls': True},
                    'declined_trace': trace, 'purchase_trace': request('GET', bought_path + '/trace')}
        report['status'] = 'passed'
    except Exception as error:
        report.update(status='failed', error_type=type(error).__name__)
        if isinstance(error, AssertionError):
            report['reason'] = str(error)
        raise
    finally:
        for name in reversed(containers):
            try:
                logs = subprocess.run(['docker', 'logs', name], capture_output=True, text=True, check=True, timeout=30)
                (output.parent / (name + '.log')).write_text(logs.stdout + logs.stderr)
            except subprocess.SubprocessError:
                pass
            subprocess.run(['docker', 'rm', '-f', '-v', name], capture_output=True, timeout=30)
        for volume in volumes:
            subprocess.run(['docker', 'volume', 'rm', volume], capture_output=True, timeout=30)
        subprocess.run(['docker', 'network', 'rm', network], capture_output=True, timeout=30)
        report['resources_removed'] = all(subprocess.run(['docker', 'container', 'inspect', name], capture_output=True).returncode != 0 for name in containers)
        report['volumes_removed'] = all(subprocess.run(['docker', 'volume', 'inspect', name], capture_output=True).returncode != 0 for name in volumes)
        report['network_removed'] = subprocess.run(['docker', 'network', 'inspect', network], capture_output=True).returncode != 0
        report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ui-python')
    parser.add_argument('--image', default='ibb-codex-api:acceptance')
    parser.add_argument('--output', type=Path, default=ROOT / 'test/output/codex-acceptance/containers.json')
    args = parser.parse_args()
    result = check(args.image, args.output, args.ui_python)
    print(json.dumps({'status': result['status'], 'backends': list(result['backends']), 'report': str(args.output)}))
