import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import run_pipeline
from test import check_ms2
from test import check_docker


class PipelineTests(unittest.TestCase):
    def test_cold_start_prepares_assets_and_index_before_readiness_and_readonly_samples(self):
        with patch.object(run_pipeline, 'run') as run, patch.object(run_pipeline, 'smoke') as smoke, redirect_stdout(io.StringIO()):
            run_pipeline.pipeline()
        commands = [call.args[0] for call in run.call_args_list]
        index = next(i for i, cmd in enumerate(commands) if 'ensure-index' in cmd)
        ready = next(i for i, cmd in enumerate(commands) if '--wait' in cmd)
        self.assertLess(index, ready)
        self.assertTrue(all(next(i for i, cmd in enumerate(commands) if file in cmd and 'models' in cmd) < index
                            for file in ('scripts/rag.py', 'scripts/vision.py')))
        self.assertTrue(any('scripts/build_native.py' in cmd for cmd in commands))
        self.assertFalse(any('train' in cmd or 'down' in cmd for cmd in commands))
        smoke.assert_called_once()

    def test_skip_build_still_prepares_assets_verifies_index_and_checks_services(self):
        with patch.object(run_pipeline, 'run') as run, patch.object(run_pipeline, 'smoke') as smoke, redirect_stdout(io.StringIO()):
            run_pipeline.pipeline(skip_build=True)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertFalse(any('scripts/build_native.py' in cmd for cmd in commands))
        self.assertTrue(any('ensure-index' in cmd for cmd in commands))
        smoke.assert_called_once()

    def test_failed_asset_download_does_not_start_or_claim_ready_services(self):
        def run(command, *args):
            if 'models' in command:
                raise subprocess.CalledProcessError(1, command)
        with patch.object(run_pipeline, 'run', side_effect=run) as commands, patch.object(run_pipeline, 'smoke') as smoke:
            with self.assertRaises(subprocess.CalledProcessError):
                run_pipeline.pipeline(skip_build=True)
        self.assertFalse(any('--wait' in call.args[0] for call in commands.call_args_list))
        smoke.assert_not_called()

    def test_snapshot_copies_working_changes_without_host_cache_or_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'source'
            root.mkdir()
            (root / 'README.md').write_text('current working copy')
            (root / '.env').write_text('private fixture')
            (root / 'data/cache').mkdir(parents=True)
            (root / 'data/cache/model').write_text('cached fixture')
            destination = Path(directory) / 'clone'
            with patch.object(check_ms2.subprocess, 'run', return_value=SimpleNamespace(stdout=b'README.md\0')):
                check_ms2.snapshot(root, destination)
            self.assertEqual((destination / 'README.md').read_text(), 'current working copy')
            self.assertFalse((destination / '.env').exists())
            self.assertFalse((destination / 'data/cache').exists())

    def test_failed_cold_run_cleans_only_its_generated_project(self):
        calls = []
        def command(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if 'scripts/run_pipeline.py' in cmd:
                raise subprocess.CalledProcessError(1, cmd)
            return SimpleNamespace(returncode=0, stdout='synthetic-source-revision\n')
        with patch.object(check_ms2, 'snapshot'), patch.object(check_ms2.subprocess, 'run', side_effect=command), \
                patch.dict(os.environ, {'COMPOSE_PROJECT_NAME': 'existing-project', 'DEEPSEEK_API_KEY': 'private-fixture'}):
            with self.assertRaises(subprocess.CalledProcessError):
                check_ms2.check()
        cleanup, options = calls[-1]
        self.assertEqual(cleanup, ['docker', 'compose', 'down', '--volumes', '--rmi', 'local', '--remove-orphans'])
        self.assertTrue(options['env']['COMPOSE_PROJECT_NAME'].startswith('ibb-ms2-'))
        self.assertEqual(options['env']['DEEPSEEK_API_KEY'], '')
        self.assertFalse(Path(options['cwd']).exists())

    def test_workflow_worker_refuses_normal_app_execution(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            check_ms2.worker(Path('/tmp/uncreated-ms2-state.json'))

    def test_docker_check_removes_temporary_outputs_after_failure(self):
        folders = []
        def check(args, output):
            folders.append(output)
            (output / 'report.json').write_text('synthetic failure output')
            raise RuntimeError('synthetic failure')
        with patch.object(check_docker, 'check', side_effect=check), self.assertRaises(RuntimeError):
            check_docker.main(['--skip-build'])
        self.assertTrue(folders)
        self.assertTrue(all(not folder.exists() for folder in folders))


if __name__ == '__main__':
    unittest.main()
