import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src')]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--repeats', type=int, default=4, choices=range(1, 11))
    parser.add_argument('--output', type=Path, default=ROOT / 'test/output/negotiation-acceptance')
    args = parser.parse_args()
    if not os.getenv('IBB_TEST_POSTGRES_URL'):
        parser.error('IBB_TEST_POSTGRES_URL is required for acceptance')
    os.environ.update(IBB_ENV_FILE=os.devnull, LLM_PROVIDER='offline')
    logging.disable(logging.CRITICAL)
    args.output.mkdir(parents=True, exist_ok=True)
    trials = []
    for trial in range(1, args.repeats + 1):
        suite = unittest.TestLoader().loadTestsFromNames(['test.test_goal_negotiation', 'services.app.tests.test_negotiation_view'])
        with (args.output / ('trial-' + str(trial) + '.log')).open('w') as stream:
            result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
        row = {'trial': trial, 'tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
            'skipped': len(result.skipped), 'successful': result.wasSuccessful() and not result.skipped}
        trials.append(row)
        print(json.dumps(row), flush=True)
    paths = ['contracts/purchase_goals.py', 'services/api/src/inspectbeforebuy_api/goal_negotiation.py',
        'services/api/src/inspectbeforebuy_api/goal_messages.py', 'services/api/src/inspectbeforebuy_api/purchase_goal_service.py',
        'services/api/src/inspectbeforebuy_api/purchase_goal_worker.py', 'services/api/src/inspectbeforebuy_api/investigation_questions.py',
        'services/api/src/inspectbeforebuy_api/investigation_messaging.py', 'services/api/src/inspectbeforebuy_api/investigator.py',
        'services/api/src/inspectbeforebuy_api/goal_checkout.py', 'services/api/src/inspectbeforebuy_api/goals_app.py',
        'services/app/src/inspectbeforebuy_app/negotiation_view.py', 'services/app/src/inspectbeforebuy_app/views/goals.py',
        'test/test_goal_negotiation.py', 'services/app/tests/test_negotiation_view.py', 'scripts/accept_negotiation.py']
    report = {'base_revision': subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip(),
        'trials': trials, 'postgresql_exercised': True,
        'files': {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
        'successful': all(t['successful'] for t in trials)}
    (args.output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    return 0 if report['successful'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
