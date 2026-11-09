"""Check that weighting is applied to real gradients and training budgets match."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import torch
from torchvision.models import resnet18

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'services/vision/src')]

from inspectbeforebuy_vision.expansion_training import batch_indices, class_weights, fit
from inspectbeforebuy_vision.preparation import read_json
from compare_vision_expansion import choose_arm


class ExpansionTrainingTests(unittest.TestCase):
    def test_weights_use_training_counts_in_explicit_label_order(self):
        y = torch.tensor([0] * 121 + [1] * 369)
        weights = class_weights(y)
        self.assertAlmostEqual(float(weights[0]), 490 / 242, places=6)
        self.assertAlmostEqual(float(weights[1]), 490 / 738, places=6)
        self.assertAlmostEqual(float(weights[0] * 121), float(weights[1] * 369), places=4)
        for bad in (torch.tensor([1, 1]), torch.tensor([0, 2]), torch.tensor([], dtype=torch.long)):
            with self.assertRaises(ValueError):
                class_weights(bad)

    def test_cyclic_batches_are_deterministic_cover_data_and_match_budget(self):
        for size in (274, 490):
            batches = list(batch_indices(size, 32, 16, 42))
            indices = torch.cat(batches)
            self.assertEqual(len(indices), 512)
            self.assertTrue(all(len(row) == 32 for row in batches))
            self.assertEqual(set(indices[:size].tolist()), set(range(size)))
            self.assertTrue(torch.equal(indices, torch.cat(list(batch_indices(size, 32, 16, 42)))))
        with self.assertRaises(ValueError):
            list(batch_indices(0, 32, 10, 42))

    def test_weighted_real_backward_preserves_frozen_layers_and_runs_fixed_budget(self):
        torch.set_num_threads(2)
        torch.manual_seed(42)
        backbone = resnet18(weights=None)
        backbone.fc = torch.nn.Identity()
        head = torch.nn.Linear(512, 2)
        x, y = torch.randn(4, 256, 4, 4), torch.tensor([0, 1, 1, 1])
        config = copy.deepcopy(read_json(ROOT / 'config/vision_v1.json'))
        config['batch_size'] = 4
        before = backbone.conv1.weight.detach().clone()
        real_loss = torch.nn.functional.cross_entropy
        with patch('inspectbeforebuy_vision.expansion_training.torch.nn.functional.cross_entropy',
                   wraps=real_loss) as observed:
            report = fit(backbone, head, x, y, x, y, config, steps_per_round=2, rounds=2)
        weighted = [call.kwargs['weight'] for call in observed.call_args_list if call.kwargs.get('weight') is not None]
        self.assertEqual(len(weighted), 4)
        self.assertTrue(all(torch.equal(weight, torch.tensor([2., 2/3])) for weight in weighted))
        self.assertEqual(report['optimizer_steps'], 4)
        self.assertEqual(report['examples_seen'], 16)
        self.assertEqual(len(report['epochs']), 2)
        self.assertTrue(torch.equal(backbone.conv1.weight, before))
        self.assertTrue(report['batchnorm_unchanged'])
        self.assertTrue(report['layer4_changed'])
        self.assertTrue(report['head_changed'])
        self.assertFalse(report['test_used_in_training_or_selection'])

    def test_tied_validation_scores_keep_original_data_control(self):
        results = {arm: {'validation': {'macro_f1': .95, 'coverage': 1.}} for arm in ('original', 'expanded')}
        self.assertEqual(choose_arm(results), 'original')
        results['expanded']['validation']['macro_f1'] = .96
        self.assertEqual(choose_arm(results), 'expanded')


if __name__ == '__main__':
    unittest.main()
