import json
import subprocess
import unittest
from pathlib import Path

from test.validate_runtime import docker_socket_denied

ROOT = Path(__file__).resolve().parents[1]


def rag_mounts(*files, service='rag'):
    command = ['docker', 'compose']
    for file in files:
        command.extend(['-f', file])
    command.extend(['config', '--format', 'json'])
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)['services'][service]['volumes']


class RagMountTests(unittest.TestCase):
    def test_vision_runtime_assets_are_read_only(self):
        volumes = rag_mounts('compose.yaml', service='vision')
        for target in ('/workspace/data', '/workspace/config', '/workspace/artifacts'):
            selected = [v for v in volumes if v['target'] == target]
            self.assertEqual(len(selected), 1)
            self.assertTrue(selected[0]['read_only'])

    def test_vision_jobs_can_write_data_and_model_artifacts(self):
        volumes = rag_mounts('compose.yaml', 'config/compose.vision-tools.yaml', service='vision')
        for target in ('/workspace', '/workspace/data', '/workspace/artifacts'):
            selected = [v for v in volumes if v['target'] == target]
            self.assertEqual(len(selected), 1)
            self.assertFalse(selected[0].get('read_only', False))
        self.assertTrue(next(v for v in volumes if v['target'] == '/workspace/config')['read_only'])

    def test_container_file_permissions_are_not_daemon_socket_denial(self):
        self.assertFalse(docker_socket_denied("PermissionError: [Errno 13] Permission denied: '/app/src/inspectbeforebuy_rag/__init__.py'"))
        self.assertTrue(docker_socket_denied('permission denied while trying to connect to the Docker daemon socket: dial unix /Users/tonylyu/.docker/run/docker.sock: connect: operation not permitted'))

    def test_runtime_data_remains_read_only(self):
        volumes = rag_mounts('compose.yaml')
        data = [v for v in volumes if v['target'] == '/workspace/data']
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]['read_only'])

    def test_job_override_replaces_data_mount_and_allows_outputs(self):
        volumes = rag_mounts('compose.yaml', 'config/compose.rag-tools.yaml')
        for target, source in (('/workspace', ROOT), ('/workspace/data', ROOT / 'data')):
            selected = [v for v in volumes if v['target'] == target]
            self.assertEqual(len(selected), 1)
            self.assertEqual(Path(selected[0]['source']).resolve(), source.resolve())
            self.assertFalse(selected[0].get('read_only', False))
        config = next(v for v in volumes if v['target'] == '/workspace/config')
        self.assertTrue(config['read_only'])


if __name__ == '__main__':
    unittest.main()
