import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import build_native


class NativeBuildTests(unittest.TestCase):
    def build(self, codes):
        commands = []

        def start(command, **kwargs):
            if commands:
                self.assertTrue(commands[-1]['completed'])
            override = Path(command[command.index('-f', 3) + 1])
            self.assertIn('platform: linux/arm64', override.read_text())
            entry = {'command': command, 'completed': False}
            commands.append(entry)
            code = codes[len(commands) - 1]

            def wait():
                entry['completed'] = True
                return code

            return SimpleNamespace(stdout=io.StringIO('build log\n'), wait=wait)

        info = SimpleNamespace(returncode=0, stdout=json.dumps({'OSType': 'linux', 'Architecture': 'aarch64'}))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = io.StringIO()
            with patch.object(build_native, 'ROOT', root), \
                    patch.object(build_native.shutil, 'which', return_value='docker'), \
                    patch.object(build_native.platform, 'machine', return_value='arm64'), \
                    patch.object(build_native.subprocess, 'run', return_value=info), \
                    patch.object(build_native.subprocess, 'Popen', side_effect=start), \
                    redirect_stdout(output):
                code = build_native.main()
            report = json.loads(output.getvalue().splitlines()[-1])
            self.assertFalse((root / 'test/output').exists())
            self.assertTrue(all(not Path(entry['command'][5]).exists() for entry in commands))
        return code, report, [entry['command'] for entry in commands]

    def test_services_build_sequentially_with_cache_enabled(self):
        code, report, commands = self.build([0, 0, 0, 0])
        self.assertEqual(code, 0)
        self.assertEqual([command[-2:] for command in commands],
                         [['build', service] for service in ('api', 'rag', 'vision', 'app')])
        self.assertTrue(all('--no-cache' not in command for command in commands))
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['built_services'], ['api', 'rag', 'vision', 'app'])

    def test_failure_stops_before_other_images_export(self):
        code, report, commands = self.build([0, 1])
        self.assertEqual(code, 1)
        self.assertEqual(len(commands), 2)
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['failed_service'], 'rag')
        self.assertEqual(report['built_services'], ['api'])


if __name__ == '__main__':
    unittest.main()
