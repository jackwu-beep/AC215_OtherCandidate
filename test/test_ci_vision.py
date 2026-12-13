"""Promotion must fail closed before staging an image or issuing a cluster update."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts import ci_vision as ci
from scripts import kind_demo

ROOT = Path(__file__).resolve().parents[1]
METRICS = {'classes': {'crack': {'recall': 0.95}}, 'macro_f1': 0.95, 'coverage': 0.95}


class PromotionTests(unittest.TestCase):
    def test_validation_floors_are_inclusive_and_independent(self):
        self.assertEqual(ci.gate(METRICS), ci.LIMITS)
        for metric in ci.LIMITS:
            for invalid in (0.949, float('nan'), float('inf'), True, '1', 1.01):
                scores = deepcopy(METRICS)
                if metric == 'crack_recall':
                    scores['classes']['crack']['recall'] = invalid
                else:
                    scores[metric] = invalid
                with self.subTest(metric=metric, invalid=invalid), self.assertRaises(ValueError):
                    ci.gate(scores)

    def test_release_matches_checkout_validation_and_weights(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            model = ci.read_json(ROOT / 'artifacts/vision/resnet18-layer4-gray-v1/manifest.json')
            for name, key in [('classifier_head.pt', 'head_sha256'), ('layer4.pt', 'layer4_sha256')]:
                (directory / name).write_bytes(name.encode())
                model[key] = ci.sha256(directory / name)
            ci.write_json(directory / 'manifest.json', model)
            ci.write_json(directory / 'training.json', {'selected_threshold': model['confidence_threshold'],
                'selected_epoch': model['selected_epoch'], 'selected_validation_metrics': METRICS,
                'frozen_trunk_unchanged': True, 'batchnorm_unchanged': True, 'layer4_changed': True,
                'head_changed': True, 'test_used_in_training_or_selection': False})
            ci.write_json(directory / 'evaluation.json', {'validation': METRICS, 'test': {'macro_f1': 0}})
            receipt = {'schema': 'ibb-vision-promotion-v1', 'revision': ci.revision(ROOT),
                       'inputs': ci.inputs(ROOT), 'files': {p: ci.sha256(directory / p) for p in ci.FILES},
                       'pin': ci.pin(model), 'minimum': ci.LIMITS, 'validation': ci.gate(METRICS)}
            ci.write_json(directory / 'release.json', receipt)
            with patch.dict(os.environ, IBB_CI_VISION_BUNDLE=tmp):
                self.assertEqual(ci.candidate(ROOT), (directory.resolve(), receipt['pin']))
            for key, value in [('revision', 'stale'), ('inputs', {}), ('pin', {}), ('minimum', {}), ('validation', {})]:
                ci.write_json(directory / 'release.json', {**receipt, key: value})
                with self.subTest(key=key), self.assertRaises(ValueError):
                    ci.verify(ROOT, directory)
            ci.write_json(directory / 'release.json', receipt)
            (directory / 'layer4.pt').write_bytes(b'corrupt')
            with self.assertRaises(ValueError):
                ci.verify(ROOT, directory)

    def test_workflow_trains_before_image_lookup_and_verifies_before_deploy(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/pr-checks.yml').read_text())['jobs']
        def commands(job):
            return '\n'.join(step.get('run', '') for step in jobs[job]['steps'])
        for job, first, second in [('images', 'ci_vision.py train', 'ci_images.py prepare'),
                                   ('build', 'ci_vision.py verify', 'ci_images.py runtime'),
                                   ('deploy-gke', 'ci_vision.py verify', 'k8s_images.py')]:
            self.assertLess(commands(job).index(first), commands(job).index(second))
        self.assertIn('IBB_CI_VISION_BUNDLE', jobs['build']['env'])
        self.assertIn('IBB_CI_VISION_BUNDLE', jobs['deploy-gke']['env'])

    def test_kind_demo_is_internal_only_and_pins_model(self):
        names = {'api', 'app', 'vision', 'rag', 'db', 'qdrant'}
        pin = {'model_version': 'approved'}
        objects = list(kind_demo.resources(dict.fromkeys(names, 'local'), pin))
        specs = {o['metadata']['name']: o['spec']['template']['spec'] for o in objects if o['kind'] == 'Deployment'}
        self.assertEqual(set(specs), names)
        self.assertFalse(any(s['automountServiceAccountToken'] for s in specs.values()))
        self.assertTrue(all('type' not in o['spec'] for o in objects if o['kind'] == 'Service'))
        api = {x['name']: x.get('value') for x in specs['api']['containers'][0]['env']}
        self.assertEqual(json.loads(api['IBB_GOAL_VISION_MANIFEST_JSON']), pin)
        self.assertIsNone(api['IBB_DATABASE_URL'])
        self.assertEqual(api['LLM_PROVIDER'], 'offline')
