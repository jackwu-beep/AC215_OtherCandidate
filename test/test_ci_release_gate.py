"""A release must not use PR results, another revision, failed tests or a missing aggregate."""
import copy
from pathlib import Path
import unittest

import yaml

from scripts.ci_release_gate import verify


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.revision = 'a' * 40
        self.run = {'id': 10, 'head_sha': self.revision, 'head_branch': 'main', 'event': 'push',
                    'path': '.github/workflows/pr-checks.yml', 'status': 'completed', 'conclusion': 'success',
                    'head_repository': {'full_name': 'owner/repo'}, 'html_url': 'https://github.com/owner/repo/actions/runs/10'}

    def request(self, path):
        if '/jobs?' in path:
            return [{'jobs': [{'name': 'CI passed', 'conclusion': 'success'}]}]
        return [{'workflow_runs': [self.run]}]

    def test_exact_main_revision_returns_linked_evidence(self):
        receipt = verify('owner/repo', self.revision, request=self.request)
        self.assertTrue(receipt['successful'])
        self.assertEqual(receipt['ci_run_id'], 10)
        self.assertEqual(receipt['revision'], self.revision)

    def test_other_revision_branch_repository_or_workflow_cannot_authorize_release(self):
        for changes in ({'head_sha': 'b' * 40}, {'head_branch': 'milestone5'}, {'event': 'pull_request'},
                        {'path': '.github/workflows/other.yml'}, {'head_repository': {'full_name': 'fork/repo'}}):
            with self.subTest(changes=changes):
                previous = self.run
                self.run = {**previous, **changes}
                with self.assertRaises(TimeoutError):
                    verify('owner/repo', self.revision, request=self.request, timeout=0)
                self.run = previous

    def test_failed_cancelled_or_skipped_ci_is_rejected(self):
        for conclusion in ('failure', 'cancelled', 'skipped', None):
            self.run['conclusion'] = conclusion
            with self.assertRaises(ValueError):
                verify('owner/repo', self.revision, request=self.request)

    def test_completed_workflow_without_successful_aggregate_is_rejected(self):
        for jobs in ([], [{'name': 'CI passed', 'conclusion': 'skipped'}]):
            def request(path):
                return [{'jobs': jobs}] if '/jobs?' in path else [{'workflow_runs': [self.run]}]
            with self.assertRaisesRegex(ValueError, 'aggregate'):
                verify('owner/repo', self.revision, request=request)

    def test_older_green_result_does_not_override_newer_failed_run(self):
        newer = {**copy.deepcopy(self.run), 'id': 11, 'conclusion': 'failure'}
        with self.assertRaises(ValueError):
            verify('owner/repo', self.revision, request=lambda path: [{'workflow_runs': [self.run, newer]}])

    def test_deployment_checks_ci_before_requesting_cloud_credentials(self):
        root = Path(__file__).resolve().parents[1]
        workflow = yaml.load((root / '.github/workflows/cloud-run.yml').read_text(), Loader=yaml.BaseLoader)
        job = workflow['jobs']['deploy']
        self.assertEqual(job['permissions']['actions'], 'read')
        steps = job['steps']
        gate = next(i for i, step in enumerate(steps) if 'scripts/ci_release_gate.py' in step.get('run', ''))
        auth = next(i for i, step in enumerate(steps) if step.get('uses', '').startswith('google-github-actions/auth@'))
        self.assertLess(gate, auth)


if __name__ == '__main__':
    unittest.main()
