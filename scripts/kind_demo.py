"""Deploy the offline demo to a dedicated kind cluster and record real scaling checks."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ci_vision import candidate, revision
from scripts.container_build import build, daemon_platform, make_plan

CLUSTER = 'ibb-ms5-check'
NAMESPACE = 'ibb-demo'
QDRANT = 'qdrant/qdrant@sha256:0fb8897412abc81d1c0430a899b9a81eb8328aa634e7242d1bc804c1fe8fe863'


def resources(images, pin):
    password = secrets.token_hex(24)
    credentials = {'POSTGRES_PASSWORD': password, 'IBB_GOAL_USER_TOKENS': json.dumps({'demo': secrets.token_urlsafe(32)}),
                   'IBB_DATABASE_URL': 'postgresql://postgres:' + password + '@db/inspectbeforebuy'}
    yield {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'demo'}, 'stringData': credentials}
    for name, port, path, settings in [
        ('db', 5432, None, {'POSTGRES_DB': 'inspectbeforebuy'}),
        ('qdrant', 6333, '/readyz', {}),
        ('rag', 8001, '/ready', {'RAG_ROOT': '/workspace', 'QDRANT_URL': 'http://qdrant:6333'}),
        ('vision', 8080, '/ready', {'OMP_NUM_THREADS': '2', 'MKL_NUM_THREADS': '2'}),
        ('api', 8000, '/ready', {'IBB_LOCAL_DEMO': '1', 'IBB_ENV_FILE': '/dev/null', 'LLM_PROVIDER': 'offline',
                                'IBB_GOAL_AUTH_MODE': 'token', 'IBB_GOAL_SELLER_CONNECTOR': 'disabled',
                                'WEB_SEARCH_PROVIDER': 'disabled', 'XHS_RETRIEVAL_ENABLED': '0',
                                'RAG_URL': 'http://rag:8001', 'VISION_URL': 'http://vision:8080',
                                'IBB_GOAL_VISION_MANIFEST_JSON': json.dumps(pin)}),
        ('app', 8501, '/_stcore/health', {'IBB_GOALS_UI': '1', 'API_URL': 'http://api:8000',
                                       'GOALS_PUBLIC_API_URL': 'http://127.0.0.1:18090'}),
    ]:
        labels = {'app': name}
        yield {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': name},
               'spec': {'selector': labels, 'ports': [{'port': port}]}}
        env = [{'name': key, 'value': value} for key, value in settings.items()]
        for key in credentials:
            if (name == 'db' and key == 'POSTGRES_PASSWORD') or (name == 'api' and key.startswith('IBB_')):
                env.append({'name': key, 'valueFrom': {'secretKeyRef': {'name': 'demo', 'key': key}}})
        probe = {'httpGet': {'path': path, 'port': port}} if path else {'tcpSocket': {'port': port}}
        container = {'name': name, 'image': images[name], 'imagePullPolicy': 'Never', 'env': env,
                     'readinessProbe': dict(probe, periodSeconds=3, timeoutSeconds=5)}
        spec = {'containers': [container], 'automountServiceAccountToken': False, 'enableServiceLinks': False}
        if name == 'api':
            spec['initContainers'] = [{'name': 'wait-db', 'image': images['db'], 'imagePullPolicy': 'Never',
                                      'command': ['sh', '-c', 'until pg_isready -h db -U postgres; do sleep 2; done']}]
            container['command'] = ['uvicorn', 'inspectbeforebuy_api.local_entry:app', '--host', '0.0.0.0',
                                    '--port', '8000', '--no-access-log']
        if name == 'rag':
            container['volumeMounts'] = [{'name': 'index', 'mountPath': '/workspace'}]
            spec['volumes'] = [{'name': 'index', 'emptyDir': {}}]
            spec['initContainers'] = [{**{k: v for k, v in container.items() if k != 'readinessProbe'},
                                      'name': 'index-guidance', 'command': ['python', '-m', 'inspectbeforebuy_rag.local_bootstrap']}]
        yield {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': name},
               'spec': {'replicas': 1, 'selector': {'matchLabels': labels},
                        'template': {'metadata': {'labels': labels}, 'spec': spec}}}


def load(images, platform):
    subprocess.run(['docker', 'pull', 'postgres:15-alpine'], check=True)
    subprocess.run(['docker', 'pull', QDRANT], check=True)
    subprocess.run(['docker', 'tag', QDRANT, images['qdrant']], check=True)
    # Docker Desktop may only store one platform of a multi-arch manifest.
    for image in images.values():
        with subprocess.Popen(['docker', 'save', '--platform', platform, image], stdout=subprocess.PIPE) as source:
            subprocess.run(['docker', 'exec', '-i', CLUSTER + '-control-plane', 'ctr', '-n', 'k8s.io',
                            'images', 'import', '--platform', platform, '-'], stdin=source.stdout, check=True)
            if source.wait():
                raise RuntimeError('image export failed')


def demo(output, *, no_build=False, preloaded=False):
    verified = candidate(ROOT)
    if not verified:
        raise ValueError('IBB_CI_VISION_BUNDLE must reference the gated model')
    _, pin = verified
    command = ['kubectl', '--context', 'kind-' + CLUSTER, '-n', NAMESPACE]

    def kube(*args, body=None):
        return subprocess.check_output([*command, *args], input=body, text=True).strip()

    if kube('get', 'namespace', NAMESPACE, '--ignore-not-found', '-o', 'name'):
        raise ValueError('demo namespace already exists, refusing to replace it')
    platform = daemon_platform()
    with tempfile.TemporaryDirectory() as tmp:
        plan = make_plan(tmp, platform=platform)
        build(plan, no_build=no_build)
    images = {k: item['image'] for k, item in plan['services'].items()}
    images.update(db='postgres:15-alpine', qdrant='ibb-ms5-qdrant:v1.15.5')
    if not preloaded:
        load(images, platform)
    kube('create', 'namespace', NAMESPACE)
    kube('create', '-f', '-', body=json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': list(resources(images, pin))}))
    report = {'revision': revision(ROOT), 'platform': platform, 'context': command[2], 'namespace': NAMESPACE,
              'profile': 'local fixtures, temporary storage', 'model': pin, 'images': images, 'steps': []}
    for name in images:
        print(kube('rollout', 'status', 'deployment/' + name, '--timeout=300s'), flush=True)
    # Probe through cluster DNS from the API container. Never export the token.
    probe = """import json, os, httpx
with httpx.Client(timeout=10, trust_env=False) as client:
    for url in ['http://app:8501/_stcore/health','http://api:8000/ready','http://rag:8001/ready','http://vision:8080/ready']:
        response = client.get(url)
        response.raise_for_status()
        if 'vision:' in url:
            print(response.json()['model_version'])
    token = json.loads(os.environ['IBB_GOAL_USER_TOKENS'])['demo']
    client.get('http://api:8000/v1/me',headers={'X-IBB-User-Token':token}).raise_for_status()
"""
    if kube('exec', 'deployment/api', '--', 'python', '-c', probe) != pin['model_version']:
        raise ValueError('unexpected deployed model')
    report['checks'] = ['app', 'api', 'authenticated /v1/me', 'rag', 'vision model version']
    try:
        for index, replicas in enumerate([1, 2, 1]):
            args = ['scale', 'deployment/vision', '--replicas=' + str(replicas)]
            if index:
                kube(*args)
            rollout = kube('rollout', 'status', 'deployment/vision', '--timeout=180s')
            status = json.loads(kube('get', 'deployment/vision', '-o', 'json'))['status']
            if status.get('readyReplicas') != replicas:
                raise RuntimeError('unexpected ready replica count')
            entry = {'at': datetime.now(timezone.utc).isoformat(), 'ready': replicas, 'rollout': rollout,
                     'command': ' '.join(command + (args if index else ['get', 'deployment/vision']))}
            report['steps'].append(entry)
            print(json.dumps(entry))
    finally:
        if len(report['steps']) < 3:
            kube('scale', 'deployment/vision', '--replicas=1')
            kube('rollout', 'status', 'deployment/vision', '--timeout=180s')
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--no-build', action='store_true')
    parser.add_argument('--preloaded', action='store_true')
    args = parser.parse_args()
    demo(args.output, no_build=args.no_build, preloaded=args.preloaded)
