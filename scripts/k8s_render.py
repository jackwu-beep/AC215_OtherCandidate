"""Render reviewed GKE manifests from nonsecret config and tested image digests."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ci_vision import candidate

SERVICES = ('api', 'app', 'vision', 'rag')
LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
PLACEHOLDER = r'(?<!\w)__([A-Z_]+)__(?!\w)'
SECRET_FILES = {'database-url', 'users', 'ebay-client-id', 'ebay-client-secret', 'llm-api-key', 'traceroot-key'}


def cluster_location(config):
    return config['zone'] if config.get('cluster_mode', 'autopilot') == 'standard' else config['region']


def location_flags(config):
    return ['--zone' if config.get('cluster_mode', 'autopilot') == 'standard' else '--region', cluster_location(config)]


def context_name(config):
    return f'gke_{config["project"]}_{cluster_location(config)}_{config["cluster"]}'


def load_config(path, *, allow_example=False):
    config = json.loads(Path(path).read_text())
    if config.get('schema') != 'ibb-gke-v1':
        raise ValueError('unsupported GKE configuration schema')
    for key in ('project', 'region', 'cluster', 'namespace', 'static_ip'):
        if not re.fullmatch(LABEL, config.get(key, '')):
            raise ValueError('invalid configuration field: ' + key)
    project, region = config['project'], config['region']
    if config.get('cluster_mode', 'autopilot') not in ('standard', 'autopilot'):
        raise ValueError('cluster_mode must be standard or autopilot')
    if config.get('cluster_mode') == 'standard':
        if not re.fullmatch(re.escape(region) + r'-[a-z]', config.get('zone', '')):
            raise ValueError('a single zone in the configured region is required')
        if config.get('node_count') != 1 or config.get('machine_type') != 'e2-standard-2':
            raise ValueError('the course Standard profile uses exactly one e2-standard-2 node')
    if config.get('resources_profile', 'full') not in ('demo', 'full'):
        raise ValueError('unsupported resource profile')
    if config.get('cluster_mode') == 'standard' and config.get('resources_profile') != 'demo':
        raise ValueError('the small course node requires the demo resource profile')
    if not isinstance(config.get('scaling_replicas', 3), int) or not 2 <= config.get('scaling_replicas', 3) <= 3:
        raise ValueError('course scaling uses two or three replicas')
    if not re.fullmatch(r'[0-9]{6,30}', config.get('project_number', '')):
        raise ValueError('the numeric GCP project identity is required')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', config.get('repository', '')):
        raise ValueError('invalid GitHub repository')
    if not re.fullmatch(re.escape(region + '-docker.pkg.dev/' + project + '/') + LABEL, config.get('registry', '')):
        raise ValueError('registry must belong to the configured project and region')
    for key in ('runtime_account', 'deployer_account'):
        if not re.fullmatch(LABEL + '@' + re.escape(project) + r'\.iam\.gserviceaccount\.com', config.get(key, '')):
            raise ValueError('service account must belong to the configured project: ' + key)
    if not re.fullmatch(re.escape(project + ':' + region + ':') + LABEL, config.get('sql_instance', '')):
        raise ValueError('Cloud SQL must match the selected project and region')
    if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]', config.get('bucket', '')):
        raise ValueError('invalid runtime bucket')
    host = config.get('public_host', '')
    if (len(host) > 253 or '.' not in host or any(not re.fullmatch(LABEL, part) for part in host.split('.'))
            or re.fullmatch(r'[0-9.]+', host)):
        raise ValueError('public_host must be a DNS hostname for a managed TLS certificate')
    if not allow_example and (host.endswith(('.example.com', '.example.org', '.invalid')) or host == 'example.com'):
        raise ValueError('replace the example hostname with your application DNS name')
    secrets = config.get('secrets', {})
    if not isinstance(config.get('worker_paused', True), bool):
        raise ValueError('worker_paused must be a boolean')
    if not {'database-url', 'users', 'ebay-client-id', 'ebay-client-secret'} <= set(secrets) or not set(secrets) <= SECRET_FILES:
        raise ValueError('required Secret Manager references are missing or unsupported')
    for value in secrets.values():
        if set(value) != {'name', 'version'} or not re.fullmatch(r'[A-Za-z0-9_-]{1,255}', value['name']) or not re.fullmatch(r'[1-9][0-9]*', value['version']):
            raise ValueError('secrets require names and pinned numeric versions, never payloads')
    return config


def repository_file(root, relative):
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('configuration inputs must be inside the checkout')
    return path


def model_environment(config, root=ROOT):
    data = json.loads(repository_file(root, config['model_config']).read_text())
    fields = r'LLM_(?:(?:GOAL|PLANNER|REVIEWER)_)?(?:PROVIDER|MODEL|BASE_URL|AUTH_MODE|GOOGLE_PROJECT|GOOGLE_REGION|TIMEOUT_SECONDS|MAX_OUTPUT_TOKENS|JSON_MODE|CALL_COST_CEILING_USD)'
    if not isinstance(data, dict) or any(not re.fullmatch(fields, key) or not isinstance(value, str)
            or not value.strip() or '\n' in value or '\r' in value for key, value in data.items()):
        raise ValueError('model config must contain supported nonsecret settings')
    data['LLM_GOOGLE_PROJECT'] = config['project']
    for role in ('GOAL', 'PLANNER', 'REVIEWER'):
        prefix = 'LLM_' + role + '_'
        provider = data.get(prefix + 'PROVIDER', data.get('LLM_PROVIDER'))
        auth = data.get(prefix + 'AUTH_MODE', data.get('LLM_AUTH_MODE'))
        if not data.get(prefix + 'MODEL', data.get('LLM_MODEL')) or provider in (None, 'offline'):
            raise ValueError('each cloud model role must be configured for live operation')
        if provider == 'vertex' and auth != 'metadata':
            raise ValueError('Vertex on GKE requires workload identity metadata auth')
        if provider != 'vertex' and 'llm-api-key' not in config['secrets']:
            raise ValueError('API-key models require a Secret Manager llm-api-key reference')
    return data


def substitute(value, replacements):
    if isinstance(value, dict):
        return {key: substitute(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [substitute(item, replacements) for item in value]
    if isinstance(value, str):
        def replace(match):
            if match[1] not in replacements:
                raise ValueError('unknown manifest placeholder: ' + match[1])
            return replacements[match[1]]
        return re.sub(PLACEHOLDER, replace, value)
    return value


def render(config, images, revision, *, root=ROOT):
    if not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError('full source commit required')
    if images.get('schema') != 'ibb-k8s-images-v1' or images.get('revision') != revision or set(images.get('images', {})) != set(SERVICES):
        raise ValueError('images must be a complete receipt for the tested source revision')
    for name, reference in images['images'].items():
        if not re.fullmatch(re.escape(config['registry'] + '/k8s-' + name) + r'@sha256:[a-f0-9]{64}', reference):
            raise ValueError('images must pin the expected Artifact Registry repository by digest: ' + name)
    models = model_environment(config, root)
    bundle = candidate(root)
    vision = bundle[1] if bundle else json.loads(repository_file(root, config['vision_manifest']).read_text())
    config_hash = hashlib.sha256(json.dumps({'config': config, 'models': models, 'vision': vision}, sort_keys=True).encode()).hexdigest()
    replacements = {'PROJECT': config['project'], 'REGION': config['region'], 'NAMESPACE': config['namespace'],
        'RUNTIME_ACCOUNT': config['runtime_account'], 'SQL_INSTANCE': config['sql_instance'], 'GCS_BUCKET': config['bucket'],
        'PUBLIC_HOST': config['public_host'], 'STATIC_IP': config['static_ip'], 'CODE_REF': revision, 'CONFIG_HASH': config_hash,
        **{name.upper() + '_IMAGE': reference for name, reference in images['images'].items()}}
    objects = []
    for path in sorted((Path(root) / 'deploy/k8s/base').glob('*.yaml')):
        if path.name != 'kustomization.yaml':
            objects.extend(substitute(item, replacements) for item in yaml.safe_load_all(path.read_text()) if item)
    for item in objects:
        if item['kind'] == 'ConfigMap' and item['metadata']['name'] == 'ibb-runtime':
            item['data'].update(models, IBB_GOAL_VISION_MANIFEST_JSON=json.dumps(vision, separators=(',', ':')))
            item['data']['IBB_GOAL_WORKER_PAUSED'] = '1' if config.get('worker_paused', True) else '0'
        if item['kind'] == 'SecretProviderClass':
            selected = {key: value for key, value in config['secrets'].items()
                        if item['metadata']['name'] != 'ibb-worker-secrets' or key != 'users'}
            item['spec']['parameters']['secrets'] = yaml.safe_dump([
                {'resourceName': f'projects/{config["project"]}/secrets/{value["name"]}/versions/{value["version"]}', 'path': key}
                for key, value in selected.items()], sort_keys=False)
    if config.get('resources_profile') == 'demo':
        apply_demo_profile(objects)
    validate(objects, config)
    return objects


def apply_demo_profile(objects):
    """Low-traffic single-node course deployment; no extra surge Pods on updates."""
    sizes = {'api': ('100m', '384Mi', '1', '768Mi'), 'worker': ('100m', '512Mi', '1', '1Gi'),
             'app': ('100m', '256Mi', '1', '512Mi'), 'redirect': ('25m', '96Mi', '250m', '128Mi'),
             'vision': ('100m', '512Mi', '1', '1Gi'), 'rag': ('200m', '1Gi', '1', '2Gi'),
             'qdrant': ('50m', '128Mi', '500m', '512Mi'),
             'cloud-sql-proxy': ('25m', '64Mi', '250m', '128Mi'),
             'index-guidance': ('200m', '1Gi', '1', '2Gi')}
    for item in objects:
        if item['kind'] not in ('Deployment', 'StatefulSet'):
            continue
        if item['kind'] == 'Deployment':
            item['spec']['strategy'] = {'type': 'Recreate'}
        pod = item['spec']['template']['spec']
        for container in pod['containers'] + pod.get('initContainers', []):
            cpu, memory, limit_cpu, limit_memory = sizes[container['name']]
            container['resources']['requests'].update(cpu=cpu, memory=memory)
            container['resources']['limits'].update(cpu=limit_cpu, memory=limit_memory)
            if container['name'] in ('vision', 'rag', 'index-guidance'):
                variables = {entry['name']: entry for entry in container.get('env', [])}
                for name in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
                    variables[name] = {'name': name, 'value': '1'}
                container['env'] = list(variables.values())


def validate(objects, config):
    seen = set()
    for item in objects:
        identity = (item['kind'], item['metadata']['name'])
        if identity in seen or item['metadata'].get('namespace') != config['namespace']:
            raise ValueError('duplicate resource or namespace mismatch')
        seen.add(identity)
        if re.search(PLACEHOLDER, json.dumps(item)):
            raise ValueError('unresolved manifest placeholder')
        if item['kind'] == 'Secret':
            raise ValueError('secret payloads must never enter a rendered release')
        if item['kind'] in ('Deployment', 'StatefulSet'):
            spec = item['spec']
            pod = spec['template']['spec']
            if any(spec['template']['metadata']['labels'].get(k) != v for k, v in spec['selector']['matchLabels'].items()):
                raise ValueError('workload selector does not match pod labels')
            for container in pod['containers']:
                if not all(key in container for key in ('resources', 'startupProbe', 'readinessProbe', 'livenessProbe')):
                    raise ValueError('every application container needs resources and probes')
            if item['metadata']['name'] in ('api', 'worker'):
                if not any(c.get('restartPolicy') == 'Always' and c['name'] == 'cloud-sql-proxy' for c in pod.get('initContainers', [])):
                    raise ValueError('Cloud SQL must start first and stop after the application')
    for name in ('api', 'worker', 'app', 'redirect', 'vision', 'rag'):
        if ('Deployment', name) not in seen:
            raise ValueError('required deployment missing: ' + name)
    if ('StatefulSet', 'qdrant') not in seen or ('Ingress', 'ibb-public') not in seen:
        raise ValueError('persistent retrieval and public ingress are required')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--images', type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--check-only', action='store_true', help='Offline template check with fake digests and example hostname; never deploy this output')
    args = parser.parse_args()
    config = load_config(args.config, allow_example=args.check_only)
    revision = args.revision or subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if args.check_only:
        images = {'schema': 'ibb-k8s-images-v1', 'revision': revision,
                  'images': {name: config['registry'] + '/k8s-' + name + '@sha256:' + '0'*64 for name in SERVICES}}
    elif not args.images:
        parser.error('--images is required for deployment manifests')
    else:
        images = json.loads(args.images.read_text())
    if args.output.exists():
        parser.error('choose a new output directory; existing release evidence is preserved')
    objects = render(config, images, revision)
    args.output.mkdir(parents=True)
    bundle = yaml.safe_dump_all(objects, sort_keys=False)
    (args.output / 'bundle.yaml').write_text(bundle)
    (args.output / 'render.json').write_text(json.dumps({'schema': 'ibb-k8s-render-v1', 'revision': revision,
        'check_only': args.check_only, 'project': config['project'], 'namespace': config['namespace'],
        'public_url': 'https://' + config['public_host'], 'images': images['images'], 'resources': len(objects),
        'bundle_sha256': hashlib.sha256(bundle.encode()).hexdigest()}, indent=2) + '\n')
    print(json.dumps({'rendered_resources': len(objects), 'check_only': args.check_only, 'output': str(args.output)}))


if __name__ == '__main__':
    main()
