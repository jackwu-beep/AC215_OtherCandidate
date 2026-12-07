"""Apply a validated GKE release, check it, and restore the previous bundle on failure."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.k8s_render import load_config, validate

WORKLOADS = [('statefulset', 'qdrant'), *[('deployment', name) for name in ('rag', 'vision', 'api', 'worker', 'app', 'redirect')]]


def public_check(host, *, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urlopen('https://' + host + '/_stcore/health', timeout=15) as response:
                if response.status != 200:
                    raise ValueError('frontend_not_ready')
            with urlopen('https://' + host + '/outbound/health', timeout=15) as response:
                if json.load(response).get('service') != 'listing-redirect':
                    raise ValueError('public_redirect_not_ready')
            with urlopen('https://' + host + '/outbound', timeout=15) as response:
                if 'location.hash' not in response.read().decode():
                    raise ValueError('redirect_contract_missing')
            return {'https_verified': True, 'public_url': 'https://' + host}
        except Exception:
            if time.monotonic() >= deadline:
                raise RuntimeError('public_https_not_ready_check_certificate_and_dns') from None
            time.sleep(min(5, max(0, deadline - time.monotonic())))


def deploy(config, directory, *, run=subprocess.run, check_public=public_check, kubectl='kubectl'):
    directory = Path(directory)
    render = json.loads((directory / 'render.json').read_text())
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if (render.get('schema') != 'ibb-k8s-render-v1' or render.get('check_only') is not False
            or render.get('revision') != revision or render.get('project') != config['project']
            or render.get('namespace') != config['namespace']):
        raise ValueError('refusing check-only, stale or mismatched release manifests')
    bundle = (directory / 'bundle.yaml').read_text()
    if render.get('bundle_sha256') != hashlib.sha256(bundle.encode()).hexdigest():
        raise ValueError('rendered bundle was changed after validation')
    validate(list(yaml.safe_load_all(bundle)), config)
    record = {'schema': 'ibb-k8s-release-v1', 'revision': revision, 'project': config['project'],
              'namespace': config['namespace'], 'images': render['images'], 'successful': False,
              'rollback_attempted': False, 'rollback_successful': None}
    prefix = [kubectl, '--namespace', config['namespace']]
    def invoke(arguments, **kwargs):
        return run([*prefix, *arguments], check=True, text=True, **kwargs)
    def rollout():
        for kind, name in WORKLOADS:
            invoke(['rollout', 'status', kind + '/' + name, '--timeout=600s'])
    previous, mutated, stage = None, False, 'cluster_preflight'
    try:
        # Do not depend on the caller's current kubectl context.
        expected = f'gke_{config["project"]}_{config["region"]}_{config["cluster"]}'
        current = run([kubectl, 'config', 'current-context'], check=True, text=True, capture_output=True).stdout.strip()
        if current != expected:
            raise ValueError('kubectl context does not match the selected project/cluster')
        namespace = json.loads(invoke(['get', 'namespace', config['namespace'], '-o', 'json'], capture_output=True).stdout)
        if namespace.get('metadata', {}).get('labels', {}).get('app.kubernetes.io/part-of') != 'inspectbeforebuy':
            raise ValueError('namespace was not bootstrapped for this application')
        old = invoke(['get', 'configmap', 'ibb-release', '--ignore-not-found', '-o', 'json'], capture_output=True).stdout.strip()
        if old:
            previous = json.loads(old)['data']['bundle.yaml']
            validate(list(yaml.safe_load_all(previous)), config)
        stage = 'server_validation'
        invoke(['apply', '--server-side', '--field-manager=ibb-release', '--dry-run=server', '-f', '-'], input=bundle)
        stage = 'apply'
        mutated = True  # apply can partially succeed; every later failure needs rollback.
        invoke(['apply', '--server-side', '--field-manager=ibb-release', '-f', '-'], input=bundle)
        stage = 'rollout'
        rollout()
        stage = 'private_smoke'
        smoke = invoke(['exec', 'deployment/api', '-c', 'api', '--', 'python', '-m',
                        'inspectbeforebuy_api.kubernetes_check'], capture_output=True)
        report = json.loads(smoke.stdout.strip().splitlines()[-1])
        if not report.get('passed'):
            raise ValueError('private_cluster_smoke_failed')
        record['cluster_check'] = report
        stage = 'public_https'
        record.update(check_public(config['public_host']))
        published = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'ibb-release', 'namespace': config['namespace']},
                     'data': {'bundle.yaml': bundle, 'revision': revision, 'images.json': json.dumps(render['images'])}}
        stage = 'publish_receipt'
        invoke(['apply', '--server-side', '--field-manager=ibb-release', '-f', '-'], input=json.dumps(published))
        record['successful'] = True
    except Exception as error:
        record['error_type'] = type(error).__name__
        # Exception payloads from external commands are deliberately not copied into receipts.
        record['failure_stage'] = stage
        if mutated and previous:
            record['rollback_attempted'] = True
            try:
                invoke(['apply', '--server-side', '--field-manager=ibb-release', '-f', '-'], input=previous)
                rollout()
                prior = next(item for item in yaml.safe_load_all(previous) if item['kind'] == 'Ingress')
                check_public(prior['spec']['rules'][0]['host'])
                record['rollback_successful'] = True
            except Exception as rollback:
                record.update(rollback_successful=False, rollback_error_type=type(rollback).__name__)
        elif mutated:
            record['first_release_left_for_diagnosis'] = True
    finally:
        (directory / 'release.json').write_text(json.dumps(record, indent=2) + '\n')
        try:
            state = invoke(['get', 'deployments,statefulsets,pods,pvc,ingress,managedcertificates', '-o', 'json'], capture_output=True).stdout
            (directory / 'cluster-state.json').write_text(state)
        except Exception:
            pass
    print(json.dumps(record, indent=2))
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--apply', action='store_true', help='Publish only after cloud costs and initial setup are approved')
    args = parser.parse_args()
    config = load_config(args.config)
    if not args.apply:
        print(json.dumps({'apply': False, 'project': config['project'], 'cluster': config['cluster'], 'directory': str(args.directory)}))
        return 0
    with tempfile.TemporaryDirectory(prefix='ibb-kube-') as temporary:
        os.environ['KUBECONFIG'] = str(Path(temporary) / 'config')
        subprocess.run(['gcloud', '--project', config['project'], 'container', 'clusters', 'get-credentials',
                        config['cluster'], '--region', config['region']], check=True)
        return 0 if deploy(config, args.directory)['successful'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
