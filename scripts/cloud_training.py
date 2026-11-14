"""One-CPU Cloud Run Jobs + Workflows equivalent to the Vertex ML workflow."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from vertex import gcloud, gs_blob, read_json, write_json, sha256, restore, run_id, secret_login

STAGES = ('prepare', 'train', 'evaluate')


def request(method, url, **kwargs):
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    response = AuthorizedSession(credentials).request(method, url, timeout=60, **kwargs)
    response.raise_for_status()
    return response.json()


def workflow_spec(config, settings):
    steps = []
    for stage in STAGES:
        name = f"projects/{config['project']}/locations/{config['region']}/jobs/{settings['job_prefix']}-{stage}"
        steps.append({stage: {'call': 'googleapis.run.v2.projects.locations.jobs.run',
            'args': {'name': name, 'body': {'overrides': {'containerOverrides': [{'env': [
                {'name': 'IBB_RUN_ID', 'value': '${args.run_id}'},
                {'name': 'IBB_WORKFLOW_EXECUTION', 'value': '${sys.get_env("GOOGLE_CLOUD_WORKFLOW_EXECUTION_ID")}'},
            ]}]}}, 'connector_params': {'timeout': 7500}}, 'result': stage + '_result'}})
    steps.append({'complete': {'return': {'run_id': '${args.run_id}',
                  **{stage: '${' + stage + '_result}' for stage in STAGES}}}})
    return {'main': {'params': ['args'], 'steps': steps}}


def preflight(config):
    required = {'run.googleapis.com', 'workflows.googleapis.com', 'workflowexecutions.googleapis.com',
                'storage.googleapis.com', 'secretmanager.googleapis.com', 'logging.googleapis.com'}
    enabled = {r['config']['name'] for r in gcloud('services', 'list', '--enabled', '--project', config['project'])}
    bucket = gcloud('storage', 'buckets', 'describe', 'gs://' + config['prefix'].split('/')[2])
    billing = gcloud('billing', 'projects', 'describe', config['project'])
    ready = required <= enabled and billing.get('billingEnabled') and bucket.get('public_access_prevention') == 'enforced'
    return {'ready': bool(ready), 'missing_apis': sorted(required - enabled),
            'bucket_not_public': bucket.get('public_access_prevention') == 'enforced',
            'billing_enabled': billing.get('billingEnabled'), 'project': config['project'],
            'region': config['region'], 'execution_platform': 'Cloud Run Jobs + Cloud Workflows',
            'scope': 'Prerequisite checks; real job execution verifies runtime IAM, memory and capacity.'}


def deploy(config, settings, build, output, resume=False):
    if not preflight(config)['ready']:
        raise ValueError('cloud training prerequisites are not ready')
    if build['config_sha256'] != sha256(ROOT / 'config/vertex.json'):
        raise ValueError('build configuration does not match')
    image = build['image']
    if not re.fullmatch(r'[a-z0-9./_-]+@sha256:[a-f0-9]{64}', image):
        raise ValueError('immutable image digest required')
    if settings != {**settings, 'cpu': 1, 'memory': '4Gi', 'task_count': 1, 'parallelism': 1, 'max_retries': 0, 'timeout': '7200s'}:
        raise ValueError('demo must remain within the approved one-CPU execution limits')
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / 'workflow.json', workflow_spec(config, settings))
    # Job-scoped execute permission does not cover project-level LRO polling.
    role_name = f"projects/{config['project']}/roles/ibbRunOperationReader"
    roles = gcloud('iam', 'roles', 'list', '--project', config['project'])
    existing = next((r for r in roles if r['name'] == role_name), None)
    if existing is None:
        gcloud('iam', 'roles', 'create', 'ibbRunOperationReader', '--project', config['project'],
               '--title=IBB Cloud Run operation status reader', '--permissions=run.operations.get', '--stage=GA')
    else:
        definition = gcloud('iam', 'roles', 'describe', 'ibbRunOperationReader', '--project', config['project'])
        if definition.get('includedPermissions') != ['run.operations.get']:
            raise ValueError('operation-reader role contains unexpected permissions')
    gcloud('projects', 'add-iam-policy-binding', config['project'],
           '--member=serviceAccount:' + config['pipeline_account'], '--role', role_name, '--condition=None', '--quiet')
    # Named resources are immutable in this tool. Use a new config name for a redeploy.
    jobs = {}
    for stage in STAGES:
        name = settings['job_prefix'] + '-' + stage
        saved = output / (stage + '-job.json')
        if resume and saved.exists():
            current = gcloud('run', 'jobs', 'describe', name, '--project', config['project'], '--region', config['region'])
            previous = read_json(saved)
            if current['spec'] != previous['spec'] or image not in json.dumps(current['spec']):
                raise ValueError('existing job differs from saved deployment: ' + stage)
            jobs[stage] = current
            continue
        jobs[stage] = gcloud('run', 'jobs', 'create', name, '--project', config['project'],
            '--region', config['region'], '--image', image, '--cpu=1', '--memory=4Gi',
            '--tasks=1', '--parallelism=1', '--max-retries=0', '--task-timeout=7200s',
            '--service-account', config['training_account'], '--command=python',
            '--args=-m,inspectbeforebuy_vision.cloudrun_workflow,' + stage,
            '--set-env-vars=IBB_IMAGE_DIGEST=' + image + ',OMP_NUM_THREADS=1,MKL_NUM_THREADS=1,OPENBLAS_NUM_THREADS=1',
            '--labels=project=inspectbeforebuy,milestone=ms3', '--quiet')
        gcloud('run', 'jobs', 'add-iam-policy-binding', name, '--project', config['project'],
               '--region', config['region'], '--member=serviceAccount:' + config['pipeline_account'],
               '--role=roles/run.jobsExecutorWithOverrides', '--quiet')
        write_json(output / (stage + '-job.json'), jobs[stage])
    # Workflows deploy can update existing resources, so explicitly reject that case.
    workflows = gcloud('workflows', 'list', '--project', config['project'], '--location', config['region'])
    if any(r['name'].endswith('/' + settings['workflow']) for r in workflows):
        raise ValueError('workflow already exists; select a new deployment name')
    workflow = gcloud('workflows', 'deploy', settings['workflow'], '--project', config['project'],
        '--location', config['region'], '--source', str(output / 'workflow.json'),
        '--service-account', config['pipeline_account'], '--call-log-level=log-errors-only', '--quiet')
    receipt = {'build': build, 'settings': settings, 'workflow': workflow,
               'workflow_sha256': sha256(output / 'workflow.json'), 'jobs': jobs,
               'created_at': datetime.now(timezone.utc).isoformat()}
    write_json(output / 'deployment.json', receipt)
    return receipt


def submit(config, identifier, deployment, output):
    identifier = run_id(identifier)
    prefix = config['prefix'] + '/cloudrun-runs/' + identifier
    workflow = deployment['workflow']['name']
    claim = {'run_id': identifier, 'image': deployment['build']['image'], 'input': deployment['build']['input'],
             'workflow': workflow, 'workflow_revision': deployment['workflow']['revisionId'],
             'workflow_sha256': deployment['workflow_sha256'],
             'created_at': datetime.now(timezone.utc).isoformat()}
    current = gcloud('workflows', 'describe', workflow.split('/')[-1], '--project', config['project'], '--location', config['region'])
    if current['revisionId'] != claim['workflow_revision']:
        raise ValueError('workflow revision changed since deployment')
    gs_blob(prefix + '/reservation.json').upload_from_string(json.dumps(claim), if_generation_match=0, content_type='application/json')
    write_json(output / 'reservation.json', claim)
    # No retry: an ambiguous response is investigated by execution ID/run_id.
    execution = request('POST', 'https://workflowexecutions.googleapis.com/v1/' + workflow + '/executions',
                        json={'argument': json.dumps({'run_id': identifier}), 'callLogLevel': 'LOG_ERRORS_ONLY'})
    receipt = {**claim, 'execution': execution['name'], 'state': execution['state']}
    write_json(output / 'submission.json', receipt)
    gs_blob(prefix + '/submission.json').upload_from_string(json.dumps(receipt), if_generation_match=0, content_type='application/json')
    return receipt


def execution_resource(result):
    payload = result.get('response', result)
    name = payload.get('name', '')
    if not re.fullmatch(r'projects/[^/]+/locations/[^/]+/jobs/[^/]+/executions/[^/]+', name):
        raise ValueError('workflow result does not identify a Cloud Run execution')
    return name


def verify(config, identifier, output):
    identifier = run_id(identifier)
    prefix = config['prefix'] + '/cloudrun-runs/' + identifier
    submitted = json.loads(gs_blob(prefix + '/submission.json').download_as_bytes())
    execution = request('GET', 'https://workflowexecutions.googleapis.com/v1/' + submitted['execution'])
    write_json(output / 'workflow-execution.json', execution)
    report = {**submitted, 'state': execution['state'], 'verified': False,
              'checked_at': datetime.now(timezone.utc).isoformat()}
    if execution['state'] != 'SUCCEEDED':
        write_json(output / 'verification.json', report)
        return report
    if execution['workflowRevisionId'] != submitted['workflow_revision']:
        raise ValueError('executed workflow revision differs from reserved revision')
    result = json.loads(execution['result'])
    jobs = {}
    for stage in STAGES:
        name = execution_resource(result[stage])
        data = request('GET', 'https://run.googleapis.com/v2/' + name)
        if data.get('succeededCount') != 1 or data.get('failedCount', 0) or data.get('cancelledCount', 0):
            raise ValueError('stage execution did not succeed: ' + stage)
        container = data['template']['containers'][0]
        if container['image'] != submitted['image'] or container['resources']['limits']['cpu'] not in ('1', '1000m'):
            raise ValueError('execution image or CPU differs from reserved release')
        jobs[stage] = data
        write_json(output / (stage + '-execution.json'), data)
    descriptor = json.loads(gs_blob(prefix + '/evaluate/descriptor.json').download_as_bytes())
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        root = Path(tmp)
        inventory = restore(descriptor, root)
        evaluation = read_json(root / 'locked-test.json')
        manifest = read_json(root / 'artifacts/vision' / identifier / 'manifest.json')
        previous = submitted['input']
        for stage in STAGES:
            context = read_json(root / (stage + '-context.json'))
            if (context['input'] != previous or context['image'] != submitted['image'] or
                context['workflow_execution'] != submitted['execution'].split('/')[-1] or
                context['cloud_run_execution'] != jobs[stage]['name'].split('/')[-1]):
                raise ValueError('stage artifact lineage mismatch: ' + stage)
            previous = json.loads(gs_blob(prefix + '/' + stage + '/descriptor.json').download_as_bytes())
            for suffix in ('-context.json', '-resources.json'):
                shutil.copyfile(root / (stage + suffix), output / (stage + suffix))
        for key in ('head_sha256', 'layer4_sha256', 'split_sha256', 'config_sha256'):
            if evaluation[key] != manifest[key]:
                raise ValueError('selected checkpoint/evaluation mismatch')
        receipt = root / 'test/output/experiment-tracking/reports' / (identifier + '.json')
        secret_login(config)
        subprocess.run([str(ROOT / 'services/vision/.venv/bin/python'), str(ROOT / 'scripts/check_wandb_run.py'),
                        '--receipt', str(receipt), '--output', str(output / 'wandb-verification.json')], check=True)
        for name in ('locked-test.json', 'selection-lock.json', 'prepare.json'):
            shutil.copyfile(root / name, output / name)
        for name in ('training.json', 'manifest.json'):
            shutil.copyfile(root / 'artifacts/vision' / identifier / name, output / name)
        shutil.copyfile(receipt, output / 'training-receipt.json')
        report.update(verified=True, jobs={s: j['name'] for s, j in jobs.items()},
                      file_count=inventory['file_count'], output=descriptor, evaluation=evaluation,
                      tracking=read_json(output / 'wandb-verification.json'), activation='not_activated')
    write_json(output / 'verification.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('preflight', 'compile', 'deploy', 'run', 'verify'))
    parser.add_argument('--build-receipt', type=Path)
    parser.add_argument('--deployment', type=Path)
    parser.add_argument('--run-id')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--resume-deploy', action='store_true', help='Reuse only saved jobs whose live specs still match after an interrupted deployment')
    args = parser.parse_args()
    config = read_json(ROOT / 'config/vertex.json')
    settings = read_json(ROOT / 'config/cloud_training.json')
    output = args.output or ROOT / 'test/output/cloud-training' / (run_id(args.run_id) if args.run_id else settings['workflow'])
    output.mkdir(parents=True, exist_ok=True)
    if args.command == 'preflight':
        result = preflight(config)
        write_json(output / 'preflight.json', result)
    elif args.command == 'compile':
        write_json(output / 'workflow.json', workflow_spec(config, settings))
        result = {'workflow': str(output / 'workflow.json')}
    elif args.command == 'deploy':
        if not args.build_receipt:
            parser.error('--build-receipt is required')
        result = deploy(config, settings, read_json(args.build_receipt), output, resume=args.resume_deploy)
    elif args.command == 'run':
        if not args.deployment or not args.run_id:
            parser.error('--deployment and --run-id are required')
        result = submit(config, args.run_id, read_json(args.deployment), output)
    else:
        if not args.run_id:
            parser.error('--run-id is required')
        result = verify(config, args.run_id, output)
    print(json.dumps(result, indent=2))
    if result.get('ready') is False or result.get('verified') is False:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
