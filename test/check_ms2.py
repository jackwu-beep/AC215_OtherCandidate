import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from scripts.run_pipeline import job, job_user

ROOT = Path(__file__).resolve().parents[1]
NEW_FILES = ('scripts/run_pipeline.py', 'test/check_ms2.py', 'test/test_run_pipeline.py',
    'scripts/storage_v2.py', 'scripts/original_photo4.py',
    'services/api/requirements-postgres.txt', 'services/api/requirements-google-auth.txt', 'config/compose.gcs-adc.yaml',
    'services/api/src/inspectbeforebuy_api/config_env.py',
    'services/api/src/inspectbeforebuy_api/database.py',
    'services/api/src/inspectbeforebuy_api/artifacts.py',
    'services/api/src/inspectbeforebuy_api/object_storage.py',
    'services/api/src/inspectbeforebuy_api/storage_migration.py',
    'test/original_fixtures.py', 'test/test_agent_storage_v2.py', 'test/test_postgres_runtime.py',
    'test/test_native_agent.py', 'test/check_purchase_local.py', 'test/test_vertex_llm.py',
    'scripts/check_llm_live.py', 'scripts/check_ebay_live.py', 'scripts/verify_gcp.command', 'test/test_external_integrations.py',
    'scripts/configure_codex_network.py', 'scripts/configure_codex_network.command',
    'scripts/start_codex_testing.command', 'docs/codex-local-testing.md',
    'config/codex-project-network.toml', 'test/test_codex_network_setup.py',
    'docs/agent-v2.md', 'docs/llm-vertex.md')


def snapshot(root, destination):
    result = subprocess.run(['git', 'ls-files', '-z'], cwd=root, capture_output=True, check=True)
    names = set(result.stdout.decode().split('\0')) - {''}
    names.update(name for name in NEW_FILES if (root / name).exists())
    for name in sorted(names):
        source = root / name
        if not source.is_file():
            raise ValueError('Tracked file is missing: ' + name)
        if any(part in ('.git', '.venv', 'cache', 'runtime', 'output') for part in Path(name).parts):
            raise ValueError('Local state must not be tracked: ' + name)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def worker(output, resume=False):
    project = os.environ.get('IBB_MS2_ISOLATED', '')
    if not project.startswith('ibb-ms2-'):
        raise ValueError('Workflow worker requires the isolated MS2 runner')
    import httpx
    from test.demo_ui_smoke import run as demo
    from test.phase2_workflow_smoke import run_workflow as profile, resume as profile_resume
    from test.phase3_workflow_smoke import run_workflow as vision, resume as vision_resume
    with httpx.Client(base_url='http://api:8000', timeout=90, trust_env=False) as client:
        if resume:
            state = json.loads(output.read_text())
            if state['project'] != project:
                raise ValueError('Resume state belongs to another isolated project')
            profile_resume(client, state['profile'])
            vision_resume(client, state['vision'])
        else:
            demo('http://api:8000', output.with_name('demo.json'))
            state = {'project': project, 'profile': profile(client, ROOT), 'vision': vision(client, ROOT)}
        response = client.post('/retrieve', json={'query': 'Battery health maximum capacity', 'top_k': 3})
        response.raise_for_status()
        retrieval = response.json()
        assert retrieval['evidence_scope'] == 'general_guidance_only' and retrieval['results']
        if resume:
            assert state['index_hash'] == retrieval['index_hash']
        state['index_hash'] = retrieval['index_hash']
    output.write_text(json.dumps(state))
    print(json.dumps({'passed': True, 'restart_verified': resume,
                      'profile_checks': len(state['profile']['checks']),
                      'vision_checks': len(state['vision']['checks']),
                      'data': 'simulated listing/reply; real OCR, Vision and server Qdrant'}))


def check(root=ROOT):
    subprocess.run(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], check=True)
    revision = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    changes = subprocess.run(['git', 'status', '--porcelain'], cwd=root, capture_output=True, text=True, check=True).stdout.splitlines()
    provenance = {'VISION_GIT_REVISION': revision, 'VISION_GIT_CHANGE_COUNT': str(len(changes))}
    project = 'ibb-ms2-' + uuid4().hex[:12]
    env = dict(os.environ, COMPOSE_PROJECT_NAME=project, DEEPSEEK_API_KEY='',
               LLM_PROVIDER='offline', LLM_API_KEY='', OPENAI_API_KEY='',
               IBB_DATABASE_URL='', IBB_GCS_BUCKET='', IBB_WITH_POSTGRES='0',
               API_PORT='0', APP_PORT='0', API_BIND_HOST='127.0.0.1', APP_BIND_HOST='127.0.0.1')
    env.pop('COMPOSE_FILE', None)
    env.pop('COMPOSE_PROFILES', None)
    env.pop('COMPOSE_ENV_FILES', None)
    with tempfile.TemporaryDirectory(prefix=project + '-') as directory:
        clone = Path(directory) / 'repo'
        clone.mkdir()
        snapshot(root, clone)
        output = Path(directory) / 'checks'
        output.mkdir()

        def run(command):
            subprocess.run(command, cwd=clone, env=env, check=True)

        def workflow(resume=False):
            command = ['docker', 'compose', 'run', '--rm', '--no-deps', '--entrypoint', 'python',
                '--user', job_user(), '-e', 'PYTHONPATH=/app/src:/workspace',
                '-e', 'DEEPSEEK_API_KEY=', '-e', 'IBB_MS2_ISOLATED=' + project,
                '-v', f'{clone}:/workspace:ro', '-v', f'{output}:/ms2-checks', '-w', '/workspace',
                'app', '-m', 'test.check_ms2', '--workflow', '--output', '/ms2-checks/state.json']
            run(command + (['--resume'] if resume else []))

        try:
            run([sys.executable, 'scripts/run_pipeline.py'])
            vectors = clone / 'data/processed/iphone_guidance_v2/embeddings.npy'
            before = (hashlib.sha256(vectors.read_bytes()).hexdigest(), vectors.stat().st_mtime_ns)
            run([sys.executable, 'scripts/run_pipeline.py', '--skip-build'])
            assert (hashlib.sha256(vectors.read_bytes()).hexdigest(), vectors.stat().st_mtime_ns) == before, 'Repeat startup rewrote the embeddings'
            run(job('rag', 'scripts/rag.py', 'eval'))
            run(job('vision', 'scripts/vision_data.py', 'audit'))
            run(job('vision', 'scripts/vision.py', 'prepare'))
            pointer = clone / 'artifacts/vision/current.json'
            saved = pointer.read_bytes()
            for name in ('ms2-reproduction-a', 'ms2-reproduction-b'):
                run(job('vision', 'scripts/vision.py', 'train', '--run-id', name, environment=provenance))
                assert pointer.read_bytes() == saved, 'Training changed the active model'
            a, b = (clone / 'artifacts/vision' / name for name in ('ms2-reproduction-a', 'ms2-reproduction-b'))
            assert (a / 'classifier_head.pt').read_bytes() == (b / 'classifier_head.pt').read_bytes(), 'Training heads differ between repeats'
            assert json.loads((a / 'training.json').read_text()) == json.loads((b / 'training.json').read_text()), 'Training histories differ between repeats'
            run(job('vision', 'scripts/vision.py', 'evaluate', '--run-id', 'ms2-reproduction-a'))
            pointer.write_bytes(saved)
            workflow()
            run(['docker', 'compose', 'restart', 'api', 'qdrant', 'rag'])
            run(['docker', 'compose', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180'])
            run(job('rag', 'scripts/rag.py', 'verify'))
            workflow(resume=True)
        except (OSError, ValueError, AssertionError, subprocess.SubprocessError):
            subprocess.run(['docker', 'compose', 'logs', '--no-color', '--tail', '40'],
                           cwd=clone, env=env, check=False)
            raise
        finally:
            run(['docker', 'compose', 'down', '--volumes', '--rmi', 'local', '--remove-orphans'])
    print('MS2 cold-start reproduction: PASS. Temporary files and isolated project resources removed.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workflow', action='store_true')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    try:
        if args.workflow:
            if not args.output:
                parser.error('--workflow requires --output')
            worker(args.output, args.resume)
        else:
            if args.output or args.resume:
                parser.error('--output and --resume require --workflow')
            check()
        return 0
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as error:
        print('MS2 check failed: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
