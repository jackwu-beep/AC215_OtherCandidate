import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

import xmlrunner


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), *(str(ROOT / 'services' / service / 'src') for service in ('api', 'app', 'rag', 'vision'))]


def modules_under(directory, prefix):
    """Discover nested test modules without importing unrelated service environments."""
    return [prefix + '.' + '.'.join(path.relative_to(directory).with_suffix('').parts)
            for path in sorted(directory.rglob('test_*.py'))]


def module_names(group):
    if group == 'api':
        names = ['test.' + path.stem for path in sorted((ROOT / 'test').glob('test_*.py'))
                 if path.stem not in {'test_cloud_training', 'test_vertex_pipeline'}]
        names.extend(modules_under(ROOT / 'services/api/tests', 'services.api.tests'))
    elif group == 'app':
        names = modules_under(ROOT / 'services/app/tests', 'services.app.tests')
    elif group == 'rag':
        names = ['services.rag.tests.test_rag.CorpusTests']
    elif group == 'vision':
        names = modules_under(ROOT / 'services/vision/tests', 'services.vision.tests')
        names.append('test.test_cloud_training')
    elif group == 'vertex':
        names = ['test.test_vertex_pipeline']
    else:
        raise ValueError('unknown_test_suite')
    return names


def suite_for(group):
    return unittest.TestLoader().loadTestsFromNames(module_names(group))


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('group', choices=['api', 'app', 'rag', 'vision', 'vertex'])
    args = parser.parse_args()
    if args.group == 'api' and not os.getenv('IBB_TEST_POSTGRES_URL'):
        parser.error('IBB_TEST_POSTGRES_URL must point to an isolated PostgreSQL test database')
    os.chdir(ROOT)
    os.environ.update(IBB_ENV_FILE=os.devnull, LLM_PROVIDER='offline', WANDB_MODE='disabled')
    output = ROOT / 'test/output/ci' / args.group
    output.mkdir(parents=True, exist_ok=True)
    suite = suite_for(args.group)
    if not suite.countTestCases():
        raise ValueError('empty_test_suite')
    inventory = list(test_ids(suite))
    (output / 'discovery.json').write_text(json.dumps({
        'suite': args.group, 'modules': module_names(args.group), 'tests': inventory,
        'count': len(inventory)}, indent=2) + '\n')
    started = time.monotonic()
    result = xmlrunner.XMLTestRunner(output=str(output / 'junit'), verbosity=1).run(suite)
    report = {'suite': args.group, 'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
              'skipped': [{'test': test.id(), 'reason': reason} for test, reason in result.skipped],
              'successful': result.wasSuccessful(),
              'status': ('failed' if not result.wasSuccessful() else
                         'passed_with_skips' if result.skipped else 'passed'),
              'duration_seconds': round(time.monotonic() - started, 3),
              'collected': len(inventory),
              'workflow_run_id': os.getenv('GITHUB_RUN_ID'),
              'workflow_sha': os.getenv('GITHUB_SHA')}
    (output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
