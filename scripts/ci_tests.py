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

from scripts import ci_shards


def modules_under(directory, prefix):
    """Discover nested test modules without importing unrelated service environments."""
    return [prefix + '.' + '.'.join(path.relative_to(directory).with_suffix('').parts)
            for path in sorted(directory.rglob('test_*.py'))]


def module_names(group):
    if group == 'api':
        names = ci_shards.api_modules(ROOT)
    elif group == 'app':
        names = modules_under(ROOT / 'services/app/tests', 'services.app.tests')
    elif group == 'rag':
        names = modules_under(ROOT / 'services/rag/tests', 'services.rag.tests')
    elif group == 'vision':
        names = modules_under(ROOT / 'services/vision/tests', 'services.vision.tests')
        names.append('test.test_cloud_training')
    elif group == 'vertex':
        names = ['test.test_vertex_pipeline']
    else:
        raise ValueError('unknown_test_suite')
    return names


class TimedModuleSuite(unittest.TestSuite):
    def __init__(self, name, tests, timings):
        super().__init__([tests])
        self.name, self.timings = name, timings

    def run(self, result, debug=False):
        started = time.monotonic()
        try:
            return super().run(result, debug)
        finally:
            self.timings[self.name] = round(time.monotonic() - started, 3)


def suite_for(group, *, names=None, timings=None):
    names = module_names(group) if names is None else names
    loader = unittest.TestLoader()
    if timings is None:
        return loader.loadTestsFromNames(names)
    return unittest.TestSuite(TimedModuleSuite(name, loader.loadTestsFromName(name), timings) for name in names)


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('group', choices=['api', 'app', 'rag', 'vision', 'vertex'])
    parser.add_argument('--shard-index', type=int, default=0)
    parser.add_argument('--shard-count', type=int, default=1)
    args = parser.parse_args()
    if args.group == 'api' and not os.getenv('IBB_TEST_POSTGRES_URL'):
        parser.error('IBB_TEST_POSTGRES_URL must point to an isolated PostgreSQL test database')
    if not 0 <= args.shard_index < args.shard_count <= 32:
        parser.error('invalid shard index/count')
    if args.group != 'api' and args.shard_count != 1:
        parser.error('only API tests use parallel shards')
    os.chdir(ROOT)
    os.environ.update(IBB_ENV_FILE=os.devnull, LLM_PROVIDER='offline', WANDB_MODE='disabled')
    output = ROOT / 'test/output/ci' / args.group
    names, plan_id, timings = module_names(args.group), None, {}
    if args.shard_count > 1:
        assignment = ci_shards.plan(ROOT, args.shard_count)
        names = assignment['shards'][args.shard_index]['modules']
        plan_id = assignment['plan_id']
        output = output / 'shards' / str(args.shard_index)
    output.mkdir(parents=True, exist_ok=True)
    suite = suite_for(args.group, names=names, timings=timings)
    if not suite.countTestCases():
        raise ValueError('empty_test_suite')
    inventory = list(test_ids(suite))
    (output / 'discovery.json').write_text(json.dumps({
        'suite': args.group, 'modules': names, 'tests': inventory,
        'shard_index': args.shard_index, 'shard_count': args.shard_count, 'plan_id': plan_id,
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
              'modules': names, 'module_timings_seconds': timings,
              'shard_index': args.shard_index, 'shard_count': args.shard_count, 'plan_id': plan_id,
              'workflow_run_id': os.getenv('GITHUB_RUN_ID'),
              'workflow_sha': os.getenv('GITHUB_SHA')}
    (output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
