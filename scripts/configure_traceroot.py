"""Activate live monitoring with a project key and send a synthetic test pair."""

import argparse
from getpass import getpass
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/api/src'))

from inspectbeforebuy_api.config_env import read_env_file
from inspectbeforebuy_api.traceroot_monitor import Run, send


def repository_context():
    result = subprocess.run(['git', '-C', str(ROOT), 'remote', 'get-url', 'origin'],
                            capture_output=True, text=True, check=False)
    match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)',
                         result.stdout.strip())
    return match[1].removesuffix('.git') if match else ''


def save_config(path, key, repository):
    temp = None
    try:
        with NamedTemporaryFile('w', dir=path.parent, delete=False) as file:
            temp = Path(file.name)
            file.write(f'TRACEROOT_API_KEY={key}\n')
            if repository:
                file.write(f'TRACEROOT_GIT_REPO={repository}\n')
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def verify(key):
    healthy = Run('smoke.healthy', demo=False)
    healthy.record('job.finished', 'INFO', {'case_status': 'WAITING', 'result_fresh': True})
    failed = Run('smoke.expected-failure', demo=False)
    failed.record('goal.step_failed', 'ERROR', {'tool': 'synthetic_probe', 'exception_type': 'SmokeTestFailure'})
    for run in (healthy, failed):
        send(key, run.payload())
        print(f'TraceRoot accepted {run.workflow}: {run.trace_id.hex()}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--replace-key', action='store_true', help='Prompt for a different project key')
    options = parser.parse_args()
    path = ROOT / '.env.traceroot'
    previous = read_env_file(path)
    key = None if options.replace_key else os.environ.get('TRACEROOT_API_KEY') or previous.get('TRACEROOT_API_KEY')
    if not key:
        if not sys.stdin.isatty():
            parser.error('Run from an interactive terminal to enter the TraceRoot project key.')
        key = getpass('Paste the existing TraceRoot project API key: ').strip()
    if not re.fullmatch(r'tr[-_][A-Za-z0-9_-]+', key):
        parser.error('Paste the project API key itself.')
    try:
        verify(key)
        save_config(path, key, previous.get('TRACEROOT_GIT_REPO') or repository_context())
    except HTTPError as error:
        parser.exit(1, f'TraceRoot rejected the test upload (HTTP {error.code}).\n')
    except (URLError, TimeoutError):
        parser.exit(1, 'Could not reach TraceRoot Cloud from this terminal.\n')
    print('Live monitor configuration saved. Start the app with your usual command.')


if __name__ == '__main__':
    main()
