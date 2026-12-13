"""Require successful main-push CI for the exact release SHA before cloud authentication."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import time


def github(path):
    result = subprocess.run(['gh', 'api', path, '--paginate', '--slurp'],
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def verify(repository, revision, *, request=github, timeout=1500, sleep=time.sleep, clock=time.monotonic):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository) or not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('invalid repository or revision')
    deadline = clock() + timeout
    endpoint = f'repos/{repository}/actions/workflows/pr-checks.yml/runs?branch=main&event=push&head_sha={revision}&per_page=100'
    while True:
        runs = [run for page in request(endpoint) for run in page['workflow_runs']
                if run.get('head_sha') == revision and run.get('head_branch') == 'main'
                and run.get('event') == 'push' and run.get('path') == '.github/workflows/pr-checks.yml'
                and run.get('head_repository', {}).get('full_name', '').lower() == repository.lower()]
        selected = max(runs, key=lambda run: run['id']) if runs else None
        if selected and selected['status'] == 'completed':
            if selected.get('conclusion') != 'success':
                raise ValueError('exact main revision did not pass CI')
            jobs = [job for page in request(f'repos/{repository}/actions/runs/{selected["id"]}/jobs?per_page=100')
                    for job in page['jobs']]
            aggregate = [job for job in jobs if job['name'] == 'CI passed']
            if len(aggregate) != 1 or aggregate[0].get('conclusion') != 'success':
                raise ValueError('required CI aggregate is missing or unsuccessful')
            return {'schema': 'ibb-release-ci-v1', 'revision': revision, 'repository': repository,
                    'ci_run_id': selected['id'], 'ci_url': selected['html_url'],
                    'run_attempt': selected.get('run_attempt'), 'successful': True}
        if clock() >= deadline:
            raise TimeoutError('timed out waiting for exact main-push CI')
        print('Waiting for complete CI on main revision ' + revision, flush=True)
        sleep(min(10, max(0, deadline - clock())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    receipt = verify(args.repository, args.revision)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))


if __name__ == '__main__':
    main()
