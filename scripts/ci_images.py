"""Cross-branch, private GHCR image reuse; read-only PRs use artifacts on misses."""
import argparse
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
from scripts.container_build import copy_input, fingerprint, image_matches, make_plan

RUNTIME = ('api', 'app', 'vision', 'rag')
KINDS = tuple('runtime-' + name for name in RUNTIME) + ('api-test', 'browser-test')


def repository_name(value):
    value = value.lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*/[a-z0-9_.-]+', value):
        raise ValueError('invalid GitHub repository name')
    return value


def specification(kind, directory, *, root=ROOT, repository=None):
    if kind not in KINDS:
        raise ValueError('unknown CI image kind')
    repository = repository_name(repository or os.environ['GITHUB_REPOSITORY'])
    directory, root = Path(directory), Path(root)
    if kind.startswith('runtime-'):
        service = kind.removeprefix('runtime-')
        item = make_plan(directory, root=root, services=[service])['services'][service]
    else:
        context = directory.resolve() / kind
        if context.exists():
            shutil.rmtree(context)
        context.mkdir(parents=True)
        role = 'api' if kind == 'api-test' else 'browser'
        dockerfile = Path('tools/ci/Dockerfile.' + role)
        copy_input(root / dockerfile, context / dockerfile)
        projects = ('services/api', 'services/app', 'tools/ci') if role == 'api' else ('tools/e2e',)
        for project in projects:
            for name in ('pyproject.toml', 'uv.lock', '.python-version'):
                path = root / project / name
                if path.exists():
                    copy_input(path, context / project / name)
        if role == 'api':
            for path in sorted((root / 'services/api').glob('requirements-*.txt')):
                copy_input(path, context / 'services/api' / path.name)
        key = fingerprint(context, platform='linux/amd64', build_args={})
        item = {'key': key, 'context': str(context), 'dockerfile': str(context / dockerfile),
                'image': 'ibb-ci-' + kind + ':' + key, 'build_args': {}}
    item.update(kind=kind, platform='linux/amd64',
                reference=f'ghcr.io/{repository}/{kind}:input-{item["key"]}',
                cache=f'ghcr.io/{repository}/build-cache:{kind}-amd64')
    return item


def registry_digest(reference):
    result = subprocess.run(['docker', 'buildx', 'imagetools', 'inspect', reference], capture_output=True, text=True)
    if result.returncode:
        error = result.stderr.lower()
        if any(marker in error for marker in ('unauthorized', 'denied', 'forbidden', 'authentication',
                'no such host', 'connection refused', 'timeout', 'certificate', 'tls handshake')):
            raise RuntimeError('registry lookup failed: ' + result.stderr[:1000])
        if any(marker in error for marker in ('manifest unknown', 'name unknown', 'no such manifest', ': not found')):
            return None
        raise RuntimeError('registry lookup failed: ' + result.stderr[:1000])
    found = re.search(r'^Digest:\s*(sha256:[a-f0-9]{64})\s*$', result.stdout, flags=re.M)
    if not found:
        raise ValueError('registry did not return an immutable manifest digest')
    return found[1]


def outputs(values):
    if os.getenv('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            for key, value in values.items():
                value = str(value)
                if '\n' in value:
                    output.write(f'{key}<<IBB_OUTPUT_VALUE\n{value}\nIBB_OUTPUT_VALUE\n')
                else:
                    output.write(f'{key}={value}\n')


def prepare(kind, directory, *, publish=False):
    item = specification(kind, directory)
    digest = registry_digest(item['reference'])
    outputs({'key': item['key'], 'context': item['context'], 'dockerfile': item['dockerfile'],
        'image': item['reference'] if publish else item['image'],
        'exists': str(bool(digest)).lower(), 'digest': digest or '',
        'build_args': '\n'.join(key + '=' + value for key, value in item['build_args'].items()),
        'cache_from': 'type=registry,ref=' + item['cache'] + ('' if publish else
                      '\ntype=gha,scope=ibb-ms5-' + kind),
        'cache_to': ('type=registry,ref=' + item['cache'] + ',mode=max,ignore-error=true' if publish else
                     'type=gha,scope=ibb-ms5-' + kind + ',mode=max,ignore-error=true')})
    return item


def record(kind, directory, output, *, digest='', publish=False, cache_hit=False):
    item = specification(kind, directory)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    registry = publish or cache_hit
    if registry:
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
            raise ValueError('published image requires a valid digest')
        reference = item['reference'].rsplit(':', 1)[0] + '@' + digest
        mode = 'registry'
    else:
        if not image_matches(item, item['platform']):
            raise ValueError('unpublished image has the wrong input label or platform')
        subprocess.run(['docker', 'save', '--output', str(output / 'image.tar'), item['image']], check=True)
        reference, mode = item['image'], 'archive'
    receipt = {'schema': 'ibb-ci-image-v1', 'kind': kind, 'key': item['key'],
        'platform': item['platform'], 'mode': mode, 'reference': reference, 'cache_hit': cache_hit}
    (output / 'image.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt))


def use(kind, directory, record_path):
    item = specification(kind, directory)
    record_path = Path(record_path)
    receipt = json.loads(record_path.read_text())
    if (receipt.get('schema') != 'ibb-ci-image-v1' or receipt.get('kind') != kind
            or receipt.get('key') != item['key'] or receipt.get('platform') != item['platform']):
        raise ValueError('image receipt does not match this checkout and platform')
    if receipt['mode'] == 'registry':
        expected_prefix = item['reference'].rsplit(':', 1)[0] + '@'
        reference = receipt['reference']
        if not reference.startswith(expected_prefix) or not re.fullmatch(r'sha256:[a-f0-9]{64}', reference[len(expected_prefix):]):
            raise ValueError('image receipt must pin this repository by digest')
        subprocess.run(['docker', 'pull', reference], check=True)
        subprocess.run(['docker', 'tag', reference, item['image']], check=True)
    elif receipt['mode'] == 'archive':
        archive = record_path.parent / 'image.tar'
        if not archive.is_file():
            raise ValueError('read-only build artifact is missing its image archive')
        subprocess.run(['docker', 'load', '--input', str(archive)], check=True)
    else:
        raise ValueError('unsupported image receipt mode')
    if not image_matches(item, item['platform']):
        raise ValueError('loaded image has the wrong input label or platform')
    outputs({'image': item['image']})
    return item, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('prepare', 'record', 'use', 'runtime'))
    parser.add_argument('--kind', choices=KINDS)
    parser.add_argument('--directory', type=Path, default=ROOT / '.cache/ci-images/contexts')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--record', type=Path)
    parser.add_argument('--records', type=Path)
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--cache-hit', action='store_true')
    parser.add_argument('--digest', default='')
    args = parser.parse_args()
    if args.command == 'runtime':
        if not args.records:
            parser.error('--records is required')
        results = []
        for service in RUNTIME:
            kind = 'runtime-' + service
            started = time.monotonic()
            item, receipt = use(kind, args.directory, args.records / kind / 'image.json')
            results.append({'service': service, 'image': item['image'], 'reference': receipt['reference'],
                'cache_hit': receipt['cache_hit'], 'mode': receipt['mode'],
                'load_seconds': round(time.monotonic() - started, 3)})
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(results, indent=2) + '\n')
    elif not args.kind:
        parser.error('--kind is required')
    elif args.command == 'prepare':
        prepare(args.kind, args.directory, publish=args.publish)
    elif args.command == 'record':
        if not args.output:
            parser.error('--output is required')
        record(args.kind, args.directory, args.output, digest=args.digest, publish=args.publish, cache_hit=args.cache_hit)
    else:
        if not args.record:
            parser.error('--record is required')
        use(args.kind, args.directory, args.record)


if __name__ == '__main__':
    main()
