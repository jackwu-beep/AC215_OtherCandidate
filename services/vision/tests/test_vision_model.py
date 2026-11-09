"""Data leakage, real parameter updates, frozen assets and prediction failure paths."""
import asyncio
import base64
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/vision/src')]

import torch
from PIL import Image

from inspectbeforebuy_vision.main import create_app
from inspectbeforebuy_vision.model import Predictor, load_backbone, state_digest
from inspectbeforebuy_vision.preparation import make_split, read_json, sha256, verified_split
from inspectbeforebuy_vision.preprocessing import decode_image, letterbox, transform
from inspectbeforebuy_vision.training import activate, fit_head, metrics, train

CONFIG = read_json(ROOT / 'config/vision_v1.json')


def image_bytes(image):
    stream = io.BytesIO()
    image.save(stream, format='PNG')
    return stream.getvalue()


async def request(app, path, method='GET', body=None):
    messages = []
    async def receive():
        return {'type': 'http.request', 'body': json.dumps(body).encode() if body is not None else b'', 'more_body': False}
    async def send(message):
        messages.append(message)
    scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'method': method,
             'path': path, 'raw_path': path.encode(), 'query_string': b'', 'headers': [(b'content-type', b'application/json')],
             'server': ('test', 8002), 'client': ('test', 123), 'scheme': 'http', 'root_path': ''}
    await app(scope, receive, send)
    return messages[0]['status'], json.loads(b''.join(m.get('body', b'') for m in messages[1:]))


class SplitTests(unittest.TestCase):
    def fixture(self):
        samples = []
        for label in ('crack', 'no_crack'):
            for i in range(40):
                sid = f'{label}_{i:02}'
                samples.append({'sample_id': sid, 'sha256': sid, 'pixel_sha256': sid,
                                'candidate_group_id': sid, 'original_filename': sid + '.png', 'label': label})
        # Exact copy and a differently encoded/rephotographed candidate must stay with the original.
        samples.extend([{**samples[0], 'sample_id': 'copy', 'original_filename': 'crack_00 (1).png'},
                        {**samples[1], 'sample_id': 'near', 'sha256': 'near', 'pixel_sha256': 'near', 'original_filename': 'near.png'}])
        samples.append({**samples[2], 'sample_id': 'conflict', 'sha256': 'conflict', 'pixel_sha256': 'conflict',
                        'original_filename': 'conflict.png', 'label': 'no_crack'})
        reviews = [{'sample_id': s['sample_id'], 'sha256': s['sha256'], 'decision': 'include', 'reason': 'reviewed'} for s in samples]
        return samples, reviews

    def test_groups_deduplication_quarantine_and_reproducibility(self):
        samples, reviews = self.fixture()
        first = make_split(samples, reviews, CONFIG)
        self.assertEqual(first, make_split(list(reversed(samples)), list(reversed(reviews)), CONFIG))
        self.assertEqual(len(first['deduplicated']), 1)
        self.assertEqual({s['sample_id'] for s in first['excluded']}, {'crack_02', 'conflict'})
        retained = {s['sample_id']: s for s in first['samples']}
        self.assertEqual(retained['near']['split'], retained['crack_01']['split'])
        for key in ('group_id', 'sha256', 'pixel_sha256'):
            by_split = {sp: {s[key] for s in first['samples'] if s['split'] == sp} for sp in ('train', 'val', 'test')}
            self.assertFalse(by_split['train'] & by_split['test'])
            self.assertFalse(by_split['train'] & by_split['val'])
            self.assertFalse(by_split['val'] & by_split['test'])
        for sp in ('val', 'test'):
            self.assertTrue(all(n >= 10 for n in first['group_counts'][sp].values()))

    def test_review_hash_and_coverage_are_required(self):
        samples, reviews = self.fixture()
        with self.assertRaises(ValueError):
            make_split(samples, reviews[:-1], CONFIG)
        reviews[0]['sha256'] = 'changed'
        with self.assertRaises(ValueError):
            make_split(samples, reviews, CONFIG)

    def test_generic_publisher_names_do_not_merge_unrelated_images(self):
        samples, reviews = self.fixture()
        for s in samples:
            s['original_filename'] = 'download.jpeg'
        result = make_split(samples, reviews, CONFIG)
        self.assertEqual(len(result['excluded']), 2)

    def test_dataset_hash_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in ('data/manifests/vision_raw_v1.json', 'data/manifests/vision_review_v1.json', 'config/vision_v1.json'):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(json.dumps(CONFIG) if path.startswith('config/') else '{}')
            sample = root / 'image.png'
            sample.write_bytes(b'original')
            split = {'input_hashes': {'raw': sha256(root / 'data/manifests/vision_raw_v1.json'),
                                     'review': sha256(root / 'data/manifests/vision_review_v1.json'),
                                     'config': sha256(root / 'config/vision_v1.json')},
                     'samples': [{'path': 'image.png', 'sample_id': 'image', 'sha256': sha256(sample)}]}
            (root / CONFIG['split_manifest']).write_text(json.dumps(split))
            verified_split(root)
            sample.write_bytes(b'tampered')
            with self.assertRaisesRegex(ValueError, 'raw image changed'):
                verified_split(root)


class TrainingTests(unittest.TestCase):
    def test_training_does_not_activate_and_checkpoint_can_be_rolled_back(self):
        import shutil
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'data').mkdir()
            for name in ('raw','cache','manifests'):
                (root/'data'/name).symlink_to(ROOT/'data'/name,target_is_directory=True)
            shutil.copytree(ROOT/'config',root/'config')
            for name in ('scripts','services'):
                (root/name).symlink_to(ROOT/name,target_is_directory=True)
            shutil.copytree(ROOT/'artifacts/vision/resnet18-head-v2',root/'artifacts/vision/resnet18-head-v2')
            pointer=root/'artifacts/vision/current.json'
            pointer.write_text(json.dumps({'model_dir': 'artifacts/vision/resnet18-head-v2'}))
            original=pointer.read_bytes()
            # Exercise full checkpoint creation with a tiny synthetic feature set;
            # real frozen-backbone integrity is still checked by train/activate.
            x=torch.arange(8*512,dtype=torch.float32).reshape(8,512)/4096
            y=torch.tensor([0,1]*4)
            with patch('inspectbeforebuy_vision.training.features',return_value=(x,y)):
                train(root,'rollback-trial')
            self.assertEqual(pointer.read_bytes(),original)
            activate(root,'rollback-trial')
            self.assertEqual(read_json(pointer)['model_dir'],'artifacts/vision/rollback-trial')
            activate(root,'resnet18-head-v2')
            self.assertEqual(read_json(pointer),json.loads(original))
            head=root/'artifacts/vision/rollback-trial/classifier_head.pt'
            head.write_bytes(b'corrupt')
            with self.assertRaises(ValueError): activate(root,'rollback-trial')
            self.assertEqual(read_json(pointer),json.loads(original))
            manifest=read_json(root/'artifacts/vision/rollback-trial/manifest.json')
            manifest['architecture']='mobilenet_v3_small'
            (root/'artifacts/vision/rollback-trial/manifest.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,'offline only'): activate(root,'rollback-trial')

    def test_letterbox_preserves_edges_and_shared_transform(self):
        image = Image.new('RGB', (100, 200), 'white')
        for y in range(200):
            image.putpixel((0, y), (255, 0, 0))
            image.putpixel((99, y), (0, 0, 255))
        canvas = letterbox(image, CONFIG['preprocessing'])
        self.assertEqual(canvas.size, (224, 224))
        self.assertEqual(canvas.getpixel((0, 0)), (123, 116, 103))
        self.assertGreater(canvas.getpixel((56, 100))[0], 240)
        self.assertGreater(canvas.getpixel((167, 100))[2], 240)
        self.assertEqual(tuple(transform(image, CONFIG['preprocessing']).shape), (3, 224, 224))
        self.assertTrue(torch.equal(transform(image, CONFIG['preprocessing']),
                                    transform(decode_image(image_bytes(image)), CONFIG['preprocessing'])))

    def test_head_updates_and_training_is_deterministic(self):
        config = copy.deepcopy(CONFIG)
        config.update(epochs=4, batch_size=8, learning_rate=0.02)
        generator = torch.Generator().manual_seed(12)
        x = torch.randn(32, 12, generator=generator)
        y = (x[:, 0] > 0).long()
        a, report = fit_head(x, y, x, y, config)
        b, repeated = fit_head(x, y, x, y, config)
        self.assertTrue(report['head_changed'])
        self.assertNotEqual(report['initial_head_state_sha256'], report['selected_head_state_sha256'])
        self.assertEqual(state_digest(a), state_digest(b))
        self.assertEqual(report, repeated)

    def test_abstentions_are_counted_as_errors(self):
        scored = metrics([0, 0, 1, 1], [0, -1, 1, -1])
        self.assertEqual(scored['accuracy'], 0.5)
        self.assertEqual(scored['coverage'], 0.5)
        self.assertEqual(scored['classes']['crack']['recall'], 0.5)

    def test_epoch_observer_receives_metrics_without_changing_the_training_history(self):
        config = copy.deepcopy(CONFIG)
        config.update(epochs=2, batch_size=8)
        generator = torch.Generator().manual_seed(12)
        x = torch.randn(16, 12, generator=generator)
        y = (x[:, 0] > 0).long()
        received = []
        def observer(row):
            received.append(copy.deepcopy(row))
            row['val']['macro_f1'] = -1  # An observer cannot rewrite the saved metrics.
        _, report = fit_head(x, y, x, y, config, on_epoch=observer)
        self.assertEqual(received, report['epochs'])
        self.assertEqual([r['epoch'] for r in received], [1, 2])

    def test_missing_model_is_unavailable_not_a_successful_prediction(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(tmp)
            async def run():
                async with app.router.lifespan_context(app):
                    self.assertEqual((await request(app, '/health'))[0], 200)
                    self.assertFalse((await request(app, '/health'))[1]['model_ready'])
                    self.assertEqual((await request(app, '/ready'))[0], 503)
                    self.assertEqual((await request(app, '/predict', 'POST', {'data_base64': 'YQ=='}))[0], 503)
            asyncio.run(run())


@unittest.skipUnless((ROOT / 'artifacts/vision/current.json').exists(), 'run make train for real-checkpoint tests')
class RealCheckpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.predictor = Predictor(ROOT)
        cls.sample = next(s for s in verified_split(ROOT)['samples'] if s['split'] == 'test' and (ROOT / s['path']).stat().st_size <= 5 * 1024 * 1024)
        cls.raw = (ROOT / cls.sample['path']).read_bytes()

    def test_frozen_backbone_and_reload_predictions(self):
        before = state_digest(self.predictor.backbone)
        result = self.predictor.predict(self.raw)
        reloaded = Predictor(ROOT).predict(self.raw)
        self.assertEqual(result, reloaded)
        self.assertEqual(before, state_digest(self.predictor.backbone))
        self.assertFalse(self.predictor.backbone.training)
        self.assertTrue(all(not p.requires_grad for p in self.predictor.backbone.parameters()))
        self.assertEqual(result['scope'], 'image')
        self.assertFalse(result['independent_device_verification'])

    def test_wrong_view_corrupt_and_blank_images_abstain(self):
        for raw, view in ((self.raw, 'back'), (b'broken', 'front_screen'),
                          (image_bytes(Image.new('RGB', (100, 100), 'white')), 'front_screen')):
            result = self.predictor.predict(raw, view)
            self.assertEqual(result['finding'], 'abstain')
            self.assertIsNone(result['model_score'])
            self.assertIsNone(result['score_type'])
            self.assertTrue(result['reason'])

    def test_low_confidence_abstains_without_a_score(self):
        predictor = Predictor(ROOT)
        predictor.manifest = predictor.manifest | {'confidence_threshold': 1.0}
        result = predictor.predict(self.raw)
        self.assertEqual(result['finding'], 'abstain')
        self.assertIsNone(result['model_score'])
        self.assertIsNone(result['score_type'])
        self.assertEqual(result['reason'], 'below_validation_selected_threshold')

    def test_changed_checkpoint_fails_integrity(self):
        relative = read_json(ROOT / 'artifacts/vision/current.json')['model_dir']
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / 'manifest.json').write_text((ROOT / relative / 'manifest.json').read_text())
            (path / 'classifier_head.pt').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'checkpoint integrity'):
                Predictor(ROOT, path)

    def test_http_prediction_validation_and_live_weights(self):
        app = create_app(ROOT)
        async def run():
            async with app.router.lifespan_context(app):
                self.assertEqual((await request(app, '/ready'))[0], 200)
                self.assertEqual((await request(app, '/predict', 'POST', {'data_base64': '%not-base64%'}))[0], 422)
                self.assertEqual((await request(app, '/predict', 'POST', {'data_base64': 'YQ==', 'view_type': 'unsupported'}))[0], 422)
                code, result = await request(app, '/predict', 'POST', {'data_base64': base64.b64encode(self.raw).decode()})
                self.assertEqual(code, 200)
                self.assertEqual(result, self.predictor.predict(self.raw))
        asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
