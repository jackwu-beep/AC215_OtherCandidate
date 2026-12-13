"""Stage, build and deploy the Vision prediction API to Cloud Run.

Without --apply this stages the build context and prints the gcloud commands without running them.
Only the active model (artifacts/vision/current.json) is copied, and every file is hash-checked first.
"""
import argparse
import hashlib
import json
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKBONE_LOCK = 'data/manifests/vision_backbone_v1.json'


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def stage(destination, root=ROOT, *, candidate=None):
    """Copy the Vision service and the active model into an empty build context and return the model manifest."""
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError('build context directory must be empty')
    if candidate is None:
        pointer = json.loads((root / 'artifacts/vision/current.json').read_text())
        model_dir = (root / pointer['model_dir']).resolve()
        if not model_dir.is_relative_to((root / 'artifacts/vision').resolve()):
            raise ValueError('model pointer is outside artifacts/vision')
        relative = model_dir.relative_to(root.resolve())
    else:
        model_dir, _ = candidate
        relative = Path('artifacts/vision/ci-candidate')
    manifest = json.loads((model_dir / 'manifest.json').read_text())
    schema = manifest.get('schema_version')
    if manifest.get('runtime_compatible') is False or schema not in ('vision-model-v1', 'vision-layer4-model-v1'):
        raise ValueError('unsupported serving model schema')
    if sha256(model_dir / 'classifier_head.pt') != manifest['head_sha256']:
        raise ValueError('classifier head does not match its manifest')
    lock = json.loads((root / BACKBONE_LOCK).read_text())
    if lock['sha256'] != manifest['backbone_sha256']:
        raise ValueError('model manifest and backbone lock disagree')
    model_files = ['manifest.json', 'classifier_head.pt']
    if schema == 'vision-layer4-model-v1':
        if not (model_dir / 'layer4.pt').is_file() or sha256(model_dir / 'layer4.pt') != manifest['layer4_sha256']:
            raise ValueError('layer4 does not match its manifest')
        model_files.append('layer4.pt')
    service = root / 'services/vision'
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(service / 'Dockerfile.cloudrun', destination / 'Dockerfile')
    shutil.copy2(root / 'scripts/download_model_assets.py', destination / 'download_model_assets.py')
    for name in ('pyproject.toml', 'uv.lock', '.python-version'):
        shutil.copy2(service / name, destination / name)
    shutil.copytree(service / 'src', destination / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    target = destination / 'model' / relative
    target.mkdir(parents=True)
    for name in model_files:
        shutil.copy2(model_dir / name, target / name)
    (destination / 'model/artifacts/vision/current.json').write_text(json.dumps({'model_dir': str(relative)}, indent=2) + '\n')
    (destination / 'model' / BACKBONE_LOCK).parent.mkdir(parents=True)
    shutil.copy2(root / BACKBONE_LOCK, destination / 'model' / BACKBONE_LOCK)
    return manifest


def commands(args, context, manifest):
    tag = args.tag or manifest['model_version']
    image = f'{args.region}-docker.pkg.dev/{args.project}/{args.repository}/vision:{tag}'
    prefix = ['gcloud', '--project', args.project]
    access = ['--allow-unauthenticated'] if args.public else ['--no-allow-unauthenticated']
    result = [
        prefix + ['builds', 'submit', str(context), '--tag', image],
        prefix + ['run', 'deploy', args.service, '--image', image, '--region', args.region, *access,
                  '--port', '8080', '--cpu', '2', '--memory', '2Gi', '--concurrency', '4',
                  '--min-instances', str(args.min_instances), '--max-instances', str(args.max_instances),
                  '--timeout', '60', '--cpu-boost',
                  '--labels', 'app=inspectbeforebuy,component=vision,model=' + manifest['model_version'].replace('.', '-')],
    ]
    for member in args.invoker:
        result.append(prefix + ['run', 'services', 'add-iam-policy-binding', args.service, '--region', args.region,
                                '--member', member, '--role', 'roles/run.invoker'])
    return image, result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True)
    parser.add_argument('--region', default='us-east1', help='same region as the team artifacts bucket')
    parser.add_argument('--repository', default='inspectbeforebuy', help='Artifact Registry Docker repository')
    parser.add_argument('--service', default='ibb-vision')
    parser.add_argument('--tag', help='image tag; defaults to the active model version')
    parser.add_argument('--public', action='store_true', help='allow unauthenticated calls (otherwise IAM only)')
    parser.add_argument('--invoker', action='append', default=[],
                        help='grant roles/run.invoker, e.g. user:tf@g.harvard.edu or serviceAccount:api@PROJECT.iam.gserviceaccount.com')
    parser.add_argument('--min-instances', type=int, default=0)
    parser.add_argument('--max-instances', type=int, default=2)
    parser.add_argument('--context-dir', help='keep the staged build context here instead of a temporary directory')
    parser.add_argument('--apply', action='store_true', help='run the commands; without it they are only printed')
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix='ibb-vision-build-') as temporary:
        context = Path(args.context_dir) if args.context_dir else Path(temporary)
        manifest = stage(context)
        image, steps = commands(args, context, manifest)
        print(f'Staged {manifest["model_version"]} into {context}')
        for command in steps:
            print(shlex.join(command))
            if args.apply:
                subprocess.run(command, check=True)
        if args.apply:
            url = subprocess.check_output(['gcloud', '--project', args.project, 'run', 'services', 'describe', args.service,
                                           '--region', args.region, '--format=value(status.url)'], text=True).strip()
            print('Deployed', image, 'at', url)
        else:
            print('Dry run only; add --apply to build and deploy.')


if __name__ == '__main__':
    main()
