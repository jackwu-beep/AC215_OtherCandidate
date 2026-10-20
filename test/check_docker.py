import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from test.validate_runtime import docker_socket_denied

ROOT = Path(__file__).resolve().parents[1]


def check(args, OUTPUT):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    report = {'checked_at': datetime.now(timezone.utc).isoformat(), 'scope': 'current Docker tracking MVP',
              'data_origin': 'simulated listing/reply fixtures',
              'execution_target': 'Docker services, server Qdrant, UI and OCR',
              'llm_executed': False, 'ebay_message_api_executed': False, 'checks': {}}

    def run(name, command, timeout=300):
        print(f'Running {name}', flush=True)
        log = OUTPUT / (name + '.log')
        with log.open('w') as stream:
            result = subprocess.run(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
                                    timeout=timeout, check=False)
        report['checks'][name] = {'status': 'passed' if result.returncode == 0 else 'failed',
                                 'log': log.name}
        if result.returncode:
            output = log.read_text()
            detail = output[-1600:]
            if 'wal buffer size exceeds available disk space' in output.lower():
                raise RuntimeError(f'{name} failed: Qdrant cannot allocate its WAL on the Docker volume. '
                                   'Inspect free space with: docker compose exec -T qdrant df -h /qdrant/storage. '
                                   'Diagnostics are printed below.')
            if 'no space left on device' in output.lower():
                raise RuntimeError(f'{name} failed: Docker storage is full (no space left on device). '
                                   'Reclaim only confirmed project resources before retrying.')
            if docker_socket_denied(detail):
                report['checks'][name]['status'] = 'blocked'
                raise PermissionError('Docker access is denied by this session; run make docker-check in the Mac terminal')
            raise RuntimeError(f'{name} failed: {detail}')
        print(f'{name}: PASS', flush=True)
        return log.read_text()

    def compose(name, *args, timeout=300):
        return run(name, ['docker', 'compose', *args], timeout)

    def oneoff(service, *args):
        return ['docker', 'compose', 'run', '--rm', '--no-deps', '--entrypoint', 'python',
                '--user', f'{os.getuid()}:{os.getgid()}', '-e', 'PYTHONPATH=/app/src:/workspace',
                '-e', 'TRACKING_ROOT=/tmp/test-api-runtime', '-v', f'{ROOT}:/workspace',
                '-v', f'{OUTPUT}:/workspace/test/output',
                '-w', '/workspace', service, *args]

    def rag_job(*args):
        return ['docker', 'compose', '-f', 'compose.yaml', '-f', 'config/compose.rag-tools.yaml',
                'run', '--rm', '--no-deps', '--entrypoint', 'python',
                '-v', f'{OUTPUT}:/workspace/test/output',
                '--user', f'{os.getuid()}:{os.getgid()}', '-w', '/workspace', 'rag', *args]

    def rag_command(*args):
        return rag_job('scripts/rag.py', *args)

    try:
        info = json.loads(run('docker_access', ['docker', 'info', '--format',
                              '{"os":"{{.OSType}}","arch":"{{.Architecture}}"}']))
        arch = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'amd64', 'amd64': 'amd64', 'AMD64': 'amd64'}
        expected = arch.get(platform.machine())
        if info['os'] != 'linux' or arch.get(info['arch']) != expected or expected is None:
            raise ValueError('Docker server must match the host native Linux architecture')
        report['docker_server'] = info
        compose('compose_configuration', 'config', '--quiet')
        run('rag_job_mount_configuration', [sys.executable, '-m', 'unittest',
            'test.test_docker_config', 'test.test_build_native', 'test.test_clean_docker', '-v'])
        if args.skip_build:
            report['checks']['native_build'] = {'status': 'skipped', 'reason': '--skip-build; runtime source and lock verification remain enabled'}
            print('native_build: SKIPPED (reusing images; runtime source and lock verification remain enabled)', flush=True)
        else:
            run('native_build', [sys.executable, 'scripts/build_native.py'], timeout=1800)
        for service in ('rag','api'):
            run(service+'_image_import', oneoff(service, '-c',
                f'from inspectbeforebuy_{service}.main import app; print(app.title)'))
        compose('database_start', 'up', '-d', 'qdrant')
        run('rag_job_write_access', rag_job('-c',
            'import tempfile; from pathlib import Path\n'
            'for folder in ("/workspace/data/processed", "/workspace/data/manifests", "/workspace/test/output"):\n'
            ' Path(folder).mkdir(parents=True,exist_ok=True)\n'
            ' with tempfile.NamedTemporaryFile(dir=folder,prefix=".write-check-") as f:\n'
            '  f.write(b"write-check"); f.flush()\n'
            ' print(folder+": writable")'))
        run('server_index', rag_command('index'), timeout=600)
        run('server_index_verify', rag_command('verify'))
        run('server_recall', rag_command('eval'), timeout=600)
        compose('services_start', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180')
        run('runtime_health_ocr_and_locks', [sys.executable, '-m', 'test.validate_runtime'], timeout=600)
        for service in ('api', 'app', 'rag', 'vision'):
            files = {p.relative_to(ROOT / 'services' / service / 'src').as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in (ROOT / 'services' / service / 'src').rglob('*.py')}
            code = ('import hashlib,json; from pathlib import Path; '
                    f'expected={files!r}; '
                    'actual={p:hashlib.sha256((Path("/app/src")/p).read_bytes()).hexdigest() for p in expected}; '
                    'assert actual==expected, "running image differs from current source"; print(json.dumps(actual))')
            compose(service + '_running_source', 'exec', '-T', service, 'python', '-c', code)
        registry_hash = hashlib.sha256((ROOT / 'config/field_registry_v1.json').read_bytes()).hexdigest()
        compose('running_field_registry', 'exec', '-T', 'api', 'python', '-c',
                'import hashlib; from pathlib import Path; '
                f'assert hashlib.sha256(Path("/app/config/field_registry_v1.json").read_bytes()).hexdigest()=={registry_hash!r}')
        run('container_agent_and_contracts', oneoff('api', '-m', 'unittest',
            'test.test_agent', 'test.test_contracts', 'services.vision.tests.test_vision_data', 'test.test_buyer_profiles', 'services.api.tests.test_profile_removal',
            'test.test_evidence_assessment', 'test.test_vision_integration', 'test.test_demo_listings', 'test.test_ebay', 'test.test_inspections', 'services.app.tests.test_assessment_view', '-v'))
        run('container_json_schemas', oneoff('app', '-m', 'test.validate_json_schemas'))
        run('container_profile_schemas', oneoff('app', '-m', 'unittest', 'test.test_buyer_profile_schemas',
            'test.test_evidence_assessment_schemas', 'test.test_vision_evidence_schemas', '-v'))
        run('container_vision_model', oneoff('vision', '-m', 'unittest', 'services.vision.tests.test_vision_model', '-v'))
        http_args = ['-m', 'test.check_rag_http', '--api', 'http://api:8000', '--rag', 'http://rag:8001',
                     '--expected-backend', 'qdrant_server']
        run('api_to_server_rag', oneoff('api', *http_args, '--output', 'test/output/rag-http.json'))
        agent_args = ['-m', 'test.check_agent', '--external', '--api', 'http://api:8000', '--rag', 'http://rag:8001',
                      '--app-file', '/app/src/inspectbeforebuy_app/main.py', '--output', 'test/output/agent.json']
        run('container_ui_request_reply_ocr', oneoff('app', *agent_args))
        compose('api_recreation', 'up', '-d', '--no-build', '--no-deps', '--force-recreate',
                '--wait', '--wait-timeout', '180', 'api')
        run('named_volume_persistence', oneoff('app', *agent_args, '--resume'))
        compose('retrieval_restart', 'restart', 'qdrant', 'rag')
        compose('restart_readiness', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180')
        run('persistent_server_index', rag_command('verify'))
        run('api_after_restart', oneoff('api', *http_args, '--output', 'test/output/rag-http-restart.json'))
        report['status'] = 'passed'
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        report.update(status='blocked' if isinstance(error, PermissionError) else 'failed', error=str(error))
        if 'no space left on device' in str(error).lower() or 'allocate its WAL' in str(error):
            try:
                result = subprocess.run(['docker', 'compose', 'exec', '-T', 'qdrant', 'df', '-h', '/qdrant/storage'],
                    cwd=ROOT, capture_output=True, text=True, timeout=20, check=False)
                log = OUTPUT / 'storage-diagnostics.log'
                log.write_text(result.stdout + result.stderr)
                report['storage_diagnostics'] = log.name
                print(log.read_text(), file=sys.stderr, flush=True)
            except (OSError, subprocess.SubprocessError):
                pass
        if 'services_start' in report['checks']:
            try:
                result=subprocess.run(['docker','compose','logs','--no-color','--tail','100','rag','api','app'],
                    cwd=ROOT,capture_output=True,text=True,timeout=20,check=False)
                log=OUTPUT/'runtime-diagnostics.log'
                log.write_text(result.stdout+result.stderr)
                report['runtime_diagnostics']=log.name
                print(log.read_text()[-1800:],file=sys.stderr,flush=True)
            except (OSError,subprocess.SubprocessError):
                pass
        print(f'{report["status"].upper()}: {error}', file=sys.stderr, flush=True)
        return 1
    finally:
        print(json.dumps(report, indent=2), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-build', action='store_true', help='Reuse built images; source, locks and runtime checks still run')
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix='ibb-docker-check-') as directory:
        return check(args, Path(directory))


if __name__ == '__main__':
    raise SystemExit(main())
