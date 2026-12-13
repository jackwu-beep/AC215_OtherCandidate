import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4

import xmlrunner


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.run_local import LocalStack


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state-dir', type=Path)
    parser.add_argument('--keep', action='store_true')
    parser.add_argument('--no-build', action='store_true', help='Use verified content-addressed runtime images')
    parser.add_argument('--skip-browser-install', action='store_true', help='Browser was installed by the CI setup step')
    args = parser.parse_args()
    project = 'ibb-e2e-' + uuid4().hex[:12]
    state = args.state_dir.resolve() if args.state_dir else ROOT / '.cache/local' / project
    if args.state_dir:
        project = json.loads((state / 'config.json').read_text())['project']
    if not project.startswith('ibb-e2e-'):
        parser.error('E2E requires its own ibb-e2e- project')
    output = ROOT / 'test/output/ci/e2e'
    output.mkdir(parents=True, exist_ok=True)
    stack = LocalStack(state, project)
    successful = False
    try:
        if not args.skip_browser_install:
            subprocess.run([sys.executable, '-m', 'playwright', 'install', 'chromium'], check=True)
        stack.up(0, 0, no_build=args.no_build)
        os.environ.update(IBB_E2E_STATE_DIR=str(state), IBB_E2E_OUTPUT=str(output))
        suite = unittest.defaultTestLoader.loadTestsFromName('test.e2e.test_user_flow')
        result = xmlrunner.XMLTestRunner(output=str(output / 'junit'), verbosity=2).run(suite)
        successful = result.wasSuccessful() and result.testsRun > 0 and not result.skipped
        summary = {'suite': 'e2e', 'tests': result.testsRun, 'failures': len(result.failures),
            'errors': len(result.errors), 'skipped': len(result.skipped), 'successful': successful,
            'revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()}
        (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    finally:
        if stack.config_file.exists():
            for command, name in [(('logs', '--no-color'), 'compose.log'), (('ps', '--all'), 'containers.txt')]:
                with (output / name).open('w') as stream:
                    try:
                        stack.run(*command, stdout=stream, stderr=subprocess.STDOUT, timeout=30)
                    except subprocess.SubprocessError as error:
                        stream.write(str(error))
            if not args.keep:
                stack.down(volumes=True)
    return 0 if successful else 1


if __name__ == '__main__':
    raise SystemExit(main())
