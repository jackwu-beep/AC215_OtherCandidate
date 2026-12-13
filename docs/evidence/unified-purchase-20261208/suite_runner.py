"""Local suite evidence; PostgreSQL skips remain explicit, never counted as passes."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

root = Path.cwd()
sys.path[:0] = [str(root), *(str(root / 'services' / service / 'src') for service in ('api', 'app', 'rag', 'vision'))]
from scripts.ci_tests import suite_for, test_ids
import xmlrunner

group = sys.argv[1]
output = Path('/tmp/ibb-workflow-evidence') / group
output.mkdir(parents=True, exist_ok=True)
suite = suite_for(group)
inventory = list(test_ids(suite))
started = time.monotonic()
result = xmlrunner.XMLTestRunner(output=str(output / 'junit'), verbosity=1).run(suite)
report = {'suite': group, 'base_revision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
          'working_tree': subprocess.check_output(['git', 'status', '--short'], text=True),
          'source_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in sorted((root / 'services' / group / 'src').rglob('*.py'))},
          'collected': len(inventory), 'tests': result.testsRun,
          'passed': result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
          'failures': [{'test': t.id(), 'traceback': e} for t, e in result.failures],
          'errors': [{'test': t.id(), 'traceback': e} for t, e in result.errors],
          'skipped': [{'test': t.id(), 'reason': reason} for t, reason in result.skipped],
          'duration_seconds': round(time.monotonic() - started, 3),
          'postgres_configured': bool(os.getenv('IBB_TEST_POSTGRES_URL')),
          'status': 'failed' if not result.wasSuccessful() else 'passed_with_skips' if result.skipped else 'passed'}
(output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
(output / 'discovery.json').write_text(json.dumps(inventory, indent=2) + '\n')
print(json.dumps({k: report[k] for k in ('suite', 'collected', 'tests', 'passed', 'status', 'duration_seconds')}))
raise SystemExit(not result.wasSuccessful())
