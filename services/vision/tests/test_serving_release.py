"""Serving integrity and preprocessing checks for the selected layer4 release."""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import torch
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'services/vision/src'))
from inspectbeforebuy_vision.model import Predictor, state_digest
from inspectbeforebuy_vision.preprocessing import transform
from inspectbeforebuy_vision.preparation import read_json, write_json
from inspectbeforebuy_vision.training import activate

VERSION = 'resnet18-layer4-gray-v1'


class ServingReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = Predictor(ROOT, ROOT / 'artifacts/vision' / VERSION)

    def test_reconstructs_exact_evaluated_backbone_and_freezes_all_parameters(self):
        self.assertEqual(state_digest(self.model.backbone), self.model.manifest['backbone_state_sha256'])
        self.assertFalse(any(p.requires_grad for module in (self.model.backbone, self.model.head) for p in module.parameters()))
        self.assertFalse(any(m.training for module in (self.model.backbone, self.model.head) for m in module.modules()))
        with self.assertRaisesRegex(ValueError, 'experiment loader'):
            Predictor(ROOT, ROOT / 'artifacts/vision/ms3-expansion-20261108-r1-original')

    def test_color_photo_matches_training_gray_export_before_letterboxing(self):
        image = Image.new('RGB', (100, 200), 'red')
        image.paste('blue', (0, 0, 50, 100))
        config = self.model.config['preprocessing']
        expected = transform(ImageOps.grayscale(image).convert('RGB'), {**config, 'color_mode': 'rgb'})
        self.assertTrue(torch.equal(transform(image, config), expected))
        self.assertFalse(torch.equal(transform(image, {**config, 'color_mode': 'rgb'}), expected))

    def test_partial_or_mismatched_bundle_cannot_activate_and_rollback_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'data').symlink_to(ROOT / 'data', target_is_directory=True)
            split = Path(self.model.config['split_manifest'])
            (root / split).parent.mkdir(parents=True)
            shutil.copyfile(ROOT / split, root / split)
            shutil.copytree(ROOT / 'config', root / 'config')
            for name in (VERSION, 'resnet18-head-v2'):
                shutil.copytree(ROOT / 'artifacts/vision' / name, root / 'artifacts/vision' / name)
            pointer = root / 'artifacts/vision/current.json'
            write_json(pointer, {'model_dir': 'artifacts/vision/resnet18-head-v2'})
            original = pointer.read_bytes()
            block = root / 'artifacts/vision' / VERSION / 'layer4.pt'
            saved = block.with_suffix('.saved')
            block.rename(saved)
            with self.assertRaisesRegex(ValueError, 'layer4 checkpoint integrity'):
                activate(root, VERSION)
            self.assertEqual(pointer.read_bytes(), original)
            block.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'layer4 checkpoint integrity'):
                activate(root, VERSION)
            saved.replace(block)
            manifest_path = block.parent / 'manifest.json'
            manifest = read_json(manifest_path)
            bad = copy.deepcopy(manifest)
            bad['backbone_state_sha256'] = '0' * 64
            write_json(manifest_path, bad)
            with self.assertRaisesRegex(ValueError, 'reconstructed backbone integrity'):
                activate(root, VERSION)
            self.assertEqual(pointer.read_bytes(), original)
            write_json(manifest_path, manifest)
            result = activate(root, VERSION)
            self.assertEqual(result['previous'], json.loads(original))
            self.assertEqual(Predictor(root).manifest['model_version'], VERSION)
            activate(root, 'resnet18-head-v2')
            self.assertEqual(read_json(pointer), json.loads(original))

    def test_rejects_unknown_schema_and_wrong_color_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            manifest = copy.deepcopy(self.model.manifest)
            for changes, message in (({'schema_version': 'unreviewed-v99'}, 'schema'),
                                     ({'config': {**manifest['config'], 'preprocessing': {**manifest['config']['preprocessing'], 'color_mode': 'rgb'}}}, 'preprocessing')):
                write_json(path / 'manifest.json', {**manifest, **changes})
                with self.assertRaisesRegex(ValueError, message):
                    Predictor(ROOT, path)


if __name__ == '__main__':
    unittest.main()
