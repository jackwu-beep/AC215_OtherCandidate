"""Required-job and artifact contracts for GitHub Actions; no cloud or app calls."""
import unittest
import re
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

    def test_env_expressions_use_only_contexts_available_at_their_scope(self):
        # GitHub validates workflow/job env before assigning a runner. A YAML
        # parser accepts runner.temp here, but GitHub rejects the entire workflow.
        scopes = [('workflow', self.workflow.get('env', {}), {'github', 'secrets', 'inputs', 'vars'})]
        allowed = {'github', 'needs', 'strategy', 'matrix', 'vars', 'secrets', 'inputs'}
        scopes.extend((name, job.get('env', {}), allowed) for name, job in self.jobs.items())
        for scope, environment, contexts in scopes:
            for name, value in environment.items():
                for expression in re.findall(r'\$\{\{(.*?)\}\}', str(value), flags=re.S):
                    expression = re.sub(r"'(?:[^']|'')*'", "''", expression)
                    references = re.findall(r'(?<![\w.])([A-Za-z_]\w*)\s*(?:\.|\[)', expression)
                    with self.subTest(scope=scope, variable=name):
                        self.assertLessEqual(set(references), contexts)
                        self.assertNotRegex(expression, r'\bhashFiles\s*\(')

    def test_aggregate_requires_all_jobs_and_rejects_any_non_success(self):
        aggregate = self.jobs['ci']
        self.assertEqual(set(aggregate['needs']), REQUIRED)
        self.assertIn('always()', aggregate['if'])
        self.assertIn("needs.plan.outputs.run_ci != 'false'", aggregate['if'])
        self.assertIn('python3 scripts/ci_gate.py', [step.get('run') for step in aggregate['steps']])
        for job in self.jobs.values():
            self.assertNotIn('continue-on-error', job)
            for step in job['steps']:
                self.assertNotIn('continue-on-error', step)

    def test_all_images_and_service_suites_are_required(self):
        images = self.jobs['images']
        self.assertEqual(set(images['strategy']['matrix']['kind']),
            {'runtime-api', 'runtime-app', 'runtime-vision', 'runtime-rag', 'api-test', 'browser-test'})
        builder = next(step for step in images['steps'] if step.get('uses', '').startswith('docker/build-push-action@'))
        self.assertEqual(builder['if'], "steps.image.outputs.exists != 'true'")
        self.assertEqual(builder['with']['push'], "${{ github.event_name != 'pull_request' }}")
        self.assertIn('org.opencontainers.image.source=', builder['with']['labels'])
        self.assertEqual(self.jobs['api-tests']['strategy']['matrix']['shard'], ['0', '1', '2', '3', '4', '5'])
        self.assertIn('postgres', self.jobs['api-tests']['services'])
        services = self.jobs['services']
        self.assertEqual({row['suite'] for row in services['strategy']['matrix']['include']}, {'app', 'vision', 'rag', 'vertex'})
        steps = self.jobs['build']['steps']
        verify = next(step for step in steps if 'ci_images.py runtime' in step.get('run', ''))
        browser = next(step for step in steps if 'scripts/e2e.py' in step.get('run', ''))
        self.assertNotIn('if', verify)
        self.assertNotIn('if', browser)
        self.assertIn('--no-build', browser['run'])
        self.assertIn('--skip-browser-install', browser['run'])
        self.assertLess(steps.index(verify), steps.index(browser))

    def test_reports_are_uploaded_even_after_test_failure(self):
        for job_id in ('api-tests', 'api', 'services', 'build'):
            upload = next(step for step in self.jobs[job_id]['steps'] if step.get('uses', '').startswith('actions/upload-artifact@'))
            self.assertEqual(upload['if'], 'always()')
            self.assertEqual(upload['with']['if-no-files-found'], 'error')
        steps = self.jobs['api']['steps']
        publish = next(step for step in steps if 'scripts/ci_coverage.py' in step.get('run', ''))
        self.assertIn('always()', publish['if'])
        combine = next(step for step in steps if 'ci_shards.py combine --count 6' in step.get('run', ''))
        self.assertIn('always()', combine['if'])
        self.assertLess(steps.index(combine), steps.index(publish))
        negotiation = next(step for step in self.jobs['api-tests']['steps'] if 'scripts/accept_negotiation.py' in step.get('run', ''))
        self.assertIn('!cancelled()', negotiation['if'])
        self.assertIn('matrix.shard == 0', negotiation['if'])
        self.assertEqual(self.jobs['api-tests']['strategy']['fail-fast'], 'false')
