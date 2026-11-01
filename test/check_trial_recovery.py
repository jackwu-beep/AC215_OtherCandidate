import json
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'test/output/trial-v1'


def main():
    def docker(*args, **kwargs):
        return subprocess.check_output(['docker', *args], cwd=ROOT, text=True, **kwargs).strip()

    def read(path):
        response = httpx.get('http://127.0.0.1:8000' + path, timeout=20, trust_env=False)
        response.raise_for_status()
        return response.json()

    cases = json.loads((OUTPUT / 'browser-final/browser.json').read_text())['cases']
    ebay = json.loads((OUTPUT / 'ebay-browser.json').read_text())
    assert ebay['status'] == 'passed'
    ids = [c['tracker_id'] for c in cases] + [ebay['tracker_id']]
    for _ in range(240):
        runs = read('/agent/trackers')
        if all(r['phase'] not in ('QUEUED', 'RUNNING') for r in runs):
            time.sleep(1)
            if all(r['phase'] not in ('QUEUED', 'RUNNING') for r in read('/agent/trackers')):
                break
        time.sleep(.25)
    else:
        raise AssertionError('worker did not become quiescent before restart')
    before = {tracker: read('/trackers/' + tracker) for tracker in ids}
    before_budget = read('/agent/budget')
    assert before_budget['used'] == 2 and before_budget['remaining'] == 4
    subprocess.run([sys.executable, 'scripts/trial.py', 'start', '--live', '--skip-build'], cwd=ROOT, check=True)
    after = {tracker: read('/trackers/' + tracker) for tracker in ids}
    after_budget = read('/agent/budget')
    assert before == after and before_budget == after_budget
    for case in cases:
        assert read('/agent/runs/' + case['run_id'])['lifecycle'] == case['final_lifecycle']
    model_code = ('import json; from inspectbeforebuy_api.llm import ModelSettings; s=ModelSettings.from_env(); '
        'print(json.dumps({"provider":s.provider,"project":s.google_project,"region":s.google_region,"model":s.model,"auth_mode":s.auth_mode,"base_url":s.base_url}))')
    runtime = json.loads(docker('exec', 'inspectbeforebuy-api-1', 'python', '-c', model_code))
    assert (runtime['provider'], runtime['project'], runtime['region']) == ('vertex', 'ac215-508614', 'global')
    snapshots = sorted((ROOT / 'data/backups').glob('trial-*/snapshot/manifest.json'), key=lambda p: p.stat().st_mtime)
    backup = snapshots[-1].parent
    revision = json.loads((backup / 'manifest.json').read_text())['git_revision']
    volume = 'ibb-trial-restore-' + uuid4().hex[:10]
    docker('volume', 'create', volume)
    try:
        code = ('import json; from pathlib import Path; from scripts.runtime_backup import restore_local,verify_backup; '
            'from inspectbeforebuy_api.tracking_store import Store; from inspectbeforebuy_api.provider_budget import ProviderBudget; '
            'manifest=verify_backup(Path("/backup")); '
            'result=restore_local(Path("/backup"),Path("/restored"),' + repr(revision) + '); '
            'store=Store(Path("/restored")); ids=' + repr(ids) + '; '
            'budget=ProviderBudget(Path("/restored/trial-provider-budget.sqlite3")); '
            'assert budget.remaining==4; '
            'print(json.dumps({"records":{i:store.get(i) for i in ids},"database":result,"remaining":budget.remaining}))')
        restored = json.loads(docker('run', '--rm', '--user', '0', '-e', 'PYTHONPATH=/workspace:/workspace/services/api/src',
            '-v', str(ROOT) + ':/workspace:ro', '-v', str(backup) + ':/backup:ro', '-v', volume + ':/restored',
            '--entrypoint', 'python', 'inspectbeforebuy-api', '-c', code))
        assert restored['records'] == before
        report = {'status': 'passed', 'transport': 'real_docker_and_http', 'checks': {
            'same_volume_api_and_worker_recreation': True, 'closed_purchase_outcomes_retained': True,
            'real_ebay_import_retained': True, 'independent_empty_volume_restore': True,
            'sqlite_and_original_hashes_verified': True, 'model_budget_not_reset': True},
            'budget_before': before_budget, 'budget_after': after_budget, 'restored_remaining': restored['remaining'],
            'runtime_model': runtime, 'backup': str(backup.relative_to(ROOT)), 'restored_database': restored['database'],
            'images': {name: docker('inspect', name, '--format', '{{.Image}}') for name in
                ('inspectbeforebuy-api-1', 'inspectbeforebuy-agent-worker-1', 'inspectbeforebuy-app-1')},
            'recovery_test_volume_removed': True}
        (OUTPUT / 'recovery.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps({'status': 'passed', 'checks': report['checks'], 'remaining': after_budget['remaining'],
            'private_backup': report['backup']}, ensure_ascii=False))
    finally:
        assert volume.startswith('ibb-trial-restore-')
        docker('volume', 'rm', volume)


if __name__ == '__main__':
    main()
