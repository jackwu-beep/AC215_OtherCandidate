import io
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.run_local import LocalStack, check_docker


class DockerPreflightTests(unittest.TestCase):
    def test_available_compose_and_engine(self):
        with patch('scripts.run_local.subprocess.run', side_effect=[
                SimpleNamespace(stdout='v2.39.1\n'), SimpleNamespace(stdout='28.4.0\n')]):
            self.assertEqual(check_docker(), {'compose': '2.39.1', 'engine': '28.4.0'})

    def test_missing_docker_and_compose_have_actionable_errors(self):
        for error, message in [
                (FileNotFoundError(), 'Install Docker'),
                (subprocess.CalledProcessError(1, ['docker', 'compose']), 'Compose v2 is unavailable'),
                (subprocess.TimeoutExpired(['docker', 'compose'], 20), 'Compose v2 is unavailable')]:
            with self.subTest(error=error), patch('scripts.run_local.subprocess.run', side_effect=error):
                with self.assertRaisesRegex(ValueError, message):
                    check_docker()

    def test_old_or_unreadable_compose_is_rejected(self):
        for version in ('1.29.2', '', 'unknown'):
            with self.subTest(version=version), patch('scripts.run_local.subprocess.run',
                    return_value=SimpleNamespace(stdout=version)):
                with self.assertRaisesRegex(ValueError, 'v2 or later'):
                    check_docker()

    def test_socket_denial_is_distinct_from_an_engine_that_is_not_started(self):
        for detail in ('permission denied', 'connect: operation not permitted'):
            with self.subTest(detail=detail), patch('scripts.run_local.subprocess.run', side_effect=[
                    SimpleNamespace(stdout='2.39.1'),
                    subprocess.CalledProcessError(1, ['docker', 'info'], stderr=detail)]):
                with self.assertRaisesRegex(ValueError, 'socket access is denied'):
                    check_docker()

    def test_stopped_engine_and_timeout_have_distinct_recovery_instructions(self):
        for error, message in [
                (subprocess.CalledProcessError(1, ['docker', 'info'],
                    stderr='Cannot connect to the Docker daemon'), 'Start Docker Desktop'),
                (subprocess.TimeoutExpired(['docker', 'info'], 20), 'did not respond within 20 seconds')]:
            with self.subTest(error=error), patch('scripts.run_local.subprocess.run',
                    side_effect=[SimpleNamespace(stdout='2.39.1'), error]):
                with self.assertRaisesRegex(ValueError, message):
                    check_docker()

    def test_unavailable_engine_does_not_create_state_or_start_builds(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / 'not-created'
            stack = LocalStack(state, 'ibb-e2e-preflight')
            with patch('scripts.run_local.check_docker', side_effect=ValueError('access denied')), \
                    patch.object(stack, 'prepare') as prepare, patch.object(stack, 'run') as run, \
                    patch('sys.stdout', new_callable=io.StringIO):
                with self.assertRaisesRegex(ValueError, 'access denied'):
                    stack.up()
            self.assertFalse(state.exists())
            prepare.assert_not_called()
            run.assert_not_called()
