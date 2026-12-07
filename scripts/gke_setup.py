"""Reviewable GKE setup plan. Provisioning requires explicit resource-cost approval."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.k8s_render import load_config, location_flags


def plan(config):
    project, region = config['project'], config['region']
    prefix = ['gcloud', '--project', project]
    node_name = 'ibb-gke-node'
    node = node_name + '@' + project + '.iam.gserviceaccount.com'
    operations = []
    def add(name, command, *, exists=None, charge=False):
        operations.append({'name': name, 'command': command, 'exists': exists, 'may_create_billable_resources': charge})
    add('enable-required-apis', prefix + ['services', 'enable', 'container.googleapis.com', 'compute.googleapis.com',
        'secretmanager.googleapis.com', 'sqladmin.googleapis.com', 'artifactregistry.googleapis.com',
        'iam.googleapis.com', 'iamcredentials.googleapis.com', 'sts.googleapis.com'])
    add('node-service-account', prefix + ['iam', 'service-accounts', 'create', node_name],
        exists=prefix + ['iam', 'service-accounts', 'describe', node])
    add('node-system-permissions', prefix + ['projects', 'add-iam-policy-binding', project, '--member', 'serviceAccount:' + node,
        '--role', 'roles/container.defaultNodeServiceAccount', '--condition=None'])
    add('node-image-pulls', prefix + ['artifacts', 'repositories', 'add-iam-policy-binding', config['registry'].rsplit('/', 1)[1],
        '--location', region, '--member', 'serviceAccount:' + node, '--role', 'roles/artifactregistry.reader'])
    deployer_name = config['deployer_account'].split('@', 1)[0]
    add('gke-deployer-identity', prefix + ['iam', 'service-accounts', 'create', deployer_name],
        exists=prefix + ['iam', 'service-accounts', 'describe', config['deployer_account']])
    pool_name, provider_name = 'ibb-gke-github', 'github-gke'
    pool = f'projects/{config["project_number"]}/locations/global/workloadIdentityPools/{pool_name}'
    mapping = 'google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref,attribute.workflow_ref=assertion.workflow_ref'
    repository = config['repository']
    conditions = [f"(assertion.ref == 'refs/heads/{branch}' && assertion.workflow_ref == '{repository}/.github/workflows/pr-checks.yml@refs/heads/{branch}')"
                  for branch in ('main', 'milestone5')]
    condition = f"assertion.repository == '{repository}' && (" + ' || '.join(conditions) + ')'
    add('gke-github-identity-pool', prefix + ['iam', 'workload-identity-pools', 'create', pool_name, '--location=global', '--display-name=IBB GKE GitHub'],
        exists=prefix + ['iam', 'workload-identity-pools', 'describe', pool_name, '--location=global'])
    add('gke-github-oidc-provider', prefix + ['iam', 'workload-identity-pools', 'providers', 'create-oidc', provider_name,
        '--workload-identity-pool=' + pool_name, '--location=global', '--issuer-uri=https://token.actions.githubusercontent.com',
        '--attribute-mapping=' + mapping, '--attribute-condition=' + condition],
        exists=prefix + ['iam', 'workload-identity-pools', 'providers', 'describe', provider_name, '--workload-identity-pool=' + pool_name, '--location=global'])
    add('gke-github-federation', prefix + ['iam', 'service-accounts', 'add-iam-policy-binding', config['deployer_account'],
        '--member=principalSet://iam.googleapis.com/' + pool + '/attribute.repository/' + repository,
        '--role=roles/iam.workloadIdentityUser', '--condition=None'])
    add('gke-deployer-image-publish', prefix + ['artifacts', 'repositories', 'add-iam-policy-binding', config['registry'].rsplit('/', 1)[1],
        '--location', region, '--member', 'serviceAccount:' + config['deployer_account'], '--role', 'roles/artifactregistry.writer'])
    for role in ('api', 'worker'):
        add(role + '-workload-identity', prefix + ['iam', 'service-accounts', 'add-iam-policy-binding', config['runtime_account'],
            '--member', f'serviceAccount:{project}.svc.id.goog[{config["namespace"]}/ibb-{role}]', '--role', 'roles/iam.workloadIdentityUser', '--condition=None'])
    add('github-deployer', prefix + ['projects', 'add-iam-policy-binding', project, '--member', 'serviceAccount:' + config['deployer_account'],
        '--role', 'roles/container.developer', '--condition=None'])
    standard = config.get('cluster_mode', 'autopilot') == 'standard'
    cluster_name = 'standard-cluster' if standard else 'autopilot-cluster'
    if standard:
        create = prefix + ['container', 'clusters', 'create', config['cluster'], *location_flags(config),
            '--num-nodes=1', '--node-locations=' + config['zone'], '--machine-type=' + config['machine_type'], '--disk-type=pd-standard', '--disk-size=30',
            '--enable-ip-alias', '--enable-dataplane-v2', '--workload-pool=' + project + '.svc.id.goog',
            '--workload-metadata=GKE_METADATA', '--scopes=https://www.googleapis.com/auth/cloud-platform',
            '--max-surge-upgrade=0', '--max-unavailable-upgrade=1']
    else:
        create = prefix + ['container', 'clusters', 'create-auto', config['cluster'], *location_flags(config)]
    add(cluster_name, create + ['--release-channel', 'regular', '--enable-secret-manager', '--service-account', node, '--quiet'],
        exists=prefix + ['container', 'clusters', 'describe', config['cluster'], *location_flags(config)], charge=True)
    add('global-public-ip', prefix + ['compute', 'addresses', 'create', config['static_ip'], '--global', '--ip-version=IPV4', '--network-tier=PREMIUM'],
        exists=prefix + ['compute', 'addresses', 'describe', config['static_ip'], '--global'], charge=True)
    # Create the Workload Identity pool before granting Kubernetes SA impersonation.
    cluster = next(item for item in operations if item['name'] == cluster_name)
    operations.remove(cluster)
    operations.insert(4, cluster)
    return {'schema': 'ibb-gke-setup-v1', 'project': project, 'region': region, 'cluster': config['cluster'],
            'operations': operations, 'reuses': {'sql_instance': config['sql_instance'], 'bucket': config['bucket'],
                'runtime_account': config['runtime_account'], 'secrets': sorted(v['name'] for v in config['secrets'].values())},
            'cluster_mode': config.get('cluster_mode', 'autopilot'),
            'compute': {'nodes': 1, 'machine_type': config['machine_type'], 'autoscaling': False} if standard else {'billing': 'Pod requests'},
            'additional_billable_resources_on_application_deploy': ['One fixed GKE node and 30 GiB boot disk' if standard else 'Autopilot Pod CPU/RAM/ephemeral storage',
                'HTTPS load balancer and forwarding rules', '20 GiB persistent disks', 'registry storage, logs and network usage'],
            'paid_model_calls_during_setup': 0, 'requires_resource_cost_approval': True}


def provision(config, *, approved=False, run=subprocess.run, checkpoint=None):
    if not approved:
        raise ValueError('explicit approval of new resource costs is required before provisioning')
    dependencies = preflight(config, run=run, dependencies_only=True)
    if not dependencies['successful']:
        raise RuntimeError('existing database, bucket, identities, registry and secret versions must pass preflight before creating resources')
    record = {'project': config['project'], 'actions': [], 'successful': False}
    def save():
        if checkpoint:
            checkpoint(record)
    save()
    for operation in plan(config)['operations']:
        if operation['exists']:
            found = run(operation['exists'], capture_output=True, text=True)
            if found.returncode == 0:
                record['actions'].append({'name': operation['name'], 'action': 'reused'})
                save()
                continue
            if 'NOT_FOUND' not in found.stderr:
                raise RuntimeError('resource inventory failed; nothing new will be created for ' + operation['name'])
        record['current_operation'] = operation['name']
        save()
        run(operation['command'], check=True)
        record['actions'].append({'name': operation['name'], 'action': 'applied'})
        save()
    record['current_operation'] = 'namespace-bootstrap'
    save()
    with tempfile.TemporaryDirectory(prefix='ibb-bootstrap-') as directory:
        environment = {**os.environ, 'KUBECONFIG': str(Path(directory) / 'config')}
        run(['gcloud', '--project', config['project'], 'container', 'clusters', 'get-credentials', config['cluster'],
             *location_flags(config)], check=True, env=environment)
        namespace = {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': config['namespace'],
                     'labels': {'app.kubernetes.io/part-of': 'inspectbeforebuy'}}}
        run(['kubectl', 'apply', '-f', '-'], input=json.dumps(namespace), text=True, check=True, env=environment)
    record['github_repository_variables'] = {'GKE_WIF_PROVIDER': f'projects/{config["project_number"]}/locations/global/workloadIdentityPools/ibb-gke-github/providers/github-gke',
        'IBB_GKE_CONFIG': 'deploy/k8s/course.json', 'IBB_GKE_DEPLOY_ENABLED': 'false'}
    record['successful'] = True
    save()
    return record


def preflight(config, *, run=subprocess.run, dependencies_only=False):
    prefix = ['gcloud', '--project', config['project']]
    commands = [('project', prefix + ['projects', 'describe', config['project']]),
                ('cluster', prefix + ['container', 'clusters', 'describe', config['cluster'], *location_flags(config)]),
                ('database', prefix + ['sql', 'instances', 'describe', config['sql_instance'].rsplit(':', 1)[1]]),
                ('bucket', prefix + ['storage', 'buckets', 'describe', 'gs://' + config['bucket']]),
                ('public_ip', prefix + ['compute', 'addresses', 'describe', config['static_ip'], '--global'])]
    commands.extend(('secret_version_' + key, prefix + ['secrets', 'versions', 'describe', value['version'], '--secret', value['name']])
                    for key, value in config['secrets'].items())
    commands.extend((key, prefix + ['iam', 'service-accounts', 'describe', config[key]])
                    for key in ('runtime_account', 'deployer_account'))
    commands.append(('registry', prefix + ['artifacts', 'repositories', 'describe', config['registry'].rsplit('/', 1)[1], '--location', config['region']]))
    if dependencies_only:
        commands = [(name, command) for name, command in commands if name not in ('cluster', 'public_ip', 'deployer_account')]
    reports, values = [], {}
    for name, command in commands:
        result = run([*command, '--format=json'], capture_output=True, text=True)
        if result.returncode:
            reports.append({'check': name, 'passed': False, 'reason': 'resource_missing_or_access_unavailable'})
            continue
        value = json.loads(result.stdout)
        values[name] = value
        reports.append({'check': name, 'passed': not name.startswith('secret_version_') or value.get('state') == 'ENABLED'})
    cluster = values.get('cluster', {})
    if 'project' in values:
        reports.append({'check': 'project_number_matches', 'passed': str(values['project'].get('projectNumber')) == config['project_number']})
    if cluster:
        version = tuple(int(part) for part in cluster.get('currentMasterVersion', '0.0').split('-')[0].split('.')[:2])
        reports.append({'check': 'native_sidecars', 'passed': version >= (1, 33)})
        reports.append({'check': 'secret_manager_addon', 'passed': cluster.get('secretManagerConfig', {}).get('enabled') is True})
        if config.get('cluster_mode') == 'standard':
            pools = cluster.get('nodePools', [])
            reports.append({'check': 'single_small_standard_pool', 'passed': not cluster.get('autopilot', {}).get('enabled')
                and len(pools) == 1 and pools[0].get('config', {}).get('machineType') == config['machine_type']
                and not pools[0].get('autoscaling', {}).get('enabled', False)
                and not cluster.get('autoscaling', {}).get('enableNodeAutoprovisioning', False)})
    database = values.get('database', {})
    if database:
        reports.append({'check': 'postgres_running', 'passed': database.get('state') == 'RUNNABLE' and database.get('databaseVersion', '').startswith('POSTGRES')})
        reports.append({'check': 'proxy_public_ip_available', 'passed': any(i.get('type') == 'PRIMARY' for i in database.get('ipAddresses', []))})
    return {'successful': bool(reports) and all(item['passed'] for item in reports), 'checks': reports,
            'secret_payloads_read': 0, 'cloud_resources_created': 0, 'model_requests': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('plan', 'provision', 'preflight', 'resolve-host'))
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--approve-resource-costs', action='store_true')
    args = parser.parse_args()
    config = load_config(args.config, allow_example=args.command in ('plan', 'provision', 'resolve-host'))
    if args.output.exists():
        parser.error('existing evidence/configuration is preserved; select a new output path')
    if args.command == 'plan':
        report = plan(config)
    elif args.command == 'provision':
        args.output.parent.mkdir(parents=True, exist_ok=True)
        report = provision(config, approved=args.approve_resource_costs,
                           checkpoint=lambda value: args.output.write_text(json.dumps(value, indent=2) + '\n'))
    elif args.command == 'preflight':
        report = preflight(config)
    else:
        found = subprocess.check_output(['gcloud', '--project', config['project'], 'compute', 'addresses', 'describe',
            config['static_ip'], '--global', '--format=value(address)'], text=True).strip()
        address = ipaddress.ip_address(found)
        if address.version != 4 or not address.is_global:
            raise ValueError('a reserved global public IPv4 address is required')
        report = {**config, 'public_host': 'ibb-' + str(address).replace('.', '-') + '.sslip.io'}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'command': args.command, 'output': str(args.output), 'project': config['project']}))
    return 1 if report.get('successful') is False else 0


if __name__ == '__main__':
    raise SystemExit(main())
