"""Real layer4 gradients, frozen-parameter invariants and checkpoint round trips."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest

import torch
from torchvision.models import resnet18

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'services/vision/src'))
from inspectbeforebuy_vision.finetuning import configure, fit_layer4, load_experiment, trunk_features, logits
from inspectbeforebuy_vision.model import Predictor, load_backbone, state_digest
from inspectbeforebuy_vision.preparation import read_json, sha256, write_json


class FineTuningTests(unittest.TestCase):
    def setUp(self):
        torch.set_num_threads(2)
        torch.manual_seed(42)

    def fixture(self):
        backbone = resnet18(weights=None)
        backbone.fc = torch.nn.Identity()
        head = torch.nn.Linear(512, 2)
        x = torch.randn(4, 256, 4, 4)
        y = torch.tensor([0, 1, 0, 1])
        config = copy.deepcopy(read_json(ROOT / 'config/vision_v1.json'))
        config.update(epochs=2, batch_size=4)
        return backbone, head, x, y, config

    def test_only_layer4_convolutions_and_head_are_trainable(self):
        backbone, head, *_ = self.fixture()
        names = configure(backbone, head, unfreeze_layer4=True)
        self.assertTrue(names)
        self.assertTrue(all(name.startswith('layer4.') for name in names))
        self.assertTrue(all(p.requires_grad for p in head.parameters()))
        for module in backbone.modules():
            if isinstance(module, torch.nn.BatchNorm2d):
                self.assertFalse(module.training)
                self.assertFalse(any(p.requires_grad for p in module.parameters()))

    def test_real_backward_changes_layer4_but_preserves_trunk_and_batchnorm(self):
        backbone, head, x, y, config = self.fixture()
        initial = backbone.conv1.weight.detach().clone()
        observed = []
        report = fit_layer4(backbone, head, x, y, x, y, config,
                            unfreeze_layer4=True, on_epoch=observed.append)
        self.assertTrue(torch.equal(initial, backbone.conv1.weight))
        self.assertTrue(report['layer4_changed'])
        self.assertTrue(report['head_changed'])
        self.assertTrue(report['batchnorm_unchanged'])
        self.assertTrue(report['frozen_trunk_unchanged'])
        self.assertEqual(observed, report['epochs'])

    def test_matched_control_preserves_entire_backbone(self):
        backbone, head, x, y, config = self.fixture()
        before = state_digest(backbone)
        report = fit_layer4(backbone, head, x, y, x, y, config, unfreeze_layer4=False)
        self.assertTrue(report['head_changed'])
        self.assertFalse(report['layer4_changed'])
        self.assertEqual(state_digest(backbone), before)

    def test_test_images_cannot_enter_feature_cache(self):
        with self.assertRaisesRegex(ValueError, 'test images'):
            trunk_features(None, ROOT, [{'split': 'test'}], {})

    def test_saved_block_and_head_reload_and_corruption_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            backbone = load_backbone(ROOT)
            head = torch.nn.Linear(512, 2).eval()
            with torch.no_grad():
                backbone.layer4[0].conv1.weight.add_(0.0001)
            torch.save(backbone.layer4.state_dict(), out / 'layer4.pt')
            torch.save(head.state_dict(), out / 'classifier_head.pt')
            write_json(out / 'manifest.json', {
                'schema_version': 'vision-layer4-experiment-v1', 'runtime_compatible': False,
                'backbone_sha256': sha256(ROOT / 'data/cache/vision/resnet18-f37072fd.pth'),
                'head_sha256': sha256(out / 'classifier_head.pt'), 'layer4_sha256': sha256(out / 'layer4.pt'),
            })
            restored, restored_head = load_experiment(ROOT, out)
            self.assertEqual(state_digest(backbone), state_digest(restored))
            x = torch.randn(2, 256, 4, 4)
            with torch.no_grad():
                self.assertTrue(torch.equal(logits(backbone, head, x), logits(restored, restored_head, x)))
            with self.assertRaisesRegex(ValueError, 'experiment loader'):
                Predictor(ROOT, out)
            (out / 'layer4.pt').write_bytes(b'corrupt-fixture')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                load_experiment(ROOT, out)


if __name__ == '__main__':
    unittest.main()
