"""Copy CI-tested registry digests to Artifact Registry without rebuilding."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ci_images import specification
from scripts.k8s_render import SERVICES, load_config


def sources(records, repository, *, root=ROOT, contexts=None):
    result = {}
    contexts = contexts or Path(root) / '.cache/k8s-image-contexts'
    for name in SERVICES:
        kind = 'runtime-' + name
        expected = specification(kind, contexts, root=root, repository=repository)
        receipt = json.loads((Path(records) / ('ci-image-' + kind) / 'image.json').read_text())
        if (receipt.get('schema') != 'ibb-ci-image-v1' or receipt.get('mode') != 'registry'
                or receipt.get('key') != expected['key'] or receipt.get('kind') != kind
                or receipt.get('platform') != 'linux/amd64'):
            raise ValueError('CI image receipt does not match this checkout: ' + name)
        prefix = expected['reference'].rsplit(':', 1)[0] + '@'
        reference = receipt.get('reference', '')
        if not re.fullmatch(re.escape(prefix) + r'sha256:[a-f0-9]{64}', reference):
            raise ValueError('CI receipt must pin the source repository by digest: ' + name)
        result[name] = reference
    return result


def mirror(config, references, revision, *, run=subprocess.run):
    if not re.fullmatch(r'[a-f0-9]{40}', revision) or set(references) != set(SERVICES):
        raise ValueError('complete image set and source revision required')
    with tempfile.TemporaryDirectory(prefix='ibb-registry-') as directory:
        auth = str(Path(directory) / 'auth.json')
        token = run(['gcloud', '--project', config['project'], 'auth', 'print-access-token'],
                    capture_output=True, text=True, check=True).stdout.strip()
        if not token or not os.getenv('GH_TOKEN'):
            raise ValueError('short-lived source and destination registry credentials required')
        for registry, username, password in [('ghcr.io', os.environ['GITHUB_ACTOR'], os.environ['GH_TOKEN']),
                (config['registry'].split('/')[0], 'oauth2accesstoken', token)]:
            run(['skopeo', 'login', '--authfile', auth, '--username', username, '--password-stdin', registry],
                input=password, text=True, check=True, capture_output=True)
        images = {}
        for name, reference in references.items():
            digest = reference.rsplit('@', 1)[1]
            destination = config['registry'] + '/k8s-' + name
            run(['skopeo', 'copy', '--authfile', auth, '--all', '--preserve-digests',
                 'docker://' + reference, 'docker://' + destination + ':' + revision], check=True)
            observed = run(['skopeo', 'inspect', '--authfile', auth, '--format', '{{.Digest}}',
                            'docker://' + destination + '@' + digest], capture_output=True, text=True, check=True).stdout.strip()
            if observed != digest:
                raise ValueError('destination image digest changed during transfer: ' + name)
            images[name] = destination + '@' + digest
    return {'schema': 'ibb-k8s-images-v1', 'revision': revision, 'images': images}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--records', required=True, type=Path)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    config = load_config(args.config)
    if args.repository.lower() != config['repository'].lower():
        raise ValueError('CI source repository differs from the configured deployment repository')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    result = mirror(config, sources(args.records, args.repository), revision)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    main()
