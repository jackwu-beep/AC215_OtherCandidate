import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def check(OUT):
    OUT.mkdir(parents=True, exist_ok=True)
    for service in ('api', 'rag', 'vision'):
        (OUT / (service + '.log')).write_text('')
    report = {'checked_at': datetime.now(timezone.utc).isoformat(), 'status': 'failed',
              'execution': 'native HTTP services, real ResNet-18, Tesseract and Qdrant local backend',
              'data_origin': 'labelled simulated listing/reply fixtures',
              'llm_executed': False, 'ebay_executed': False, 'docker_executed': False, 'checks': {}}
    processes = []
    with tempfile.TemporaryDirectory(dir=OUT) as directory:
        isolated = Path(directory)
        shutil.copytree(ROOT / 'config', isolated / 'config')
        shutil.copytree(ROOT / 'data/manifests', isolated / 'data/manifests')
        shutil.copytree(ROOT / 'data/processed/iphone_guidance_v2', isolated / 'data/processed/iphone_guidance_v2')
        (isolated / 'data/cache').mkdir()
        (isolated / 'data/cache/huggingface').symlink_to(ROOT / 'data/cache/huggingface', target_is_directory=True)
        ports = {service: free_port() for service in ('api', 'rag', 'vision')}
        urls = {service: 'http://127.0.0.1:' + str(port) for service, port in ports.items()}
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT / ('services/' + s + '/src'))
                   for s in ('api', 'rag', 'vision')] + [str(ROOT)]),
                   RAG_ROOT=str(isolated), QDRANT_LOCAL_PATH=str(isolated / 'qdrant'),
                   TRACKING_ROOT=str(isolated / 'tracking'), VISION_ROOT=str(ROOT),
                   RAG_URL=urls['rag'], VISION_URL=urls['vision'], API_URL=urls['api'], DEEPSEEK_API_KEY='',
                   LLM_PROVIDER='offline', LLM_API_KEY='', OPENAI_API_KEY='', IBB_DATABASE_URL='', IBB_GCS_BUCKET='',
                   FIELD_REGISTRY_PATH=str(ROOT / 'config/field_registry_v1.json'))

        def start(service):
            python = ROOT / ('services/' + service + '/.venv/bin/python')
            with (OUT / (service + '.log')).open('a') as log:
                process = subprocess.Popen([str(python), '-m', 'uvicorn', 'inspectbeforebuy_' + service + '.main:app',
                    '--host', '127.0.0.1', '--port', str(ports[service])], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            processes.append(process)
            return process

        def wait(service):
            deadline = time.monotonic() + 45
            path = '/health' if service == 'api' else '/ready'
            while time.monotonic() < deadline:
                try:
                    if httpx.get(urls[service] + path, timeout=1, trust_env=False).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                if any(p.poll() is not None for p in processes):
                    break
                time.sleep(.1)
            raise RuntimeError(service + ' readiness failed')

        def stop(process):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            processes.remove(process)

        try:
            code = ('import os; from pathlib import Path; from inspectbeforebuy_rag.retrieval import Retrieval; '
                    'from scripts.rag import ensure_index; '
                    'e=Retrieval(Path(os.environ["RAG_ROOT"])); ensure_index(e); '
                    'result=ensure_index(e); assert result["reused"]; print(result); e.close()')
            with (OUT / 'index.log').open('w') as log:
                subprocess.run([str(ROOT / 'services/rag/.venv/bin/python'), '-c', code], cwd=ROOT,
                               env=env, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)
            report['checks']['isolated_index_integrity'] = True
            report['checks']['repeat_startup_reuses_verified_index'] = True
            start('rag')
            start('vision')
            api = start('api')
            for service in ports:
                wait(service)
            from test.demo_ui_smoke import run as demo_run
            demo_run(urls['api'], OUT / 'demo-ui.json')
            report['checks']['demo_ui'] = json.loads((OUT / 'demo-ui.json').read_text())['checks']
            from test.phase2_workflow_smoke import run_workflow as profile_run, resume as profile_resume
            from test.phase3_workflow_smoke import run_workflow as vision_run, resume as vision_resume
            with httpx.Client(base_url=urls['api'], timeout=60, trust_env=False) as client:
                profile = profile_run(client, ROOT)
                vision = vision_run(client, ROOT)
                report['checks']['profile_http'] = profile['checks']
                report['checks']['vision_reply_http'] = vision['checks']
                stop(api)
                api = start('api')
                wait('api')
                profile_resume(client, profile)
                vision_resume(client, vision)
                report['checks']['api_restart_history_and_images'] = True
                retrieval = next(p for p in processes if p.args[3] == 'inspectbeforebuy_rag.main:app')
                stop(retrieval)
                start('rag')
                wait('rag')
                response = client.post('/retrieve', json={'query': 'Battery health maximum capacity', 'top_k': 3})
                response.raise_for_status()
                result = response.json()
                assert result['evidence_scope'] == 'general_guidance_only' and result['results']
                report['checks']['retrieval_restart'] = True
            report['status'] = 'passed'
        except Exception as error:
            report['error'] = str(error)
            for name in ('index', 'api', 'rag', 'vision'):
                log = OUT / (name + '.log')
                if log.exists():
                    print(name + ': ' + log.read_text()[-1600:], file=sys.stderr)
            raise
        finally:
            for process in list(processes):
                if process.poll() is None:
                    stop(process)
            (OUT / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print('Profile fixes native acceptance: PASS')
    print(json.dumps(report, indent=2))


def main():
    with tempfile.TemporaryDirectory(prefix='ibb-profile-check-') as directory:
        check(Path(directory))


if __name__ == '__main__':
    main()
