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

    def test_ci_targets_integration_prs_and_releases(self):
        triggers = self.workflow['on']
        self.assertEqual(set(triggers), {'push', 'pull_request', 'workflow_dispatch'})
        self.assertEqual(triggers['push'], {'branches': ['main']})
        self.assertEqual(triggers['pull_request'], {'branches': ['milestone5', 'main']})
        self.assertEqual(triggers['workflow_dispatch']['inputs']['deploy_gke']['default'], 'false')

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
            {'runtime-api', 'runtime-app', 'runtime-vision', 'runtime-rag', 'browser-test'})
        for job in (images, self.jobs['api-image']):
            builder = next(step for step in job['steps'] if step.get('uses', '').startswith('docker/build-push-action@'))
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

    def test_browser_image_failure_does_not_block_api_tests(self):
        def ancestors(name):
            needs = self.jobs[name].get('needs', [])
            needs = [needs] if isinstance(needs, str) else needs
            return set(needs).union(*(ancestors(parent) for parent in needs))
        self.assertEqual(ancestors('api-tests'), {'plan', 'api-image'})
        self.assertNotIn('images', ancestors('api'))
        self.assertEqual(set(self.jobs['build']['needs']), {'plan', 'images'})
        self.assertNotIn('strategy', self.jobs['api-image'])
        prepare = next(step for step in self.jobs['api-image']['steps'] if step.get('id') == 'image')
        self.assertEqual(prepare['env']['IMAGE_KIND'], 'api-test')

    def test_each_backend_has_70_percent_coverage_and_downloadable_gaps(self):
        import coverage
        for suite in ('api', 'rag', 'vision'):
            config = ROOT / ('.coveragerc' if suite == 'api' else f'config/coverage-{suite}.ini')
            cov = coverage.Coverage(config_file=str(config))
            self.assertEqual(cov.get_option('run:source'), [f'services/{suite}/src'])
            self.assertGreaterEqual(cov.get_option('report:fail_under'), 70)
            self.assertFalse(cov.get_option('run:omit'))
            self.assertFalse(cov.get_option('report:omit'))
        steps = self.jobs['services']['steps']
        measure = next(step for step in steps if '--rcfile="config/coverage-' in step.get('run', ''))
        self.assertIn("matrix.suite == 'rag'", measure['if'])
        self.assertIn("matrix.suite == 'vision'", measure['if'])
        publish = next(step for step in steps if 'scripts/ci_coverage.py' in step.get('run', ''))
        self.assertIn('always()', publish['if'])

    def test_skipped_shards_do_not_trigger_empty_coverage_aggregation(self):
        condition = self.jobs['api']['if']
        self.assertIn("needs['api-image'].result == 'success'", condition)
        self.assertIn("needs['api-tests'].result == 'success'", condition)
        self.assertIn("needs['api-tests'].result == 'failure'", condition)
        self.assertNotIn("needs['api-tests'].result == 'skipped'", condition)

    def test_browser_image_bootstraps_node_before_install_and_smokes_chromium_as_ci_user(self):
        recipe = (ROOT / 'tools/ci/Dockerfile.browser').read_text()
        install_runtime = next(line for line in recipe.splitlines() if 'apt-get install' in line)
        self.assertIn('libatomic1', install_runtime.split())
        self.assertLess(recipe.index(install_runtime), recipe.index('playwright --version'))
        self.assertLess(recipe.index('playwright --version'), recipe.index('playwright install'))
        runtime_smoke = recipe.split('USER ci\n', 1)[1]
        self.assertIn('sync_playwright().start()', runtime_smoke)
        self.assertIn('p.chromium.launch()', runtime_smoke)
        self.assertIn(".evaluate('1 + 1') == 2", runtime_smoke)

    def test_cache_transfers_match_the_current_attempt(self):
        env = self.workflow['env']
        for key in ('github.run_id', 'github.run_attempt', 'github.sha'):
            self.assertIn(key, env['CI_EXCHANGE'])
        self.assertIn("github.ref == 'refs/heads/main'", env['CI_ARCHIVE'])
        self.assertIn('inputs.deploy_gke', env['CI_ARCHIVE'])
        saved, restored = set(), set()
        for job in self.jobs.values():
            for step in job['steps']:
                action = step.get('uses', '')
                if not action.startswith(('actions/cache/save@', 'actions/cache/restore@')):
                    continue
                self.assertEqual(step['if'], "env.CI_ARCHIVE != 'true'")
                cfg = step['with']
                self.assertTrue(cfg['key'].startswith('${{ env.CI_EXCHANGE }}-'))
                self.assertNotIn('restore-keys', cfg)
                pair = cfg['key'], cfg['path']
                if action.startswith('actions/cache/restore@'):
                    self.assertEqual(cfg['fail-on-cache-miss'], 'true')
                    restored.add(pair)
                elif 'matrix.' not in pair[0]:
                    saved.add(pair)
                else:
                    field = 'kind' if 'matrix.kind' in pair[0] else 'shard'
                    for value in job['strategy']['matrix'][field]:
                        saved.add(tuple(s.replace('${{ matrix.' + field + ' }}', value) for s in pair))
        self.assertEqual(len(saved), 12)
        self.assertEqual(saved, restored)

    def test_results_always_visible_and_release_reports_archived(self):
        for job_id in ('api-tests', 'api', 'services', 'build'):
            upload = next(step for step in self.jobs[job_id]['steps'] if step.get('uses', '').startswith('actions/upload-artifact@'))
            summary = next(step for step in self.jobs[job_id]['steps'] if 'REPORT_DIR' in step.get('env', {}))
            self.assertEqual(summary['if'], 'always()')
            self.assertIn('test -s "$REPORT_DIR/summary.json"', summary['run'])
            self.assertIn('GITHUB_STEP_SUMMARY', summary['run'])
            if job_id in ('api', 'services'):
                self.assertIn('coverage-gaps.md', summary['run'])
            self.assertEqual(upload['if'], "always() && env.CI_ARCHIVE == 'true'")
            self.assertEqual(upload['with']['if-no-files-found'], 'error')
        steps = self.jobs['api']['steps']
        publish = next(step for step in steps if 'scripts/ci_coverage.py' in step.get('run', ''))
        self.assertIn('always()', publish['if'])
        self.assertIn("steps.coverage_merge.outcome == 'success'", publish['if'])
        combine = next(step for step in steps if 'ci_shards.py combine --count 6' in step.get('run', ''))
        self.assertIn('always()', combine['if'])
        self.assertLess(steps.index(combine), steps.index(publish))
        negotiation = next(step for step in self.jobs['api-tests']['steps'] if 'scripts/accept_negotiation.py' in step.get('run', ''))
        self.assertIn('!cancelled()', negotiation['if'])
        self.assertIn('matrix.shard == 0', negotiation['if'])
        self.assertEqual(self.jobs['api-tests']['strategy']['fail-fast'], 'false')
