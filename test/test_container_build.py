"""Regression checks for image invalidation, exact reuse and locked downloads."""
from contextlib import contextmanager, redirect_stdout
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import container_build as images
from scripts import download_model_assets as assets
from scripts.run_local import LocalStack
from scripts import run_local

ROOT = Path(__file__).resolve().parents[1]


class ImageInputsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name) / 'repo'
        cls.root.mkdir()
        images.copy_input(ROOT / '.dockerignore', cls.root / '.dockerignore')
        for name in ('contracts', 'config', 'services/api', 'services/app', 'services/vision', 'services/rag'):
            images.copy_input(ROOT / name, cls.root / name)
        for name in ('connect_ebay_buyer.py', 'download_model_assets.py'):
            images.copy_input(ROOT / 'scripts' / name, cls.root / 'scripts' / name)
        for name in ('data/manifests', 'data/processed/iphone_guidance_v2/sections.jsonl'):
            images.copy_input(ROOT / name, cls.root / name)
        pointer = json.loads((ROOT / 'artifacts/vision/current.json').read_text())['model_dir']
        images.copy_input(ROOT / pointer, cls.root / pointer)
        images.copy_input(ROOT / 'artifacts/vision/current.json', cls.root / 'artifacts/vision/current.json')

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def plan(self, platform='linux/amd64'):
        return images.make_plan(Path(self.temp.name) / 'contexts', root=self.root, platform=platform)

    @contextmanager
    def changed(self, name, data=b'\n# change\n'):
        path = self.root / name
        old = path.read_bytes() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((old or b'') + data)
        try:
            yield
        finally:
            if old is None:
                path.unlink()
            else:
                path.write_bytes(old)

    def changed_services(self, before, after):
        return {name for name in images.SERVICES if before['services'][name]['key'] != after['services'][name]['key']}

    def test_agent_edit_invalidates_only_api(self):
        before = self.plan()
        with self.changed('services/api/src/inspectbeforebuy_api/agent/worker.py'):
            self.assertEqual(self.changed_services(before, self.plan()), {'api'})

    def test_each_service_source_and_dependency_lock_invalidates_its_image(self):
        before = self.plan()
        for service in ('app', 'vision', 'rag'):
            for name in ('src/__invalidation_probe__.py', 'uv.lock'):
                with self.subTest(service=service, name=name), self.changed('services/' + service + '/' + name):
                    self.assertEqual(self.changed_services(before, self.plan()), {service})

    def test_shared_contracts_invalidate_api_but_not_model_services(self):
        before = self.plan()
        with self.changed('contracts/__invalidation_probe__.py'):
            self.assertEqual(self.changed_services(before, self.plan()), {'api'})

    def test_tests_docs_credentials_and_mtime_do_not_invalidate_images(self):
        before = self.plan()
        path = self.root / 'services/vision/src/inspectbeforebuy_vision/main.py'
        os.utime(path, None)
        for name in ('docs/new.md', 'test/test_new.py', 'services/vision/.env',
                     'services/api/src/.env', 'services/app/src/__pycache__/probe.pyc'):
            with self.subTest(name=name), self.changed(name):
                self.assertEqual(self.changed_services(before, self.plan()), set())

    def test_model_manifest_and_rag_corpus_are_real_build_inputs(self):
        before = self.plan()
        pointer = json.loads((self.root / 'artifacts/vision/current.json').read_text())['model_dir']
        for name, expected in ((pointer + '/manifest.json', {'vision'}),
                ('data/processed/iphone_guidance_v2/sections.jsonl', {'rag'})):
            with self.subTest(name=name), self.changed(name, b'\n'):
                self.assertEqual(self.changed_services(before, self.plan()), expected)

    def test_tampered_active_weights_are_rejected_before_build(self):
        pointer = json.loads((self.root / 'artifacts/vision/current.json').read_text())['model_dir']
        with self.changed(pointer + '/classifier_head.pt', b'tampered'):
            with self.assertRaisesRegex(ValueError, 'classifier head'):
                self.plan()

    def test_platform_and_build_flags_cannot_reuse_an_incompatible_image(self):
        first = self.plan()
        self.assertEqual(self.changed_services(first, self.plan('linux/arm64')), set(images.SERVICES))
        context = Path(first['services']['api']['context'])
        self.assertNotEqual(images.fingerprint(context, platform='linux/amd64', build_args={}),
                            first['services']['api']['key'])

    def test_project_name_does_not_affect_image_identity(self):
        with patch('scripts.run_local.ROOT', self.root):
            first = LocalStack(Path(self.temp.name) / 'project-a', 'ibb-e2e-one').prepare('linux/amd64')
            second = LocalStack(Path(self.temp.name) / 'project-b', 'ibb-e2e-two').prepare('linux/amd64')
        self.assertEqual(self.changed_services(first, second), set())

    def test_only_api_is_built_when_other_exact_images_exist(self):
        plan = self.plan()
        present = {row['image']: row for name, row in plan['services'].items() if name != 'api'}
        built = []
        def run(command, **kwargs):
            if command[:3] == ['docker', 'image', 'inspect']:
                item = present.get(command[3])
                if not item:
                    return SimpleNamespace(returncode=1, stdout='')
                return SimpleNamespace(returncode=0, stdout=json.dumps([{'Os': 'linux', 'Architecture': 'amd64',
                    'Config': {'Labels': {images.LABEL: item['key']}}}]))
            self.assertEqual(command[:3], ['docker', 'buildx', 'build'])
            ref = command[command.index('--tag') + 1]
            item = next(row for row in plan['services'].values() if row['image'] == ref)
            present[ref] = item
            built.append(ref)
            return SimpleNamespace(returncode=0)
        with patch.object(images.subprocess, 'run', side_effect=run):
            report = images.build(plan)
        self.assertEqual(built, [plan['services']['api']['image']])
        self.assertEqual([row['service'] for row in report if not row['reused']], ['api'])

    def test_no_build_fails_closed_on_missing_or_mislabeled_image(self):
        plan = self.plan()
        for response in (SimpleNamespace(returncode=1, stdout=''),
                SimpleNamespace(returncode=0, stdout='[{"Os":"linux","Architecture":"amd64","Config":{"Labels":{}}}]')):
            with self.subTest(response=response), patch.object(images.subprocess, 'run', return_value=response) as run:
                with self.assertRaisesRegex(ValueError, 'prebuilt image missing'):
                    images.build(plan, no_build=True)
                self.assertEqual(run.call_count, 1)


class LaunchTests(unittest.TestCase):
    def test_prebuilt_images_resolve_dynamic_api_port_before_starting_app(self):
        plan = {'services': {name: {'image': 'ibb-runtime-' + name + ':' + 'a' * 64} for name in images.SERVICES}}
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            stack = LocalStack(Path(tmp), 'ibb-e2e-launch-unit')
            def compose(*args, **options):
                calls.append(args)
                if args[0] == 'port':
                    return SimpleNamespace(stdout='127.0.0.1:54321\n')
                if args[0] == 'up' and args[-1] == 'app':
                    environment = stack.env_file.read_text()
                    self.assertIn('http://127.0.0.1:54321', environment)
                    for item in plan['services'].values():
                        self.assertIn(item['image'], environment)
                return SimpleNamespace(returncode=0)
            with patch.object(stack, 'prepare', return_value=plan), \
                    patch.object(stack, 'run', side_effect=compose), \
                    patch.object(stack, 'urls', return_value={'api': 'http://127.0.0.1:54321', 'app': 'http://127.0.0.1:54322'}), \
                    patch.object(run_local, 'build_images', return_value=[]) as build, \
                    patch.object(run_local.subprocess, 'run', return_value=SimpleNamespace(returncode=0)), \
                    patch.object(run_local.subprocess, 'check_output', return_value='a' * 40), \
                    patch.object(run_local.urllib.request, 'build_opener') as opener, \
                    redirect_stdout(StringIO()):
                opener.return_value.open.return_value.__enter__.return_value.status = 200
                stack.up(0, 0, no_build=True)
            build.assert_called_once_with(plan, no_build=True)
        starts = [call for call in calls if call[0] == 'up']
        self.assertEqual([call[-1] for call in starts], ['api', 'app'])
        self.assertTrue(all('--no-build' in call for call in starts))
        self.assertFalse(any(call[0] == 'build' for call in calls))

    def test_missing_prebuilt_image_fails_before_compose_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = LocalStack(Path(tmp), 'ibb-e2e-missing-unit')
            with patch.object(stack, 'prepare', return_value={}), \
                    patch.object(stack, 'run') as compose, \
                    patch.object(run_local, 'build_images', side_effect=ValueError('prebuilt image missing')), \
                    patch.object(run_local.subprocess, 'run', return_value=SimpleNamespace(returncode=0)), \
                    patch.object(run_local.subprocess, 'check_output', return_value='a' * 40):
                with self.assertRaisesRegex(ValueError, 'prebuilt image missing'):
                    stack.up(0, 0, no_build=True)
            compose.assert_not_called()


class RegistryReuseTests(unittest.TestCase):
    plan = {'services': {name: {'key': 'a' * 64} for name in ('api', 'app')}}
    registry = 'us-east1-docker.pkg.dev/test-project/images'

    def test_reuses_immutable_digest(self):
        digest = 'sha256:' + 'b' * 64
        with patch.object(images.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=digest)):
            result = images.registry_images(self.plan, self.registry)
        self.assertTrue(all(row['exists'] and row['digest'] == digest for row in result.values()))

    def test_only_not_found_is_a_cache_miss(self):
        for message, missing in [('NOT_FOUND: image not found', True), ('PERMISSION_DENIED', False),
                                 ('Could not resolve host', False), ('authentication required', False)]:
            response = SimpleNamespace(returncode=1, stdout='', stderr=message)
            with self.subTest(message=message), patch.object(images.subprocess, 'run', return_value=response):
                if missing:
                    self.assertFalse(images.registry_images(self.plan, self.registry)['api']['exists'])
                else:
                    with self.assertRaises(RuntimeError):
                        images.registry_images(self.plan, self.registry)

    def test_invalid_registry_or_digest_is_rejected(self):
        with self.assertRaises(ValueError):
            images.registry_images(self.plan, 'https://other.example/repo')
        with patch.object(images.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='')):
            with self.assertRaisesRegex(ValueError, 'invalid image digest'):
                images.registry_images(self.plan, self.registry)


class LockedDownloadTests(unittest.TestCase):
    def test_valid_existing_bytes_require_no_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'weights'
            path.write_bytes(b'weights')
            with patch.object(assets.urllib.request, 'urlopen') as request:
                assets.download('https://example.test/model', path, hashlib.sha256(b'weights').hexdigest())
                request.assert_not_called()

    def test_corrupt_download_is_not_published_and_temporary_file_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'weights'
            with patch.object(assets.urllib.request, 'urlopen', return_value=BytesIO(b'wrong')):
                with self.assertRaisesRegex(ValueError, 'hash differs'):
                    assets.download('https://example.test/model', path, hashlib.sha256(b'right').hexdigest())
            self.assertFalse(path.exists())
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_successful_download_is_published_only_after_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'weights'
            with patch.object(assets.urllib.request, 'urlopen', return_value=BytesIO(b'weights')):
                assets.download('https://example.test/model', path, hashlib.sha256(b'weights').hexdigest())
            self.assertEqual(path.read_bytes(), b'weights')

    def test_lock_paths_cannot_escape_the_model_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                assets.child(Path(tmp), '../outside')


if __name__ == '__main__':
    unittest.main()
