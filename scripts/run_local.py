import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def private_json(path, value):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')
        temporary = Path(stream.name)
    temporary.replace(path)


class LocalStack:
    def __init__(self, state, project):
        if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,62}', project):
            raise ValueError('Use a lowercase Docker project name without spaces or path separators')
        self.state, self.project = Path(state).resolve(), project
        self.config_file = self.state / 'config.json'
        self.env_file = self.state / 'runtime.env'
        self.compose_file = ROOT / 'config/compose.local.yaml'

    @contextmanager
    def locked(self):
        self.state.mkdir(parents=True, exist_ok=True)
        with (self.state / '.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('Another local-stack command is already running for this project') from error
            yield

    def config(self):
        value = json.loads(self.config_file.read_text())
        if value.get('version') != 1 or value.get('project') != self.project:
            raise ValueError('The state directory belongs to a different local project')
        return value

    def configure(self, app_port=None, api_port=None):
        if self.config_file.exists():
            value = self.config()
        else:
            if any(path.name != '.lock' for path in self.state.iterdir()):
                raise ValueError('Choose an empty state directory for the new local project')
            value = {'version': 1, 'project': self.project, 'app_port': 18590, 'api_port': 18090,
                'database_password': secrets.token_urlsafe(24),
                'tokens': {owner: secrets.token_urlsafe(32) for owner in ('demo', 'other')}}
        for key, port in [('app_port', app_port), ('api_port', api_port)]:
            if port is not None:
                if not 0 <= port <= 65535:
                    raise ValueError('Ports must be between 0 and 65535; 0 selects an available port')
                value[key] = port
        if value['app_port'] == value['api_port'] != 0:
            raise ValueError('The app and API need different ports')
        private_json(self.config_file, value)
        self.write_environment(value)
        return value

    def write_environment(self, value, public_api_url=None):
        build = self.state / 'build'
        variables = {'IBB_LOCAL_PROJECT': self.project, 'IBB_LOCAL_DB_PASSWORD': value['database_password'],
            'IBB_LOCAL_USER_TOKENS': json.dumps(value['tokens']), 'IBB_LOCAL_APP_PORT': str(value['app_port']),
            'IBB_LOCAL_API_PORT': str(value['api_port']), 'IBB_LOCAL_RAG_CONTEXT': str(build / 'rag'),
            'IBB_LOCAL_VISION_CONTEXT': str(build / 'vision'),
            'IBB_LOCAL_PUBLIC_API_URL': public_api_url or 'http://127.0.0.1:' + str(value['api_port']),
            'IBB_LOCAL_CODE_REF': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()}
        with tempfile.NamedTemporaryFile(mode='w', dir=self.state, delete=False) as stream:
            for key, item in variables.items():
                stream.write(key + '=' + json.dumps(item) + '\n')
            temporary = Path(stream.name)
        temporary.replace(self.env_file)

    def command(self, *args):
        self.config()
        return ['docker', 'compose', '--env-file', str(self.env_file), '-p', self.project,
            '-f', str(self.compose_file), *args]

    def run(self, *args, **options):
        env = dict(os.environ)
        for key in list(env):
            if key.startswith(('COMPOSE_', 'IBB_LOCAL_')):
                env.pop(key)
        return subprocess.run(self.command(*args), cwd=ROOT, env=env, check=True, **options)

    def check_ports(self, config):
        for service, container_port, port in [('app', 8501, config['app_port']), ('api', 8000, config['api_port'])]:
            if not port:
                continue
            current = subprocess.run(self.command('port', service, str(container_port)), cwd=ROOT,
                capture_output=True, text=True)
            if current.returncode == 0 and current.stdout.strip().endswith(':' + str(port)):
                continue
            try:
                with socket.socket() as connection:
                    connection.bind(('127.0.0.1', port))
            except OSError as error:
                raise ValueError(f'Port {port} is in use; choose --{service}-port 0 or another port') from error

    def prepare(self):
        from scripts.deploy_vision import stage
        build = self.state / 'build'
        build.mkdir(exist_ok=True)
        for service in ('vision', 'rag'):
            destination = build / service
            if destination.exists():
                shutil.rmtree(destination)
            if service == 'vision':
                stage(destination, root=ROOT)
                continue
            source = ROOT / 'services/rag'
            destination.mkdir()
            for name in ('pyproject.toml', 'uv.lock', '.python-version'):
                shutil.copyfile(source / name, destination / name)
            shutil.copyfile(source / 'Dockerfile.local', destination / 'Dockerfile')
            shutil.copytree(source / 'src', destination / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            files = ['config/rag_sources.json', 'data/manifests/iphone_guidance_v2.json',
                'data/manifests/rag_models_v1.json', 'data/manifests/rag_policy_v2.json',
                'data/processed/iphone_guidance_v2/sections.jsonl']
            for name in files:
                target = destination / 'seed' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)

    def service_url(self, service, port):
        address = self.run('port', service, str(port), capture_output=True, text=True).stdout.strip()
        return 'http://' + address

    def urls(self):
        return {service: self.service_url(service, port) for service, port in [('app', 8501), ('api', 8000)]}

    def up(self, app_port=None, api_port=None):
        with self.locked():
            config = self.configure(app_port, api_port)
            try:
                subprocess.run(['docker', 'info', '--format', '{{.ServerVersion}}'], check=True, capture_output=True, timeout=20)
            except FileNotFoundError as error:
                raise ValueError('Install Docker Desktop or Docker Engine with Compose v2 first') from error
            except subprocess.SubprocessError as error:
                raise ValueError('Start Docker Desktop or Docker Engine, then run this command again') from error
            self.check_ports(config)
            self.prepare()
            self.run('config', '--quiet')
            for service in ('api', 'app', 'vision', 'rag'):
                self.run('build', service)
            # Discover the real API port before creating the browser-facing app.
            # Port 0 asks Docker to assign a port; it is never a usable handoff URL.
            self.run('up', '-d', '--wait', '--wait-timeout', '600', 'api')
            self.write_environment(config, self.service_url('api', 8000))
            self.run('up', '-d', '--wait', '--wait-timeout', '600', 'app')
            urls = self.urls()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for url in (urls['app'] + '/_stcore/health', urls['api'] + '/ready'):
                with opener.open(url, timeout=10) as response:
                    if response.status != 200:
                        raise ValueError('Local service readiness check failed')
            private_json(self.state / 'launch.json', {**urls, 'project': self.project, 'state': str(self.state)})
            print('Local application: ' + urls['app'])
            print('API documentation: ' + urls['api'] + '/docs')
            if os.getenv('GITHUB_ACTIONS'):
                for token in config['tokens'].values():
                    print('::add-mask::' + token)
            print('Demo access token: ' + config['tokens']['demo'])
            return urls

    def down(self, volumes=False):
        with self.locked():
            self.run('down', *(['--volumes'] if volumes else []))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['up', 'down', 'status', 'logs'], nargs='?', default='up')
    parser.add_argument('--project', default='ibb-local')
    parser.add_argument('--state-dir', type=Path)
    parser.add_argument('--app-port', type=int)
    parser.add_argument('--api-port', type=int)
    args = parser.parse_args()
    stack = LocalStack(args.state_dir or ROOT / '.cache/local' / args.project, args.project)
    try:
        if args.action == 'up':
            stack.up(args.app_port, args.api_port)
        elif args.action == 'down':
            stack.down()
        elif args.action == 'status':
            stack.run('ps')
        else:
            stack.run('logs', '--no-color', '--tail', '100')
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print('Local startup failed: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
