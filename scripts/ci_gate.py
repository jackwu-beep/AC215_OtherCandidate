"""The aggregate check must fail on missing, skipped, cancelled or failed required jobs."""
import json
import os

# The build job also executes the full browser/HTTP E2E on those same images.
REQUIRED = {'plan', 'api-image', 'images', 'lint', 'api-tests', 'api', 'services', 'build'}


def successful(needs):
    return set(needs) == REQUIRED and all(needs[name].get('result') == 'success' for name in REQUIRED)


if __name__ == '__main__':
    needs = json.loads(os.environ['RESULTS'])
    print(json.dumps({name: job.get('result') for name, job in needs.items()}, indent=2))
    raise SystemExit(0 if successful(needs) else 1)
