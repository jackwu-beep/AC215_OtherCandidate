"""Test checkpoint locks and leakage guards with explicitly synthetic fixtures."""
import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'services/vision/src')]

import evaluate_vision_expansion as runner
from inspectbeforebuy_vision.expansion_evaluation import (
    GrayscaleInputs, classify, context, partition_samples, selected_arm, summarize,
)
from inspectbeforebuy_vision.preparation import read_json, sha256, write_json
from inspectbeforebuy_vision.training import metrics


class ExpansionEvaluationTests(unittest.TestCase):
    def fixture(self, temporary):
        root = Path(temporary)
        config = read_json(ROOT / 'config/vision_v1.json')
        original, converted = [], []
        for index, part in enumerate(('train', 'val', 'test')):
            raw = root / f'data/raw/{part}.png'
            raw.parent.mkdir(parents=True, exist_ok=True)
            Image.new('RGB', (64, 96), (20 + index * 30, 50 + index * 20, 70 + index * 10)).save(raw)
            path = root / f'data/processed/{part}.png'
            path.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(raw) as image:
                ImageOps.grayscale(image).convert('RGB').save(path)
            base = {'sample_id': part, 'label': 'crack' if part == 'test' else 'no_crack',
                    'split': part, 'group_id': part, 'path': raw.relative_to(root).as_posix(),
                    'sha256': sha256(raw), 'pixel_sha256': hashlib.sha256(raw.read_bytes()).hexdigest()}
            original.append(base)
            converted.append({**base, 'source_id': 'screen_crack_v1',
                              'source_path': base['path'], 'source_sha256': base['sha256'],
                              'path': path.relative_to(root).as_posix(), 'sha256': sha256(path),
                              'pixel_sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        write_json(root / 'config/vision_v1.json', config)
        write_json(root / 'data/manifests/vision_raw_v1.json', {'samples': original})
        write_json(root / 'data/manifests/vision_review_v1.json', {'fixture': True})
        inputs = {'raw': 'data/manifests/vision_raw_v1.json', 'review': 'data/manifests/vision_review_v1.json',
                  'config': 'config/vision_v1.json'}
        legacy = {'samples': original, 'input_hashes': {k: sha256(root / path) for k, path in inputs.items()}}
        write_json(root / config['split_manifest'], legacy)
        evidence = root / 'docs/evidence/fixture'
        comparison = {'arms': {arm: 'fixture-' + arm for arm in ('original', 'expanded')},
                      'results': {}, 'validation_preferred_arm': 'original', 'test_evaluated': False}
        for arm in comparison['arms']:
            split_file = evidence / (arm + '-split.json')
            config_file = evidence / (arm + '-config.json')
            write_json(split_file, {'samples': converted})
            arm_config = {**config, 'dataset_files_are_grayscale_rgb': True,
                          'split_manifest': split_file.relative_to(root).as_posix()}
            write_json(config_file, arm_config)
            model = root / 'artifacts/vision' / comparison['arms'][arm]
            model.mkdir(parents=True)
            (model / 'classifier_head.pt').write_bytes(b'fixture-head-not-a-real-model')
            (model / 'layer4.pt').write_bytes(b'fixture-layer4-not-a-real-model')
            score = metrics([0], [0 if arm == 'original' else 1])
            manifest = {'schema_version': 'vision-layer4-experiment-v1', 'model_version': comparison['arms'][arm],
                        'config': arm_config, 'config_sha256': sha256(config_file),
                        'split_sha256': sha256(split_file), 'head_sha256': sha256(model / 'classifier_head.pt'),
                        'layer4_sha256': sha256(model / 'layer4.pt'), 'selected_epoch': 1, 'confidence_threshold': .5}
            write_json(model / 'manifest.json', manifest)
            write_json(model / 'training.json', {'test_used_in_training_or_selection': False,
                       'selected_epoch': 1, 'selected_threshold': .5, 'selected_validation_metrics': score})
            write_json(evidence / (arm + '-receipt.json'), {
                **{k: manifest[k] for k in ('config_sha256', 'split_sha256', 'head_sha256', 'layer4_sha256')},
                'test_evaluated': False, 'validation': score})
            comparison['results'][arm] = {'selected_epoch': 1, 'validation': score}
        path = evidence / 'comparison.json'
        write_json(path, comparison)
        serving = root / 'artifacts/vision/serving'
        serving.mkdir(parents=True)
        (serving / 'classifier_head.pt').write_bytes(b'fixture-serving-head')
        write_json(serving / 'manifest.json', {'model_version': 'serving', 'head_sha256': sha256(serving / 'classifier_head.pt')})
        write_json(serving / 'evaluation.json', {'model_version': 'serving',
                   'head_sha256': sha256(serving / 'classifier_head.pt'),
                   'split_sha256': sha256(root / config['split_manifest']), 'test': metrics([1], [1])})
        write_json(root / 'artifacts/vision/current.json', {'model_dir': 'artifacts/vision/serving'})
        return root, path, legacy, converted

    def test_model_selection_uses_validation_and_rejects_a_changed_winner(self):
        report = {'results': {a: {'validation': {'macro_f1': .9, 'coverage': 1}} for a in ('original', 'expanded')},
                  'validation_preferred_arm': 'original', 'test_evaluated': False}
        self.assertEqual(selected_arm(report), 'original')
        report['validation_preferred_arm'] = 'expanded'
        with self.assertRaisesRegex(ValueError, 'validation-only'):
            selected_arm(report)

    def test_lock_is_written_before_inference_and_test_runs_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, path, *_ = self.fixture(temporary)
            pointer_before = (root / 'artifacts/vision/current.json').read_bytes()
            def fake_predict(root, ctx, samples):
                self.assertTrue((path.parent / 'locked-test-selection.json').is_file())
                self.assertEqual(ctx['arm'], 'original')
                self.assertEqual({s['split'] for s in samples}, {'test'})
                return classify(samples, [[.1, .9]], ctx['manifest']['confidence_threshold'])
            with patch.object(runner, 'predict', side_effect=fake_predict) as called:
                report = runner.evaluate(root, path)
                self.assertEqual(report['test']['samples'], 1)
                self.assertTrue(report['checkpoint_fixed_before_test'])
                with self.assertRaisesRegex(ValueError, 'already exists'):
                    runner.evaluate(root, path)
                called.assert_called_once()
            self.assertEqual((root / 'artifacts/vision/current.json').read_bytes(), pointer_before)

    def test_threshold_cannot_change_after_the_selection_is_locked(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, path, *_ = self.fixture(temporary)
            runner.selection_lock(root, path)
            manifest_path = root / 'artifacts/vision/fixture-original/manifest.json'
            manifest = read_json(manifest_path)
            manifest['confidence_threshold'] = .9
            write_json(manifest_path, manifest)
            with patch.object(runner, 'predict') as called, self.assertRaises(ValueError):
                runner.evaluate(root, path)
            called.assert_not_called()

    def test_corrupted_layer4_checkpoint_is_rejected_before_loading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, path, *_ = self.fixture(temporary)
            (root / 'artifacts/vision/fixture-original/layer4.pt').write_bytes(b'corrupted')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                context(root, path, 'original')

    def test_changed_holdout_labels_and_identity_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, path, legacy, converted = self.fixture(temporary)
            split = {'samples': copy.deepcopy(converted)}
            split['samples'][-1]['label'] = 'no_crack'
            with self.assertRaisesRegex(ValueError, 'labels or source'):
                partition_samples(split, legacy, 'test')
            split['samples'][-1]['sample_id'] = 'another-phone'
            with self.assertRaisesRegex(ValueError, 'identities differ'):
                partition_samples(split, legacy, 'test')

    def test_color_image_cannot_silently_replace_the_grayscale_training_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, path, _, rows = self.fixture(temporary)
            ctx = context(root, path, 'original')
            row = copy.deepcopy(rows[-1])
            image = root / row['path']
            Image.new('RGB', (64, 96), (255, 0, 0)).save(image)
            row['sha256'] = sha256(image)
            with self.assertRaisesRegex(ValueError, 'grayscale RGB export'):
                GrayscaleInputs(root, [row], ctx['config'])[0]

    def test_exact_grayscale_export_loads_with_the_explicit_label_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, path, _, rows = self.fixture(temporary)
            ctx = context(root, path, 'original')
            tensor, label = GrayscaleInputs(root, [rows[-1]], ctx['config'])[0]
            self.assertEqual(tuple(tensor.shape), (3, 224, 224))
            self.assertEqual(label, 1)

    def test_abstention_remains_an_error_and_is_not_dropped(self):
        rows = [{'sample_id': 'x', 'label': 'crack'}]
        report = summarize(classify(rows, [[.55, .45]], .8), gated=True)
        self.assertEqual(report['samples'], 1)
        self.assertEqual(report['accuracy'], 0)
        self.assertEqual(report['coverage'], 0)
        self.assertEqual(report['abstentions_by_class'], [0, 1])

    def test_historical_serving_result_must_match_the_original_split(self):
        with tempfile.TemporaryDirectory() as temporary:
            root, path, *_ = self.fixture(temporary)
            baseline_path = root / 'artifacts/vision/serving/evaluation.json'
            baseline = read_json(baseline_path)
            baseline['split_sha256'] = 'different-split'
            write_json(baseline_path, baseline)
            with self.assertRaisesRegex(ValueError, 'same original test split'):
                runner.selection_lock(root, path)


if __name__ == '__main__':
    unittest.main()
