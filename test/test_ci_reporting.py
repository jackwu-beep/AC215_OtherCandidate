"""CI contract checks: discovery, failed-test evidence and the full-source coverage gate."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import coverage

from scripts import ci_coverage, ci_tests


class DiscoveryTests(unittest.TestCase):
    def test_each_backend_module_and_nested_service_test_is_discovered(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ('test/test_goal.py', 'test/test_cloud_training.py', 'test/test_vertex_pipeline.py',
                         'services/api/tests/test_new.py', 'services/api/tests/nested/test_more.py',
                         'services/app/tests/test_ui.py', 'services/vision/tests/test_model.py',
                         'services/rag/tests/test_retrieval.py'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with patch.object(ci_tests, 'ROOT', root):
                self.assertEqual(ci_tests.module_names('api'), [
                    'test.test_goal', 'services.api.tests.nested.test_more', 'services.api.tests.test_new'])
                self.assertEqual(ci_tests.module_names('vision'), [
                    'services.vision.tests.test_model', 'test.test_cloud_training'])
                self.assertEqual(ci_tests.module_names('app'), ['services.app.tests.test_ui'])
                self.assertEqual(ci_tests.module_names('vertex'), ['test.test_vertex_pipeline'])
                self.assertEqual(ci_tests.module_names('rag'), ['services.rag.tests.test_retrieval'])
                with self.assertRaisesRegex(ValueError, 'unknown_test_suite'):
                    ci_tests.module_names('invalid')

    def test_actual_api_inventory_includes_new_monitoring_and_evaluation_tests(self):
        modules = ci_tests.module_names('api')
        self.assertIn('test.test_eval_campaign', modules)
        self.assertIn('test.test_traceroot_monitor', modules)
        self.assertIn('test.test_goal_media_migration', modules)
        self.assertIn('test.test_ci_reporting', modules)
        for path in (ci_tests.ROOT / 'services/api/tests').rglob('test_*.py'):
            expected = 'services.api.tests.' + '.'.join(path.relative_to(ci_tests.ROOT / 'services/api/tests').with_suffix('').parts)
            self.assertIn(expected, modules)


class RunnerReportingTests(unittest.TestCase):
    def run_fixture(self, *, failing):
        class Outcomes(unittest.TestCase):
            def test_pass(self):
                self.assertTrue(True)

            @unittest.skip('fixture dependency unavailable')
            def test_skip(self):
                self.fail('must remain skipped')

        if failing:
            def test_failure(self):
                self.fail('intentional CI reporter fixture')

            def test_error(self):
                raise RuntimeError('intentional CI reporter error')

            Outcomes.test_failure = test_failure
            Outcomes.test_error = test_error
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(Outcomes)
            previous = Path.cwd()
            try:
                with patch.object(ci_tests, 'ROOT', root), patch.object(ci_tests, 'suite_for', return_value=suite), \
                     patch.object(ci_tests, 'module_names', return_value=['fixture']), \
                     patch.object(ci_tests.subprocess, 'check_output', return_value='a' * 40), \
                     patch('sys.argv', ['ci_tests.py', 'api']), \
                     patch.dict(os.environ, {'IBB_TEST_POSTGRES_URL': 'fixture-not-connected'}), \
                     redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = ci_tests.main()
            finally:
                os.chdir(previous)
            output = root / 'test/output/ci/api'
            report = json.loads((output / 'summary.json').read_text())
            inventory = json.loads((output / 'discovery.json').read_text())
            junit = ''.join(path.read_text() for path in (output / 'junit').glob('*.xml'))
            self.assertEqual(inventory['count'], report['tests'])
            self.assertIn('fixture dependency unavailable', junit)
            self.assertEqual(len(report['skipped']), 1)
            return code, report, junit

    def test_failure_and_error_keep_nonzero_exit_and_uploadable_reports(self):
        code, report, junit = self.run_fixture(failing=True)
        self.assertEqual(code, 1)
        self.assertEqual((report['failures'], report['errors'], report['status']), (1, 1, 'failed'))
        self.assertFalse(report['successful'])
        self.assertIn('intentional CI reporter fixture', junit)
        self.assertIn('intentional CI reporter error', junit)

    def test_skipped_tests_remain_explicit_when_other_tests_pass(self):
        code, report, _ = self.run_fixture(failing=False)
        self.assertEqual(code, 0)
        self.assertEqual(report['status'], 'passed_with_skips')


class CoverageGateTests(unittest.TestCase):
    def publish_fixture(self, *, low=False, omitted=False, empty=False, threshold=None):
        # Coverage maintains process-global source-path and collector state. Exercise
        # the real publisher in a child so these fixtures cannot corrupt CI's own
        # all-API measurement when this suite is itself run under coverage.
        result = subprocess.run(
            [sys.executable, '-m', 'test.test_ci_reporting', '--coverage-fixture',
             json.dumps({'low': low, 'omitted': omitted, 'empty': empty, 'threshold': threshold})],
            cwd=ci_tests.ROOT, capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def isolated_fixture(self, *, low=False, omitted=False, empty=False, threshold=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / 'services/api/src/example'
            package.mkdir(parents=True)
            (package / '__init__.py').touch()
            used = package / 'used.py'
            used.write_text('\n'.join('value = ' + str(i) for i in range(1 if low else 8)) + '\n')
            (package / 'never_imported.py').write_text('\n'.join('unused = ' + str(i) for i in range(8 if low else 2)) + '\n')
            output = root / 'test/output/ci/api'
            output.mkdir(parents=True)
            config = (ci_tests.ROOT / '.coveragerc').read_text()
            if threshold is not None:
                config = config.replace('fail_under = 70', f'fail_under = {threshold}')
            if omitted:
                config += '\n[paths]\nsource = services/api/src\n'
                config = config.replace('[run]', '[run]\nomit = */never_imported.py')
            (root / '.coveragerc').write_text(config)
            previous = Path.cwd()
            try:
                os.chdir(root)
                if not empty:
                    cov = coverage.Coverage(config_file=str(root / '.coveragerc'))
                    cov.start()
                    exec(compile(used.read_text(), str(used), 'exec'), {})
                    cov.stop()
                    cov.save()
                with patch.object(ci_coverage.subprocess, 'check_output', return_value='b' * 40), \
                     patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(output / 'step-summary.md')}), \
                     redirect_stdout(io.StringIO()):
                    code = ci_coverage.publish(root)
            finally:
                os.chdir(previous)
            verification = json.loads((output / 'coverage-verification.json').read_text())
            report = json.loads((output / 'coverage.json').read_text()) if (output / 'coverage.json').exists() else None
            files = [p.relative_to(output).as_posix() for p in output.rglob('*') if p.is_file()]
            return code, verification, report, files

    def test_unimported_source_is_in_denominator_and_all_formats_exist(self):
        code, verification, report, files = self.publish_fixture()
        self.assertEqual(code, 0, verification)
        self.assertEqual(verification['percent_covered'], 80.0)
        self.assertEqual(verification['expected_source_files'], 3)
        self.assertTrue(verification['inventory_complete'])
        self.assertEqual(report['files']['services/api/src/example/never_imported.py']['summary']['covered_lines'], 0)
        for name in ('coverage.xml', 'coverage.json', 'coverage.md', 'htmlcov/index.html', 'step-summary.md'):
            self.assertIn(name, files)

    def test_low_coverage_fails_after_exporting_downloadable_reports(self):
        code, verification, _, files = self.publish_fixture(low=True)
        self.assertEqual(code, 1)
        self.assertFalse(verification['threshold_passed'])
        self.assertTrue(verification['inventory_complete'])
        for name in ('coverage.xml', 'coverage.json', 'htmlcov/index.html'):
            self.assertIn(name, files)

    def test_threshold_cannot_be_weakened_and_stricter_config_is_respected(self):
        code, receipt, _, _ = self.publish_fixture(threshold=50)
        self.assertEqual(code, 1)
        self.assertIn('at least 70', ' '.join(receipt['errors']))
        code, receipt, _, _ = self.publish_fixture(threshold=90)
        self.assertEqual(code, 1)
        self.assertEqual(receipt['minimum_percent'], 90)
        self.assertFalse(receipt['threshold_passed'])

    def test_function_definition_alone_does_not_count_as_tested_body(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / 'example.py'
            path.write_text('def untouched():\n    return 1\n\ndef partial(flag):\n'
                            '    if flag:\n        return 2\n    return 3\n')
            report = {'files': {'example.py': {'missing_lines': [2, 7], 'executed_lines': [1, 4, 5, 6],
                                              'summary': {'percent_covered': 66.67}}}}
            ci_coverage.gap_report(root, report, root)
            result = json.loads((root / 'coverage-gaps.json').read_text())
            functions = {f['function']: f['status'] for f in result['modules'][0]['functions']}
            self.assertEqual(functions, {'untouched': 'unexecuted', 'partial': 'partial'})

    def test_omitting_a_source_module_is_rejected(self):
        code, verification, _, _ = self.publish_fixture(omitted=True)
        self.assertEqual(code, 1)
        self.assertIn('without omitted modules', ' '.join(verification['errors']))

    def test_no_data_fails_instead_of_claiming_coverage(self):
        code, verification, _, _ = self.publish_fixture(empty=True)
        self.assertEqual(code, 1)
        self.assertIn('no measured coverage data', ' '.join(verification['errors']))

    def test_publisher_fixture_preserves_the_callers_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'services/api/src'
            source.mkdir(parents=True)
            probe = source / 'probe.py'
            probe.write_text('value = 1\n')
            config = root / '.coveragerc'
            config.write_text('[run]\nsource = services/api/src\nrelative_files = True\n')
            runner = root / 'runner.py'
            runner.write_text(
                'import sys\n'
                'sys.path.insert(0, ' + repr(str(ci_tests.ROOT)) + ')\n'
                'from test.test_ci_reporting import CoverageGateTests\n'
                'CoverageGateTests().publish_fixture()\n'
                'exec(compile(' + repr(probe.read_text()) + ', ' + repr(str(probe)) + ', "exec"), {})\n')
            data = root / '.coverage'
            report = root / 'coverage.json'
            subprocess.run([sys.executable, '-m', 'coverage', 'run', '--rcfile=' + str(config),
                            '--data-file=' + str(data), str(runner)],
                           cwd=root, capture_output=True, text=True, check=True)
            subprocess.run([sys.executable, '-m', 'coverage', 'json', '--rcfile=' + str(config),
                            '--data-file=' + str(data), '-o', str(report)],
                           cwd=root, capture_output=True, text=True, check=True)
            files = json.loads(report.read_text())['files']
            measured = next(value for name, value in files.items() if Path(name).name == 'probe.py')
            self.assertEqual(measured['executed_lines'], [1])


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--coverage-fixture':
        print(json.dumps(CoverageGateTests().isolated_fixture(**json.loads(sys.argv[2]))))
    else:
        unittest.main()
