"""The supported native launcher must pass local configuration to a live worker."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import run_native


class NativeAgentTests(unittest.TestCase):
    def test_env_file_reaches_api_and_worker_and_shutdown_stops_every_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.env').write_text('LLM_PROVIDER=vertex\nLLM_MODEL=test-model\n'
                'LLM_BASE_URL=\nLLM_API_KEY=\n'
                'LLM_AUTH_MODE=adc\nLLM_GOOGLE_PROJECT=fixture-project\nLLM_GOOGLE_REGION=global\n'
                'GOOGLE_APPLICATION_CREDENTIALS=/fixture/service.json\nGOOGLE_CLOUD_PROJECT=fixture-project\nGOOGLE_CLOUD_LOCATION=global\n'
                'LLM_GOOGLE_ACCOUNT=fixture@example.invalid\nLLM_GCLOUD_COMMAND=/fixture/gcloud\n'
                'LLM_MAX_OUTPUT_TOKENS=777\nLLM_JSON_MODE=0\n'
                'IBB_DATABASE_URL=postgresql://fixture-only\nIBB_GCS_BUCKET=fixture-bucket\nGCS_AUTH_MODE=adc\n')
            started = []
            def start(command, **kwargs):
                process = Mock()
                process.poll.return_value = None
                started.append((command, kwargs['env'], process))
                return process
            response = Mock()
            response.__enter__ = Mock(return_value=SimpleNamespace(status=200))
            response.__exit__ = Mock(return_value=False)
            opener = Mock()
            opener.open.return_value = response
            with patch.object(run_native, 'ROOT', root), patch.dict(os.environ, {}, clear=True), \
                 patch.object(Path, 'exists', return_value=True), \
                 patch.object(run_native.subprocess, 'Popen', side_effect=start), \
                 patch.object(run_native.urllib.request, 'build_opener', return_value=opener), \
                 patch.object(run_native.time, 'sleep', side_effect=KeyboardInterrupt):
                self.assertEqual(run_native.main(), 0)
            api = next(env for command, env, _ in started if 'inspectbeforebuy_api.main:app' in command)
            worker = next(env for command, env, _ in started if 'inspectbeforebuy_api.agent.worker' in command)
            for env in (api, worker):
                self.assertEqual(env['LLM_PROVIDER'], 'vertex')
                self.assertEqual(env['LLM_MODEL'], 'test-model')
                self.assertEqual(env['LLM_API_KEY'], '')
                self.assertEqual(env['LLM_AUTH_MODE'], 'adc')
                self.assertEqual(env['GOOGLE_APPLICATION_CREDENTIALS'], '/fixture/service.json')
                self.assertEqual(env['GOOGLE_CLOUD_PROJECT'], 'fixture-project')
                self.assertEqual(env['GOOGLE_CLOUD_LOCATION'], 'global')
                self.assertEqual(env['LLM_GOOGLE_PROJECT'], 'fixture-project')
                self.assertEqual(env['LLM_GOOGLE_REGION'], 'global')
                self.assertEqual(env['LLM_GOOGLE_ACCOUNT'], 'fixture@example.invalid')
                self.assertEqual(env['LLM_GCLOUD_COMMAND'], '/fixture/gcloud')
                self.assertEqual(env['LLM_JSON_MODE'], '0')
                self.assertEqual(env['LLM_MAX_OUTPUT_TOKENS'], '777')
                self.assertEqual(env['AGENT_EMBEDDED_WORKER'], '0')
                self.assertEqual(env['IBB_DATABASE_URL'], 'postgresql://fixture-only')
                self.assertEqual(env['IBB_GCS_BUCKET'], 'fixture-bucket')
                self.assertEqual(env['GCS_AUTH_MODE'], 'adc')
            self.assertEqual(len(started), 5)
            for _, _, process in started:
                process.terminate.assert_called_once()
                process.wait.assert_called_once()


if __name__ == '__main__':
    unittest.main()
