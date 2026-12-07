"""Cloud Run build context staging and generated deployment commands for the Vision API."""
import argparse
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('deploy_vision', ROOT / 'scripts/deploy_vision.py')
deploy_vision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy_vision)


def args(**overrides):
    values = dict(project='demo-project', region='us-central1', repository='inspectbeforebuy', service='ibb-vision',
                  tag=None, public=False, invoker=[], min_instances=0, max_instances=2)
    return argparse.Namespace(**{**values, **overrides})


class StageTests(unittest.TestCase):
    def test_stages_only_the_active_verified_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = deploy_vision.stage(Path(tmp) / 'ctx')
            context = Path(tmp) / 'ctx'
            pointer = json.loads((ROOT / 'artifacts/vision/current.json').read_text())['model_dir']
            self.assertEqual(json.loads((context / 'model/artifacts/vision/current.json').read_text())['model_dir'], pointer)
            self.assertEqual(deploy_vision.sha256(context / 'model' / pointer / 'classifier_head.pt'), manifest['head_sha256'])
            if manifest['schema_version'] == 'vision-layer4-model-v1':
                self.assertEqual(deploy_vision.sha256(context / 'model' / pointer / 'layer4.pt'), manifest['layer4_sha256'])
            self.assertEqual((context / 'Dockerfile').read_text(), (ROOT / 'services/vision/Dockerfile.cloudrun').read_text())
            self.assertTrue((context / 'src/inspectbeforebuy_vision/main.py').exists())
            # No other experiments, raw data, caches or credentials travel to Cloud Build.
            models = [p.name for p in (context / 'model/artifacts/vision').iterdir() if p.is_dir()]
            self.assertEqual(models, [Path(pointer).name])
            self.assertFalse(list(context.rglob('*.pth')) or list(context.rglob('.env*')) or list(context.rglob('__pycache__')))

    def test_tampered_head_or_non_empty_context_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'repo'
            for relative in ('services/vision', 'artifacts/vision', 'data/manifests'):
                shutil.copytree(ROOT / relative, root / relative, ignore=shutil.ignore_patterns('.venv', '__pycache__'))
            pointer = json.loads((root / 'artifacts/vision/current.json').read_text())['model_dir']
            with open(root / pointer / 'classifier_head.pt', 'ab') as head:
                head.write(b'tampered')
            with self.assertRaisesRegex(ValueError, 'classifier head'):
                deploy_vision.stage(Path(tmp) / 'ctx', root)
            busy = Path(tmp) / 'busy'
            busy.mkdir()
            (busy / 'file').write_text('x')
            with self.assertRaisesRegex(ValueError, 'empty'):
                deploy_vision.stage(busy)

    def test_layer4_bundle_is_staged_and_tampered_block_is_rejected(self):
        version = 'artifacts/vision/resnet18-layer4-gray-v1'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'repo'
            (root / 'services').mkdir(parents=True)
            (root / 'scripts').mkdir()
            shutil.copy2(ROOT / 'scripts/download_model_assets.py', root / 'scripts/download_model_assets.py')
            (root / 'services/vision').symlink_to(ROOT / 'services/vision', target_is_directory=True)
            (root / 'data').symlink_to(ROOT / 'data', target_is_directory=True)
            shutil.copytree(ROOT / version, root / version)
            (root / version / 'layer4.pt').write_bytes(b'staging-fixture-not-inference-weights')
            source_manifest = root / version / 'manifest.json'
            saved = json.loads(source_manifest.read_text())
            saved['layer4_sha256'] = deploy_vision.sha256(root / version / 'layer4.pt')
            source_manifest.write_text(json.dumps(saved))
            (root / 'artifacts/vision/current.json').write_text(json.dumps({'model_dir': version}))
            context = Path(tmp) / 'ctx'
            manifest = deploy_vision.stage(context, root)
            self.assertEqual(deploy_vision.sha256(context / 'model' / version / 'layer4.pt'), manifest['layer4_sha256'])
            (root / version / 'layer4.pt').write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'layer4'):
                deploy_vision.stage(Path(tmp) / 'bad', root)


class CommandTests(unittest.TestCase):
    manifest = {'model_version': 'resnet18-head-v2'}

    def test_private_by_default_with_model_tagged_image(self):
        image, steps = deploy_vision.commands(args(), Path('/ctx'), self.manifest)
        self.assertEqual(image, 'us-central1-docker.pkg.dev/demo-project/inspectbeforebuy/vision:resnet18-head-v2')
        self.assertEqual(steps[0][3:], ['builds', 'submit', '/ctx', '--tag', image])
        deploy = steps[1]
        self.assertIn('--no-allow-unauthenticated', deploy)
        self.assertNotIn('--allow-unauthenticated', deploy)
        self.assertEqual(deploy[deploy.index('--port') + 1], '8080')
        self.assertEqual(len(steps), 2)

    def test_public_flag_and_invokers(self):
        _, steps = deploy_vision.commands(args(public=True, invoker=['user:tf@example.edu']), Path('/ctx'), self.manifest)
        self.assertIn('--allow-unauthenticated', steps[1])
        self.assertEqual(steps[2][-4:], ['--member', 'user:tf@example.edu', '--role', 'roles/run.invoker'])


if __name__ == '__main__':
    unittest.main()
