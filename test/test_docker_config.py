import json
import os
import subprocess
import tempfile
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
    def test_cold_copy_has_isolated_volumes_ports_and_build_contexts(self):
        from test.check_ms2 import snapshot
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'repo'
            root.mkdir()
            snapshot(ROOT, root)
            env = dict(os.environ, COMPOSE_PROJECT_NAME='ibb-ms2-config-test', DEEPSEEK_API_KEY='',
                       API_PORT='0', APP_PORT='0', API_BIND_HOST='127.0.0.1', APP_BIND_HOST='127.0.0.1')
            for key in ('COMPOSE_FILE', 'COMPOSE_PROFILES', 'COMPOSE_ENV_FILES'):
                env.pop(key, None)
            result = subprocess.run(['docker', 'compose', 'config', '--format', 'json'],
                                    cwd=root, env=env, capture_output=True, text=True, check=True)
            config = json.loads(result.stdout)
            self.assertFalse((root / '.env').exists())
            self.assertFalse((root / 'data/cache').exists())
            self.assertFalse((root / 'data/raw').exists())
            self.assertTrue(all(v['name'].startswith('ibb-ms2-config-test_') for v in config['volumes'].values()))
            for service in ('api', 'app'):
                port = config['services'][service]['ports'][0]
                self.assertEqual(port['published'], '0')
                self.assertEqual(port['host_ip'], '127.0.0.1')
            for service in ('api', 'app', 'rag', 'vision'):
                self.assertTrue(Path(config['services'][service]['build']['context']).resolve().is_relative_to(root.resolve()))
            self.assertEqual(config['services']['api']['environment']['DEEPSEEK_API_KEY'], '')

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
