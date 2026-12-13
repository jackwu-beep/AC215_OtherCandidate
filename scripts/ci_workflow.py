"""Keep full PR checks; avoid a duplicate feature push run only for an identical open PR head."""
import json
import os
from pathlib import Path
import re
from urllib.request import Request, urlopen


def decision(event, ref, *, sha='', pull_requests=()):
    protected = bool(re.fullmatch(r'refs/heads/(main|master|milestone\d+|release/.+)', ref))
    duplicate = next((pr['number'] for pr in pull_requests if pr.get('state') == 'open'
                      and pr.get('head', {}).get('sha') == sha), None)
    return {'run_ci': str(not (event == 'push' and not protected and duplicate is not None)).lower(),
            'repeat_count': '4' if event in ('pull_request', 'workflow_dispatch') or protected else '1',
            'duplicate_pr': str(duplicate or '')}


def main():
    event, ref = os.environ['GITHUB_EVENT_NAME'], os.environ['GITHUB_REF']
    requests = []
    if event == 'push' and not re.fullmatch(r'refs/heads/(main|master|milestone\d+|release/.+)', ref):
        repository = os.environ['GITHUB_REPOSITORY']
        sha = os.environ['GITHUB_SHA']
        request = Request(f'https://api.github.com/repos/{repository}/commits/{sha}/pulls', headers={
            'Authorization': 'Bearer ' + os.environ['GH_TOKEN'], 'Accept': 'application/vnd.github+json'})
        try:
            with urlopen(request, timeout=15) as response:
                requests = json.load(response)
        except Exception as error:
            # An unavailable API must never suppress required tests.
            print('PR lookup unavailable; running full CI: ' + type(error).__name__)
    result = decision(event, ref, sha=os.getenv('GITHUB_SHA', ''), pull_requests=requests)
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        for name, value in result.items():
            output.write(name + '=' + value + '\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
