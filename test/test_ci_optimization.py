"""Fail-closed shard aggregation, real coverage merging and registry reuse contracts."""
import json
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from coverage.exceptions import DataError

from scripts import ci_images, ci_shards, ci_tests
from scripts.ci_container import command
from scripts.ci_workflow import decision

ROOT = Path(__file__).resolve().parents[1]


class ShardTests(unittest.TestCase):
    def fixture(self, root):
        (root / 'test').mkdir()
        for index in range(4):
            (root / f'test/test_fixture{index}.py').write_text('def test_case():\n    pass\n')
        assignment = ci_shards.plan(root, 2)
        for shard in assignment['shards']:
            directory = root / 'test/output/ci/api/shards' / str(shard['index'])
            directory.mkdir(parents=True)
            identity = {'revision': 'same-commit', 'plan_id': assignment['plan_id'],
                        'shard_index': shard['index'], 'shard_count': 2, 'modules': shard['modules']}
            tests = [name + '.test_case' for name in shard['modules']]
            (directory / 'discovery.json').write_text(json.dumps({**identity, 'tests': tests, 'count': len(tests)}))
            (directory / 'summary.json').write_text(json.dumps({**identity, 'tests': len(tests),
                'collected': len(tests), 'successful': True, 'failures': 0, 'errors': 0, 'duration_seconds': 2}))
        return assignment

    def test_complete_disjoint_deterministic_inventory(self):
        plan = ci_shards.plan(ROOT, 6)
        assigned = [name for shard in plan['shards'] for name in shard['modules']]
        self.assertEqual(sorted(assigned), sorted(ci_shards.api_modules(ROOT)))
        self.assertEqual(len(assigned), len(set(assigned)))
        self.assertEqual(plan, ci_shards.plan(ROOT, 6))
        for count in (0, 33):
            with self.assertRaises(ValueError):
                ci_shards.plan(ROOT, count)

    def test_complete_shards_collect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            report = ci_shards.collect(root, 2, 'same-commit')
            self.assertTrue(report['successful'])
            self.assertEqual(report['tests'], 4)
            self.assertEqual(report['module_count'], 4)

    def test_missing_failure_wrong_revision_and_assignment_are_rejected(self):
        changes = ({'successful': False, 'failures': 1}, {'revision': 'another-commit'},
                   {'modules': []}, {'tests': 1}, {'plan_id': 'another-plan'})
        for change in changes:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.fixture(root)
                path = root / 'test/output/ci/api/shards/0/summary.json'
                report = json.loads(path.read_text())
                path.write_text(json.dumps({**report, **change}))
                self.assertFalse(ci_shards.collect(root, 2, 'same-commit')['successful'])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            (root / 'test/output/ci/api/shards/1/discovery.json').unlink()
            self.assertFalse(ci_shards.collect(root, 2, 'same-commit')['successful'])

    def test_real_coverage_merge_keeps_lines_from_both_shards(self):
        # Child processes keep this fixture out of the real suite's active coverage collector.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'services/api/src/example.py'
            source.parent.mkdir(parents=True)
            source.write_text('def left():\n    return 1\ndef right():\n    return 2\n')
            (root / '.coveragerc').write_text('[run]\nsource = services/api/src\nrelative_files = True\ndata_file = test/output/ci/api/.coverage\n')
            for index, name in enumerate(('left', 'right')):
                data = root / 'test/output/ci/api/shards' / str(index) / '.coverage'
                data.parent.mkdir(parents=True)
                driver = root / f'driver{index}.py'
                driver.write_text(f'from example import {name}\n{name}()\n')
                env = {**os.environ, 'PYTHONPATH': str(source.parent) + os.pathsep + os.environ.get('PYTHONPATH', '')}
                subprocess.run([sys.executable, '-m', 'coverage', 'run', '--data-file=' + str(data), str(driver)],
                               cwd=root, env=env, check=True, capture_output=True)
            code = ('from pathlib import Path; from scripts.ci_shards import combine_coverage; '
                    'import coverage; combine_coverage(Path(__import__("sys").argv[1]), 2); '
                    'c=coverage.Coverage(data_file=__import__("sys").argv[1]+"/test/output/ci/api/.coverage"); '
                    'c.load(); assert sorted(c.get_data().lines("services/api/src/example.py")) == [1,2,3,4]')
            env = {**os.environ, 'PYTHONPATH': str(ROOT) + os.pathsep + os.environ.get('PYTHONPATH', '')}
            subprocess.run([sys.executable, '-c', code, str(root)], cwd=root, env=env, check=True, capture_output=True)
            second = root / 'test/output/ci/api/shards/1/.coverage'
            second.write_bytes(b'corrupt coverage database')
            with self.assertRaises(DataError):
                ci_shards.combine_coverage(root, 2)
            second.unlink()
            with self.assertRaisesRegex(ValueError, 'missing shard coverage'):
                ci_shards.combine_coverage(root, 2)

    def test_real_shard_runner_executes_assigned_modules_with_timing_and_junit(self):
        events = []
        class Outcomes(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                events.append('setup')

            def test_pass(self):
                events.append('test')

            @classmethod
            def tearDownClass(cls):
                events.append('teardown')

        name = '_ibb_ci_shard_fixture'
        module = types.ModuleType(name)
        module.Outcomes = Outcomes
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            previous = Path.cwd()
            try:
                with patch.dict(sys.modules, {name: module}), patch.object(ci_tests, 'ROOT', root), \
                     patch.object(ci_tests, 'module_names', return_value=[name, 'unassigned']), \
                     patch.object(ci_shards, 'plan', return_value={'plan_id': 'fixture-plan',
                         'shards': [{'modules': [name]}, {'modules': ['unassigned']}]}), \
                     patch.object(ci_tests.subprocess, 'check_output', return_value='commit'), \
                     patch('sys.argv', ['ci_tests.py', 'api', '--shard-index', '0', '--shard-count', '2']), \
                     patch.dict(os.environ, {'IBB_TEST_POSTGRES_URL': 'fixture-not-connected'}), \
                     redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(ci_tests.main(), 0)
            finally:
                os.chdir(previous)
            output = root / 'test/output/ci/api/shards/0'
            report = json.loads((output / 'summary.json').read_text())
            self.assertEqual(events, ['setup', 'test', 'teardown'])
            self.assertEqual(report['tests'], 1)
            self.assertEqual(report['modules'], [name])
            self.assertEqual(set(report['module_timings_seconds']), {name})
            self.assertTrue(list((output / 'junit').glob('*.xml')))


class RegistryTests(unittest.TestCase):
    def result(self, stdout='', stderr='', returncode=0):
        return subprocess.CompletedProcess([], returncode, stdout, stderr)

    def test_digest_required_and_only_explicit_missing_is_a_miss(self):
        digest = 'sha256:' + 'a' * 64
        with patch('scripts.ci_images.subprocess.run', return_value=self.result('Name: test\nDigest: ' + digest + '\n')):
            self.assertEqual(ci_images.registry_digest('example'), digest)
        with patch('scripts.ci_images.subprocess.run', return_value=self.result(stderr='manifest unknown', returncode=1)):
            self.assertIsNone(ci_images.registry_digest('example'))
        for error in ('unauthorized', 'denied', 'no such host', 'unexpected EOF'):
            with self.subTest(error=error), patch('scripts.ci_images.subprocess.run', return_value=self.result(stderr=error, returncode=1)):
                with self.assertRaises(RuntimeError):
                    ci_images.registry_digest('example')
        with patch('scripts.ci_images.subprocess.run', return_value=self.result('Digest: untrusted-tag')):
            with self.assertRaises(ValueError):
                ci_images.registry_digest('example')

    def test_ci_context_keys_exclude_source_and_include_dependency_locks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = ('tools/ci/Dockerfile.api', 'services/api/uv.lock', 'services/api/src/unrelated.py')
            for name in inputs:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('original')
            directory = root / 'contexts'
            spec = lambda: ci_images.specification('api-test', directory, root=root, repository='Team/Project')
            first = spec()
            self.assertTrue(first['reference'].startswith('ghcr.io/team/project/'))
            (root / inputs[2]).write_text('source change')
            self.assertEqual(first['key'], spec()['key'])
            (root / inputs[1]).write_text('dependency change')
            self.assertNotEqual(first['key'], spec()['key'])

    def test_receipt_rejects_wrong_inputs_and_external_digests(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'image.json'
            item = {'kind': 'api-test', 'key': 'abc', 'platform': 'linux/amd64',
                    'reference': 'ghcr.io/team/project/api-test:input-abc', 'image': 'ibb-ci-api-test:abc'}
            receipt = {'schema': 'ibb-ci-image-v1', **item, 'mode': 'registry',
                       'reference': 'ghcr.io/other/project/api-test@sha256:' + 'a'*64}
            path.write_text(json.dumps(receipt))
            with patch('scripts.ci_images.specification', return_value=item), patch('scripts.ci_images.subprocess.run') as run:
                with self.assertRaisesRegex(ValueError, 'pin this repository'):
                    ci_images.use('api-test', 'unused', path)
                receipt['key'] = 'different'
                path.write_text(json.dumps(receipt))
                with self.assertRaisesRegex(ValueError, 'does not match'):
                    ci_images.use('api-test', 'unused', path)
                run.assert_not_called()

    def test_registry_receipt_avoids_full_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            item = {'kind': 'api-test', 'key': 'abc', 'platform': 'linux/amd64',
                    'reference': 'ghcr.io/team/project/api-test:input-abc'}
            with patch('scripts.ci_images.specification', return_value=item), patch('scripts.ci_images.subprocess.run') as run:
                ci_images.record('api-test', 'unused', root, publish=True, digest='sha256:' + 'a'*64)
                run.assert_not_called()
            self.assertEqual(json.loads((root / 'image.json').read_text())['mode'], 'registry')
            self.assertFalse((root / 'image.tar').exists())

    def test_matching_registry_receipt_pulls_digest_and_verifies_loaded_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'image.json'
            item = {'kind': 'api-test', 'key': 'abc', 'platform': 'linux/amd64',
                    'reference': 'ghcr.io/team/project/api-test:input-abc', 'image': 'ibb-ci-api-test:abc'}
            digest = 'ghcr.io/team/project/api-test@sha256:' + 'a'*64
            path.write_text(json.dumps({'schema': 'ibb-ci-image-v1', **item, 'mode': 'registry',
                                       'reference': digest, 'cache_hit': True}))
            with patch('scripts.ci_images.specification', return_value=item), \
                 patch('scripts.ci_images.image_matches', return_value=True) as matches, \
                 patch('scripts.ci_images.subprocess.run') as run:
                ci_images.use('api-test', 'unused', path)
                self.assertEqual(run.call_args_list[0].args[0], ['docker', 'pull', digest])
                self.assertEqual(run.call_args_list[1].args[0], ['docker', 'tag', digest, item['image']])
                matches.assert_called_once_with(item, 'linux/amd64')


class InvocationTests(unittest.TestCase):
    def test_registry_tokens_never_enter_test_containers(self):
        result = command('ibb-ci-api-test:abc', ['python', 'scripts/ci_tests.py', 'api'],
                         environment={'GITHUB_TOKEN': 'do-not-forward', 'GH_TOKEN': 'also-secret',
                                      'IBB_TEST_POSTGRES_URL': 'postgres-test', 'GITHUB_SHA': 'revision'})
        joined = ' '.join(result)
        self.assertNotIn('do-not-forward', joined)
        self.assertNotIn('also-secret', joined)
        self.assertIn('IBB_TEST_POSTGRES_URL=postgres-test', result)
        self.assertNotIn('/var/run/docker.sock:/var/run/docker.sock', result)
        self.assertIn(str(ROOT) + ':' + str(ROOT), result)

    def test_pr_and_milestone_runs_cannot_be_deduplicated(self):
        prs = [{'number': 1, 'state': 'open', 'head': {'sha': 'commit'}}]
        for event, branch in (('pull_request', 'refs/pull/1/merge'), ('push', 'refs/heads/milestone5'),
                              ('push', 'refs/heads/main'), ('workflow_dispatch', 'refs/heads/feature')):
            result = decision(event, branch, sha='commit', pull_requests=prs)
            self.assertEqual(result['run_ci'], 'true')
            self.assertEqual(result['repeat_count'], '4')
        self.assertEqual(decision('push', 'refs/heads/feature', sha='commit', pull_requests=prs)['run_ci'], 'false')
        self.assertEqual(decision('push', 'refs/heads/feature', sha='new', pull_requests=prs)['run_ci'], 'true')
        self.assertEqual(decision('push', 'refs/heads/feature')['repeat_count'], '1')
