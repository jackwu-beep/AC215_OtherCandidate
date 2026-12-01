"""Required-job and artifact contracts for GitHub Actions; no cloud or app calls."""
import unittest
from pathlib import Path

import yaml

from scripts.ci_gate import REQUIRED, successful

ROOT = Path(__file__).resolve().parents[1]


class AggregateTests(unittest.TestCase):
    def test_all_required_jobs_must_succeed(self):
        needs = {name: {'result': 'success'} for name in REQUIRED}
        self.assertTrue(successful(needs))
        for name in REQUIRED:
            for outcome in ('failure', 'cancelled', 'skipped', None):
                with self.subTest(job=name, outcome=outcome):
                    self.assertFalse(successful({**needs, name: {'result': outcome}}))
            self.assertFalse(successful({key: value for key, value in needs.items() if key != name}))
        self.assertFalse(successful({}))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.load((ROOT / '.github/workflows/pr-checks.yml').read_text(), Loader=yaml.BaseLoader)
        self.jobs = self.workflow['jobs']

    def test_every_branch_push_and_pull_request_are_checked(self):
        for event in ('push', 'pull_request'):
            self.assertEqual(self.workflow['on'][event], {})

    def test_aggregate_requires_all_jobs_and_rejects_any_non_success(self):
        aggregate = self.jobs['ci']
        self.assertEqual(set(aggregate['needs']), REQUIRED)
        self.assertEqual(aggregate['if'], 'always()')
        self.assertIn('python3 scripts/ci_gate.py', [step.get('run') for step in aggregate['steps']])
        for job in self.jobs.values():
            self.assertNotIn('continue-on-error', job)
            for step in job['steps']:
                self.assertNotIn('continue-on-error', step)

    def test_all_four_images_build_and_all_service_suites_run_independently(self):
        build = self.jobs['build']
        self.assertNotIn('if', build)
        self.assertEqual(build['strategy']['fail-fast'], 'false')
        rows = build['strategy']['matrix']['include']
        self.assertEqual({row['service'] for row in rows}, {'api', 'app', 'vision', 'rag'})
        for row in rows:
            self.assertTrue((ROOT / row['dockerfile']).is_file())
        services = self.jobs['services']
        self.assertEqual({row['suite'] for row in services['strategy']['matrix']['include']}, {'app', 'vision', 'rag', 'vertex'})
        self.assertNotIn('if', services)
        self.assertIn('postgres', self.jobs['api']['services'])
        self.assertIn('scripts/e2e.py', '\n'.join(step.get('run', '') for step in self.jobs['e2e']['steps']))

    def test_reports_are_uploaded_even_after_test_failure(self):
        for job_id in ('api', 'services', 'e2e'):
            upload = next(step for step in self.jobs[job_id]['steps'] if step.get('uses', '').startswith('actions/upload-artifact@'))
            self.assertEqual(upload['if'], 'always()')
            self.assertEqual(upload['with']['if-no-files-found'], 'error')
        steps = self.jobs['api']['steps']
        publish = next(step for step in steps if step.get('run') == 'services/api/.venv/bin/python scripts/ci_coverage.py')
        self.assertEqual(publish['if'], '${{ always() }}')
        negotiation = next(step for step in steps if 'scripts/accept_negotiation.py' in step.get('run', ''))
        self.assertEqual(negotiation['if'], '${{ !cancelled() }}')
