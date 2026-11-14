import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import xmlrunner


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), *(str(ROOT / 'services' / service / 'src') for service in ('api', 'app', 'rag', 'vision'))]


def suite_for(group):
    loader = unittest.TestLoader()
    if group == 'api':
        names = ['test.' + path.stem for path in sorted((ROOT / 'test').glob('test_*.py'))
                 if path.stem not in {'test_cloud_training', 'test_vertex_pipeline'}]
        names.append('services.api.tests.test_profile_removal')
    elif group == 'app':
        names = ['services.app.tests.' + path.stem for path in sorted((ROOT / 'services/app/tests').glob('test_*.py'))]
    elif group == 'rag':
        names = ['services.rag.tests.test_rag.CorpusTests']
    elif group == 'vision':
        names = ['services.vision.tests.' + path.stem for path in sorted((ROOT / 'services/vision/tests').glob('test_*.py'))]
        names.append('test.test_cloud_training')
    else:
        names = ['test.test_vertex_pipeline']
    return loader.loadTestsFromNames(names)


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
    result = xmlrunner.XMLTestRunner(output=str(output / 'junit'), verbosity=1).run(suite)
    report = {'suite': args.group, 'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
              'skipped': [{'test': test.id(), 'reason': reason} for test, reason in result.skipped],
              'successful': result.wasSuccessful()}
    (output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
