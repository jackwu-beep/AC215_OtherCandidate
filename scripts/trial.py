import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.config_env import runtime_env


def main():
    parser = argparse.ArgumentParser(description='Local single-workspace Docker trial; no public ingress or cloud resource creation')
    parser.add_argument('command', choices=('start', 'stop', 'status', 'backup'))
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--project', default='inspectbeforebuy')
    parser.add_argument('--skip-build', action='store_true')
    args = parser.parse_args()
    import re
    if not re.fullmatch('[a-z][a-z0-9-]{0,48}', args.project):
        parser.error('invalid local project name')
    env = runtime_env()
    env['IBB_CODE_REF'] = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    env.update(COMPOSE_PROJECT_NAME=args.project, APP_BIND_HOST='127.0.0.1', API_BIND_HOST='127.0.0.1',
        IBB_RUNTIME_UID=str(os.getuid() or 10001), IBB_RUNTIME_GID=str(os.getgid() or 10001),
        IBB_TRIAL_LLM_PROVIDER=env.get('LLM_PROVIDER', 'offline') if args.live else 'offline')
    compose = ['docker', 'compose', '-p', args.project, '-f', 'compose.yaml', '-f', 'config/compose.trial.yaml']
    if args.live:
        credential = env.get('GOOGLE_APPLICATION_CREDENTIALS')
        if not credential or not Path(credential).is_file():
            parser.error('live mode requires the existing ADC file outside Git')
        env['IBB_ADC_FILE'] = credential
        compose += ['-f', 'config/compose.gcs-adc.yaml']

    def run(parts, **kwargs):
        return subprocess.run(parts, cwd=ROOT, env=env, check=True, **kwargs)

    run(compose + ['config', '--quiet'])
    if args.command == 'start' and env.get('XHS_RETRIEVAL_ENABLED') == '1':
        run([sys.executable, str(ROOT / 'scripts/start_xhs_bridge.py')])
    if args.command == 'status':
        run(compose + ['ps'])
        return
    if args.command == 'stop':
        run(compose + ['stop'])
        return
    if args.command == 'start' and not args.skip_build:
        run(compose + ['build', 'api', 'agent-worker', 'app', 'runtime-maintenance'])
    image = args.project + '-api'
    if args.project != 'inspectbeforebuy':
        image = subprocess.check_output(compose + ['images', '-q', 'api'], cwd=ROOT, env=env, text=True).strip() or image
    volume = args.project + '_tracking_data'
    volumes = subprocess.check_output(['docker', 'volume', 'ls', '--format', '{{.Name}}'], env=env, text=True).splitlines()
    if volume in volumes:
        run(compose + ['stop', 'api', 'agent-worker', 'runtime-maintenance'])
        folder = ROOT / 'data/backups' / ('trial-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f'))
        folder.mkdir(parents=True)
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        code = ('from pathlib import Path; from scripts.runtime_backup import backup_local; '
            'source=Path("/source"); '
            'print(backup_local(source,Path("/backup/snapshot"),"trial-prestart",' + repr(revision) + ') if (source/"tracking.sqlite3").exists() else "No prior database")')
        run(['docker', 'run', '--rm', '--user', '0', '-v', volume + ':/source', '-v', str(ROOT) + ':/workspace:ro',
            '-v', str(folder) + ':/backup', '-e', 'PYTHONPATH=/workspace', '--entrypoint', 'python', image, '-c', code], stdout=subprocess.DEVNULL)
        print('Private pre-start backup:', folder.relative_to(ROOT), flush=True)
    if args.command == 'backup':
        run(compose + ['start', 'api', 'agent-worker', 'runtime-maintenance'])
        return
    run(['docker', 'volume', 'create', volume], stdout=subprocess.DEVNULL)
    backup_volume = args.project + '_runtime_backups'
    run(['docker', 'volume', 'create', backup_volume], stdout=subprocess.DEVNULL)
    code = ('import os; from pathlib import Path; roots=[Path("/runtime"),Path("/backups")]; '
        'paths=[p for root in roots for p in [root]+list(root.rglob("*"))]; '
        '[os.chown(p,' + env['IBB_RUNTIME_UID'] + ',' + env['IBB_RUNTIME_GID'] + ') for p in paths if not p.is_symlink()]')
    run(['docker', 'run', '--rm', '--user', '0', '-v', volume + ':/runtime', '-v', backup_volume + ':/backups', '--entrypoint', 'python', image, '-c', code])
    run(compose + ['up', '-d', '--no-build', '--wait', '--wait-timeout', '180'])
    print('Local App: http://127.0.0.1:' + env.get('APP_PORT', '8501'), flush=True)
    print('Model mode:', env['IBB_TRIAL_LLM_PROVIDER'], '· shared persisted request ceiling: 6', flush=True)
    run(compose + ['ps'])


if __name__ == '__main__':
    main()
