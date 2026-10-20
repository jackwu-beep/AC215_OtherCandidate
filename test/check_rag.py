import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    report = {'checked_at': datetime.now(timezone.utc).isoformat(), 'backend': 'qdrant_server',
              'host': {'os': platform.system(), 'architecture': platform.machine()}, 'checks': {}}
    output = ROOT / 'test/output/rag-container.json'
    def run(name, args):
        result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
        report['checks'][name] = {'passed': result.returncode == 0, 'output': (result.stdout + result.stderr).strip()}
        if result.returncode:
            raise RuntimeError(f'{name} failed: {report["checks"][name]["output"]}')
        print(f'{name}: passed', flush=True)
    base = ['docker', 'compose', '-f', 'compose.yaml', '-f', 'config/compose.rag-tools.yaml',
            'run', '--rm', '--no-deps', '--entrypoint', 'python',
            '--user', f'{os.getuid()}:{os.getgid()}', '-w', '/workspace', 'rag']
    try:
        result = subprocess.run(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], cwd=ROOT, capture_output=True, text=True)
        if result.returncode:
            report.update(status='blocked', error='Docker socket is unavailable in this session; run make rag-check in the host terminal')
            print(report['error'], file=sys.stderr)
            return 1
        report['docker_server'] = result.stdout.strip()
        run('compose', ['docker', 'compose', 'config', '--quiet'])
        run('build', ['docker', 'compose', 'build', 'rag', 'api'])
        run('database_start', ['docker', 'compose', 'up', '-d', 'qdrant'])
        run('index', [*base, 'scripts/rag.py', 'index'])
        run('index_repeat', [*base, 'scripts/rag.py', 'index'])
        run('index_integrity', [*base, 'scripts/rag.py', 'verify'])
        run('recall', [*base, 'scripts/rag.py', 'eval'])
        version = json.loads((ROOT / 'config/rag_sources.json').read_text()).get('retrieval_version', 'v1')
        recall = json.loads((ROOT / 'test/output' / f'rag-recall-{version}.json').read_text())
        if not recall['acceptance']['passed'] or recall['backend'] != 'qdrant_server':
            raise RuntimeError('server recall acceptance failed')
        run('unit_checks', [*base, '-m', 'unittest', 'services.rag.tests.test_rag', '-v'])
        run('services_start', ['docker', 'compose', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180', 'api'])
        http_base = ['docker', 'compose', 'run', '--rm', '--no-deps', '--entrypoint', 'python',
            '--user', f'{os.getuid()}:{os.getgid()}', '-e', 'PYTHONPATH=/workspace',
            '-v', f'{ROOT}:/workspace', '-w', '/workspace', 'api', '-m', 'test.check_rag_http',
            '--api', 'http://api:8000', '--rag', 'http://rag:8001', '--expected-backend', 'qdrant_server']
        run('api_to_real_rag', [*http_base, '--output', 'test/output/rag-container-http.json'])
        run('restart', ['docker', 'compose', 'restart', 'qdrant', 'rag'])
        run('restart_wait', ['docker', 'compose', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180', 'api'])
        run('persisted_index', [*base, 'scripts/rag.py', 'verify'])
        run('api_after_restart', [*http_base, '--output', 'test/output/rag-container-http-restart.json'])
        report['status'] = 'passed'
        return 0
    except (OSError, RuntimeError) as exc:
        report.update(status='failed', error=str(exc))
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + '\n')
        print(f'Report: {output}')


if __name__ == '__main__':
    raise SystemExit(main())
