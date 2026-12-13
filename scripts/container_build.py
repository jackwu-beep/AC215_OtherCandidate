"""Content-addressed runtime images shared by local startup, CI and releases.

Only files copied into a build context participate in its key. Commit IDs,
Compose project names, timestamps, tests and unrelated services do not.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SERVICES = ('api', 'app', 'vision', 'rag')
LABEL = 'io.inspectbeforebuy.build-input'
SCHEMA = 'ibb-runtime-v1'
IGNORE = shutil.ignore_patterns('.git', '.venv', 'venv', '__pycache__', '*.pyc', '.DS_Store',
    '.env', '.env.*', 'secrets', 'credentials*.json', 'service-account*.json', 'service_account*.json', '*.pem', '*.key')


def copy_input(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, destination, ignore=IGNORE)
    else:
        shutil.copy2(source, destination)


def stage(service, destination, root=ROOT):
    destination = Path(destination)
    if destination.exists():
        raise ValueError('build context must be a new directory')
    if service == 'vision':
        from scripts.deploy_vision import stage as stage_vision
        from scripts.ci_vision import candidate
        stage_vision(destination, root=root, candidate=candidate(root))
        return
    destination.mkdir(parents=True)
    if service == 'api':
        copy_input(root / '.dockerignore', destination / '.dockerignore')
        for name in ('Dockerfile', 'pyproject.toml', 'uv.lock', '.python-version',
                     'requirements-google-auth.txt', 'requirements-postgres.txt', 'requirements-iap.txt', 'src'):
            relative = Path('services/api') / name
            copy_input(root / relative, destination / relative)
        for name in ('contracts', 'config', 'scripts/connect_ebay_buyer.py'):
            copy_input(root / name, destination / name)
    elif service == 'app':
        for name in ('Dockerfile', '.dockerignore', 'pyproject.toml', 'uv.lock', '.python-version', 'src', '.streamlit'):
            copy_input(root / 'services/app' / name, destination / name)
    elif service == 'rag':
        for name in ('pyproject.toml', 'uv.lock', '.python-version', 'src'):
            copy_input(root / 'services/rag' / name, destination / name)
        copy_input(root / 'services/rag/Dockerfile.local', destination / 'Dockerfile')
        copy_input(root / 'scripts/download_model_assets.py', destination / 'download_model_assets.py')
        for name in ('config/rag_sources.json', 'data/manifests/iphone_guidance_v2.json',
                     'data/manifests/rag_models_v1.json', 'data/manifests/rag_policy_v2.json',
                     'data/processed/iphone_guidance_v2/sections.jsonl'):
            copy_input(root / name, destination / 'seed' / name)
    else:
        raise ValueError('unknown image service')


def fingerprint(context, *, platform, build_args):
    if platform not in ('linux/amd64', 'linux/arm64'):
        raise ValueError('unsupported container platform')
    digest = hashlib.sha256(json.dumps([SCHEMA, platform, build_args], sort_keys=True).encode())
    for path in sorted(Path(context).rglob('*')):
        if path.is_symlink():
            raise ValueError('staged build inputs must not contain symlinks')
        relative = path.relative_to(context).as_posix()
        if path.is_dir():
            digest.update(json.dumps(['directory', relative, path.stat().st_mode & 0o777]).encode())
            continue
        if not path.is_file():
            continue
        digest.update(json.dumps(['file', relative, path.stat().st_mode & 0o777,
                                  path.stat().st_size]).encode())
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
    return digest.hexdigest()


def make_plan(directory, *, root=ROOT, platform='linux/amd64', services=SERVICES):
    directory = Path(directory).resolve()
    # Contexts have no credentials. Recreate only our own named subdirectories.
    directory.mkdir(parents=True, exist_ok=True)
    images = {}
    for service in services:
        if service not in SERVICES:
            raise ValueError('unknown image service')
        context = directory / service
        if context.exists():
            shutil.rmtree(context)
        stage(service, context, root)
        args = {'IBB_WITH_POSTGRES': '1', 'IBB_WITH_IAP': '1'} if service == 'api' else {}
        key = fingerprint(context, platform=platform, build_args=args)
        images[service] = {'key': key, 'image': f'ibb-runtime-{service}:{key}', 'context': str(context),
            'dockerfile': str(context / ('services/api/Dockerfile' if service == 'api' else 'Dockerfile')),
            'build_args': args}
    return {'schema': SCHEMA, 'platform': platform, 'services': images}


def daemon_platform():
    value = subprocess.check_output(['docker', 'info', '--format', '{{.OSType}}/{{.Architecture}}'], text=True).strip()
    value = value.replace('/aarch64', '/arm64').replace('/x86_64', '/amd64')
    if value not in ('linux/amd64', 'linux/arm64'):
        raise ValueError('a Linux amd64 or arm64 Docker daemon is required')
    return value


def image_matches(item, platform):
    result = subprocess.run(['docker', 'image', 'inspect', item['image']], capture_output=True, text=True)
    if result.returncode:
        return False
    images = json.loads(result.stdout)
    return bool(len(images) == 1 and images[0].get('Config', {}).get('Labels', {}).get(LABEL) == item['key']
        and images[0].get('Os', '') + '/' + images[0].get('Architecture', '') == platform)


def build(plan, *, no_build=False):
    report = []
    for service, item in plan['services'].items():
        started = time.monotonic()
        reused = image_matches(item, plan['platform'])
        if not reused:
            if no_build:
                raise ValueError(f'{service}: matching prebuilt image missing; build or load the planned images first')
            command = ['docker', 'buildx', 'build', '--load', '--platform', plan['platform'],
                '--file', item['dockerfile'], '--tag', item['image'], '--label', LABEL + '=' + item['key']]
            for key, value in item['build_args'].items():
                command.extend(['--build-arg', key + '=' + value])
            subprocess.run([*command, item['context']], check=True)
            if not image_matches(item, plan['platform']):
                raise ValueError(f'{service}: built image does not match its input key or platform')
        row = {'service': service, 'image': item['image'], 'reused': reused,
               'seconds': round(time.monotonic() - started, 3)}
        report.append(row)
        print(json.dumps(row), flush=True)
    return report


def load_archives(plan, directory):
    for service, item in plan['services'].items():
        subprocess.run(['docker', 'load', '--input', str(Path(directory) / (service + '.tar'))], check=True)
        if not image_matches(item, plan['platform']):
            raise ValueError(f'{service}: cached image does not match the planned inputs or platform')


def registry_images(plan, registry):
    if not re.fullmatch(r'[a-z0-9.-]+-docker\.pkg\.dev/[a-z0-9_-]+/[a-z0-9_-]+', registry):
        raise ValueError('invalid Artifact Registry repository')
    result = {}
    for service in ('api', 'app'):
        item = plan['services'][service]
        image = registry + '/goals-' + service + ':build-' + item['key']
        response = subprocess.run(['gcloud', 'artifacts', 'docker', 'images', 'describe', image,
            '--format=value(image_summary.digest)', '--quiet'], capture_output=True, text=True)
        if response.returncode:
            # Authentication, network errors and denied access must never become a cache miss.
            if 'NOT_FOUND' not in response.stderr:
                raise RuntimeError('registry image lookup failed: ' + response.stderr[:1000])
            digest = ''
        else:
            digest = response.stdout.strip()
            if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
                raise ValueError('registry returned an invalid image digest')
        result[service] = {'image': image, 'digest': digest, 'exists': bool(digest)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('plan', 'load', 'registry'))
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--platform', default='linux/amd64')
    parser.add_argument('--service', choices=SERVICES, action='append')
    parser.add_argument('--archives', type=Path)
    parser.add_argument('--registry')
    args = parser.parse_args()
    if args.command == 'plan':
        if not args.directory:
            parser.error('--directory is required')
        plan = make_plan(args.directory, platform=args.platform, services=args.service or SERVICES)
        args.plan.parent.mkdir(parents=True, exist_ok=True)
        args.plan.write_text(json.dumps(plan, indent=2) + '\n')
        if os.getenv('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                for service, item in plan['services'].items():
                    for key in ('key', 'image', 'context', 'dockerfile'):
                        output.write(f'{service}_{key}={item[key]}\n')
        print(json.dumps({service: row['image'] for service, row in plan['services'].items()}, indent=2))
    else:
        plan = json.loads(args.plan.read_text())
        if args.command == 'load':
            if not args.archives:
                parser.error('--archives is required')
            load_archives(plan, args.archives)
        else:
            result = registry_images(plan, args.registry or '')
            if os.getenv('GITHUB_OUTPUT'):
                with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                    for service, item in result.items():
                        for key, value in item.items():
                            output.write(f'{service}_{key}={str(value).lower() if isinstance(value, bool) else value}\n')
            print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
