"""Build, submit and verify the bounded MS3 Vertex reproduction workflow."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/vision/src'))
from inspectbeforebuy_vision.vertex_workflow import (BACKBONE, CONFIG, INITIAL, ORIGINAL_SPLIT, SPLIT,
    gs_blob, publish, restore, run_id, safe_path, secret_login, verify_split)
from inspectbeforebuy_vision.preparation import read_json, sha256, write_json


def gcloud(*args):
    result = subprocess.run(['gcloud', *args, '--format=json'], capture_output=True, text=True)
    if result.returncode:
        # gcloud commands here never contain credential values.
        raise RuntimeError(result.stderr[-3000:])
    return json.loads(result.stdout or 'null')


def provenance():
    return {'git': {'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                    'dirty': bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT))},
            'created_at': datetime.now(timezone.utc).isoformat()}


def preflight(config):
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    project = config['project']
    services = gcloud('services', 'list', '--enabled', '--project', project)
    enabled = {row['config']['name'] for row in services}
    required = {'aiplatform.googleapis.com', 'storage.googleapis.com', 'cloudbuild.googleapis.com',
                'artifactregistry.googleapis.com', 'secretmanager.googleapis.com', 'logging.googleapis.com'}
    bucket = gcloud('storage', 'buckets', 'describe', config['prefix'].split('/inspectbeforebuy/')[0])
    billing = gcloud('billing', 'projects', 'describe', project)
    credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
    session = AuthorizedSession(credentials)
    project_number = gcloud('projects', 'describe', project)['projectNumber']
    quota_url = f'https://serviceusage.googleapis.com/v1beta1/projects/{project_number}/services/aiplatform.googleapis.com/consumerQuotaMetrics'
    quota_response = session.get(quota_url,
                                params={'view': 'FULL', 'pageSize': 200}, timeout=30)
    quota_response.raise_for_status()
    quotas = []
    payload = quota_response.json()
    while True:
        for metric in payload.get('metrics', []):
            if 'cpu' in metric.get('metric', '').lower():
                for limit in metric.get('consumerQuotaLimits', []):
                    for bucket_quota in limit.get('quotaBuckets', []):
                        if bucket_quota.get('dimensions', {}).get('region') == config['region']:
                            quotas.append({'metric': metric['metric'], **bucket_quota})
        if not payload.get('nextPageToken'):
            break
        response = session.get(quota_url, params={'view': 'FULL', 'pageSize': 200, 'pageToken': payload['nextPageToken']}, timeout=30)
        response.raise_for_status()
        payload = response.json()
    accounts = {}
    for key in ('pipeline_account', 'training_account'):
        try:
            gcloud('iam', 'service-accounts', 'describe', config[key], '--project', project)
            accounts[key] = True
        except RuntimeError:
            accounts[key] = False
    try:
        gcloud('secrets', 'describe', config['wandb_secret'].split('/')[3], '--project', project)
        secret_exists = True
    except RuntimeError:
        secret_exists = False
    training_cpu = [q for q in quotas if 'custom_model_training_cpus' in q['metric']]
    cpu_available = any(int(q.get('effectiveLimit', 0)) >= 4 or int(q.get('effectiveLimit', 0)) == -1 for q in training_cpu)
    split = verify_split(ROOT)
    report = {'checked_at': datetime.now(timezone.utc).isoformat(), 'project': project, 'region': config['region'],
              'missing_apis': sorted(required - enabled), 'billing_enabled': billing.get('billingEnabled'),
              'public_access_prevention': bucket.get('public_access_prevention'),
              'uniform_bucket_level_access': bucket.get('uniform_bucket_level_access'),
              'service_accounts': accounts, 'wandb_secret_exists': secret_exists, 'cpu_quotas': quotas,
              'training_cpu_quota_at_least_four': cpu_available, 'verified_images': len(split['samples']),
              'scope': 'Read-only resource/credential checks; quota limits do not reserve capacity or establish IAM execution permissions'}
    report['ready'] = bool(not report['missing_apis'] and report['billing_enabled'] and
                           report['public_access_prevention'] == 'enforced' and
                           report['uniform_bucket_level_access'] and all(accounts.values()) and secret_exists and cpu_available)
    write_json(ROOT / 'test/output/vertex/preflight.json', report)
    return report


def record_build(config, identifier, build_id):
    output = ROOT / 'test/output/vertex' / run_id(identifier)
    resource = gcloud('builds', 'describe', build_id, '--project', config['project'])
    if resource['status'] != 'SUCCESS':
        raise ValueError('build is not successful: ' + resource['status'])
    source = read_json(output / 'context/build-provenance.json')
    result = resource['results']['images'][0]
    expected_tag = f"{config['region']}-docker.pkg.dev/{config['project']}/{config['repository']}/vision-training:{identifier}"
    if result['name'] != expected_tag:
        raise ValueError('build image does not match the staged build identity')
    image = result['name'].rsplit(':', 1)[0] + '@' + result['digest']
    receipt = {'input': source['input'], 'image': image, 'build': build_id, 'source': source,
               'config_sha256': sha256(output / 'context/config/vertex.json')}
    write_json(output / 'build.json', receipt)
    return receipt


def build(config, identifier, reuse_inputs=None):
    identifier = run_id(identifier)
    output = ROOT / 'test/output/vertex' / identifier
    output.mkdir(parents=True, exist_ok=False)
    inputs = output / 'inputs'
    inputs.mkdir()
    split = verify_split(ROOT)
    paths = {SPLIT, ORIGINAL_SPLIT, CONFIG, BACKBONE, 'data/manifests/vision_backbone_v1.json',
             INITIAL + '/manifest.json', INITIAL + '/classifier_head.pt', 'config/vertex.json'}
    paths.update(r['source_path'] for r in split['samples'])
    paths.update(r['path'] for r in split['samples'])
    for row in split['samples']:
        if sha256(safe_path(ROOT, row['path'])) != row['sha256']:
            raise ValueError('frozen grayscale input changed: ' + row['sample_id'])
    for name in sorted(paths):
        destination = safe_path(inputs, name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    if reuse_inputs:
        descriptor = read_json(reuse_inputs)['input']
        raw = gs_blob(descriptor['uri']).download_as_bytes()
        if hashlib.sha256(raw).hexdigest() != descriptor['sha256']:
            raise ValueError('reused input manifest changed')
        expected = json.loads(raw)['files']
        actual = {p.relative_to(inputs).as_posix(): sha256(p) for p in inputs.rglob('*') if p.is_file()}
        if actual != expected:
            raise ValueError('local inputs differ from the reusable immutable bundle')
    else:
        descriptor = publish(inputs, config['prefix'] + '/inputs/' + identifier)
    context = output / 'context'
    context.mkdir()
    allowlist = ['services/vision/pyproject.toml', 'services/vision/uv.lock', 'services/vision/.python-version',
                 'tools/vertex/pyproject.toml', 'tools/vertex/uv.lock', 'config/vertex.json']
    allowlist += [p.relative_to(ROOT).as_posix() for p in (ROOT / 'services/vision/src').rglob('*.py')]
    for name in allowlist:
        destination = context / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    source = {**provenance(), 'source_hashes': {name: sha256(ROOT / name) for name in allowlist},
              'input': descriptor, 'build_id': identifier}
    write_json(context / 'build-provenance.json', source)
    shutil.copyfile(ROOT / 'services/vision/Dockerfile.training', context / 'Dockerfile')
    (context / '.gcloudignore').write_text('.gcloudignore\n')
    tag = f"{config['region']}-docker.pkg.dev/{config['project']}/{config['repository']}/vision-training:{identifier}"
    cloudbuild = gcloud('builds', 'submit', str(context), '--project', config['project'], '--tag', tag,
                       '--timeout=1800s', '--quiet', '--async', '--suppress-logs')
    write_json(output / 'build-submission.json', cloudbuild)
    print('Build submitted: ' + cloudbuild['id'], flush=True)
    for _ in range(190):
        status = gcloud('builds', 'describe', cloudbuild['id'], '--project', config['project'])['status']
        if status not in ('QUEUED', 'WORKING', 'PENDING'):
            return record_build(config, identifier, cloudbuild['id'])
        time.sleep(10)
    raise TimeoutError('Build outcome unknown; use --build-id to recover its receipt, never resubmit blindly')


def submit(config, identifier, build_receipt, template):
    from google.cloud import aiplatform
    identifier = run_id(identifier)
    if build_receipt['config_sha256'] != sha256(ROOT / 'config/vertex.json'):
        raise ValueError('cloud configuration changed since build')
    if not preflight(config)['ready']:
        raise ValueError('preflight is not ready')
    # Claim the run before submission; a failed/ambiguous submission cannot be retried blindly.
    prefix = config['prefix'] + '/runs/' + identifier
    claim = {'run_id': identifier, 'image': build_receipt['image'], 'input': build_receipt['input'],
             'template_sha256': sha256(template), 'created_at': datetime.now(timezone.utc).isoformat()}
    gs_blob(prefix + '/reservation.json').upload_from_string(json.dumps(claim), if_generation_match=0)
    aiplatform.init(project=config['project'], location=config['region'])
    job = aiplatform.PipelineJob(display_name=identifier, job_id=identifier,
        template_path=str(template), pipeline_root=config['prefix'] + '/pipeline-artifacts',
        parameter_values={'input_descriptor': json.dumps(build_receipt['input']), 'run_id': identifier,
                          'prefix': config['prefix'] + '/runs'}, enable_caching=False,
        labels={'project': 'inspectbeforebuy', 'milestone': 'ms3'})
    job.submit(service_account=config['pipeline_account'])
    receipt = {**claim, 'pipeline': job.resource_name, 'state': job.state.name,
               'url': f"https://console.cloud.google.com/vertex-ai/locations/{config['region']}/pipelines/runs/{identifier}?project={config['project']}"}
    write_json(ROOT / 'test/output/vertex' / identifier / 'submission.json', receipt)
    gs_blob(prefix + '/submission.json').upload_from_string(json.dumps(receipt), if_generation_match=0)
    return receipt


def verify(config, identifier):
    from google.cloud import aiplatform
    from google.protobuf.json_format import MessageToDict
    identifier = run_id(identifier)
    resource = f"projects/{config['project']}/locations/{config['region']}/pipelineJobs/{identifier}"
    job = aiplatform.PipelineJob.get(resource)
    details = MessageToDict(job.gca_resource._pb)
    custom_jobs = sorted(set(re.findall(r'projects/[^"\s]+/locations/[^"\s]+/customJobs/\d+', json.dumps(details))))
    states = {name: aiplatform.CustomJob.get(name).state.name for name in custom_jobs}
    report = {'pipeline': job.resource_name, 'state': job.state.name, 'custom_jobs': states,
              'checked_at': datetime.now(timezone.utc).isoformat(), 'verified': False}
    reservation = json.loads(gs_blob(config['prefix'] + '/runs/' + identifier + '/reservation.json').download_as_bytes())
    report.update(image=reservation['image'], input=reservation['input'], template_sha256=reservation['template_sha256'])
    output = ROOT / 'test/output/vertex' / identifier
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / 'pipeline-resource.json', details)
    if job.state.name != 'PIPELINE_STATE_SUCCEEDED' or not states or any(s != 'JOB_STATE_SUCCEEDED' for s in states.values()):
        write_json(output / 'verification.json', report)
        return report
    uri = config['prefix'] + '/runs/' + identifier + '/evaluate/manifest.json'
    raw = gs_blob(uri).download_as_bytes()
    descriptor = {'uri': uri, 'sha256': hashlib.sha256(raw).hexdigest()}
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        root = Path(tmp)
        inventory = restore(descriptor, root)
        evaluation = read_json(root / 'locked-test.json')
        manifest = read_json(root / 'artifacts/vision' / identifier / 'manifest.json')
        prepared_context = read_json(root / 'prepare-context.json')
        if prepared_context['input'] != reservation['input']:
            raise ValueError('pipeline input differs from reserved immutable input')
        for key in ('head_sha256', 'layer4_sha256', 'split_sha256', 'config_sha256'):
            if evaluation[key] != manifest[key]:
                raise ValueError('training/evaluation lineage mismatch')
        secret_login(config)
        receipt = root / 'test/output/experiment-tracking/reports' / (identifier + '.json')
        proof = output / 'wandb-verification.json'
        subprocess.run([str(ROOT / 'services/vision/.venv/bin/python'), str(ROOT / 'scripts/check_wandb_run.py'),
                        '--receipt', str(receipt), '--output', str(proof)], check=True)
        for name in ('locked-test.json', 'selection-lock.json', 'prepare.json', 'train-context.json'):
            shutil.copyfile(root / name, output / name)
        shutil.copyfile(receipt, output / 'training-receipt.json')
        report.update(verified=True, file_count=inventory['file_count'], evaluation=evaluation,
                      output=descriptor, tracking=read_json(proof), activation='not_activated',
                      source=read_json(root / 'train-context.json'))
    write_json(output / 'verification.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['preflight', 'build', 'compile', 'run', 'verify'])
    parser.add_argument('--config', type=Path, default=ROOT / 'config/vertex.json')
    parser.add_argument('--run-id')
    parser.add_argument('--build-receipt', type=Path)
    parser.add_argument('--build-id', help='Recover the receipt of an existing build; never submits a new build')
    parser.add_argument('--reuse-inputs', type=Path, help='Prior build receipt; reuse only byte-identical input bundle')
    parser.add_argument('--image')
    parser.add_argument('--output', type=Path, default=ROOT / 'test/output/vertex/pipeline.yaml')
    args = parser.parse_args()
    config = read_json(args.config)
    if args.config.resolve() != (ROOT / 'config/vertex.json').resolve():
        parser.error('edit the versioned config/vertex.json; image and submission must use the same configuration')
    if args.command in ('build', 'run', 'verify') and not args.run_id:
        parser.error('--run-id is required')
    if args.command == 'preflight':
        result = preflight(config)
    elif args.command == 'build':
        result = record_build(config, args.run_id, args.build_id) if args.build_id else build(config, args.run_id, args.reuse_inputs)
    elif args.command in ('compile', 'run'):
        from vertex_pipeline import compile_pipeline
        receipt = read_json(args.build_receipt) if args.build_receipt else None
        image = receipt['image'] if receipt else args.image
        if not image:
            parser.error('--build-receipt or --image is required')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        compile_pipeline(image, config, args.output)
        if args.command == 'run':
            if receipt is None:
                parser.error('--build-receipt is required for submission')
            result = submit(config, args.run_id, receipt, args.output)
        else:
            result = {'compiled': str(args.output), 'sha256': sha256(args.output), 'image': image}
    else:
        result = verify(config, args.run_id)
    print(json.dumps(result, indent=2))
    if (args.command == 'preflight' and not result['ready']) or (args.command == 'verify' and not result['verified']):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
