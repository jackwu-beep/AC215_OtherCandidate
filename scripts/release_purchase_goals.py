import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.deploy_purchase_goals import argument_parser, configure_scheduler, deploy

SERVICES = ('ibb-goals-worker', 'ibb-goals-api', 'ibb-goals-redirect', 'ibb-goals-app')


def command(args, *parts):
    return ['gcloud', '--project', args.project, *parts]


def describe(args, service):
    return json.loads(subprocess.check_output(command(args, 'run', 'services', 'describe', service,
        '--region', args.region, '--format=json'), text=True))


def traffic(service):
    result = {item['revisionName']:item['percent'] for item in service['status'].get('traffic', []) if item.get('percent', 0)}
    if not result or sum(result.values()) != 100:
        raise ValueError('previous_traffic_must_resolve_to_revisions')
    return ','.join(name + '=' + str(percent) for name,percent in result.items())


def candidate(service, tag):
    selected = next((item for item in service['status'].get('traffic', []) if item.get('tag') == tag), None)
    if not selected or not selected.get('url') or not selected.get('revisionName'):
        raise ValueError('candidate_revision_not_ready')
    if selected['revisionName'] != service['status'].get('latestReadyRevisionName'):
        raise ValueError('candidate_is_not_latest_ready_revision')
    return {'revision':selected['revisionName'], 'url':selected['url'], 'service_url':service['status']['url']}


def probe(args, name, target):
    path = '/ready' if name == 'ibb-goals-api' else '/_stcore/health' if name == 'ibb-goals-app' else '/health'
    headers = {}
    if name in ('ibb-goals-api', 'ibb-goals-worker'):
        account = args.ui_account if name == 'ibb-goals-api' else args.task_account
        token = subprocess.check_output(command(args, 'auth', 'print-identity-token',
            '--impersonate-service-account', account, '--audiences', target['service_url'], '--include-email'), text=True).strip()
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(target['url'] + path, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read()
            break
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(5)
    if name == 'ibb-goals-api':
        ready = json.loads(body)
        if ready.get('database') != 'postgres' or ready.get('artifacts') != 'gcs':
            raise ValueError('cloud_storage_readiness_failed')
    if headers:
        try:
            with urllib.request.urlopen(target['url'] + path, timeout=30):
                raise ValueError('private_service_accepts_unauthenticated_requests')
        except urllib.error.HTTPError as error:
            if error.code != 403:
                raise


def release(args, output):
    output = Path(output)
    if output.exists():
        raise ValueError('existing_release_report_preserved')
    output.parent.mkdir(parents=True, exist_ok=True)
    if not re.fullmatch(r'[0-9a-f]{40}', args.code_ref):
        raise ValueError('release_requires_full_commit_hash')
    for image in (args.api_image, args.app_image):
        if not re.fullmatch(r'[a-z0-9.-]+/[A-Za-z0-9_./-]+@sha256:[0-9a-f]{64}', image):
            raise ValueError('release_requires_image_digests')
    inventory = json.loads(subprocess.check_output(command(args, 'run', 'services', 'list',
        '--region', args.region, '--format=json'), text=True))
    previous = {item['metadata']['name']:traffic(item) for item in inventory if item['metadata']['name'] in SERVICES}
    report = {'code_ref':args.code_ref, 'api_image':args.api_image, 'app_image':args.app_image,
        'previous_traffic':previous, 'candidates':{}, 'health_checks':[], 'rollback':{},
        'hosted_journey_accepted':False, 'status':'preparing'}
    args.apply = True
    args.revision_tag = 'release-' + args.code_ref[:12]
    args.stage_existing_service = list(previous)
    args.skip_scheduler = True
    try:
        deploy(args)
        for name in SERVICES:
            target = candidate(describe(args, name), args.revision_tag)
            report['candidates'][name] = target
            probe(args, name, target)
            report['health_checks'].append(name)
        for name in SERVICES:
            subprocess.run(command(args, 'run', 'services', 'update-traffic', name, '--region', args.region,
                '--to-revisions', report['candidates'][name]['revision'] + '=100'), check=True)
        configure_scheduler(args, report['candidates']['ibb-goals-worker']['service_url'],
            lambda cmd:subprocess.run(cmd, check=True))
        report['status'] = 'released'
    except Exception as error:
        report.update(status='failed', error_type=type(error).__name__)
        for name,allocation in previous.items():
            try:
                subprocess.run(command(args, 'run', 'services', 'update-traffic', name,
                    '--region', args.region, '--to-revisions', allocation), check=True)
                report['rollback'][name] = 'traffic_restored'
            except Exception as rollback_error:
                report['rollback'][name] = type(rollback_error).__name__
        report['first_deployment_services_without_previous_revision'] = [name for name in SERVICES if name not in previous]
        raise
    finally:
        output.write_text(json.dumps(report, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=ROOT / 'config/goals.cloud.json')
    for name in ('api-image', 'app-image', 'code-ref', 'output'):
        parser.add_argument('--' + name, required=True)
    selected = parser.parse_args()
    config = json.loads(selected.config.read_text())
    if not isinstance(config, dict) or any(not isinstance(value, str) for value in config.values()):
        raise ValueError('cloud_config_must_contain_string_arguments')
    flags = [part for name,value in config.items() for part in ('--' + name, value)]
    flags += ['--api-image',selected.api_image,'--app-image',selected.app_image,'--code-ref',selected.code_ref]
    args = argument_parser().parse_args(flags)
    report = release(args, selected.output)
    print(json.dumps({'status':report['status'], 'code_ref':report['code_ref'],
        'app_url':report['candidates']['ibb-goals-app']['service_url']}))


if __name__ == '__main__':
    main()
