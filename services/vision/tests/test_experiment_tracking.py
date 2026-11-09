"""W&B control-flow tests use fake training/SDK boundaries, not model evidence."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'services/vision/src'))

from inspectbeforebuy_vision.wandb_tracking import run_experiment, scalar_metrics
from inspectbeforebuy_vision.preparation import read_json, sha256, write_json


class RecordingSDK:
    def __init__(self):
        self.params, self.metrics, self.artifacts, self.summary = {}, [], [], {}
        self.status = 'RUNNING'
        self.created = 0
        self.id = 'fixture-run'
        self.url = 'https://wandb.ai/fixture-team/fixture/runs/fixture-run'

    def Settings(self, **kwargs):
        return kwargs

    def init(self, **kwargs):
        self.created += 1
        self.params = kwargs['config']
        self.init_kwargs = kwargs
        return self

    def define_metric(self, *args, **kwargs):
        pass

    def log(self, values):
        for key, value in values.items():
            if key != 'epoch':
                self.metrics.append((key, value, values.get('epoch')))

    def Artifact(self, *args, **kwargs):
        owner = self
        class Artifact:
            def add_file(self, path, name):
                if not Path(path).is_file():
                    raise FileNotFoundError(path)
                owner.artifacts.append((Path(path), name))
        return Artifact()

    def log_artifact(self, artifact):
        pass

    def finish(self, exit_code):
        self.status = 'FINISHED' if exit_code == 0 else 'FAILED'


class ExperimentTrackingTests(unittest.TestCase):
    def fixture(self, directory):
        root = Path(directory)
        write_json(root / 'config/vision_v1.json', {
            'seed': 42, 'epochs': 2, 'learning_rate': .001,
            'split_manifest': 'data/manifests/vision_split_v2.json',
        })
        write_json(root / 'data/manifests/vision_split_v2.json', {'fixture': True})
        write_json(root / 'data/manifests/vision_raw_v1.json', {'dataset_version': 'fixture_only'})
        write_json(root / 'artifacts/vision/current.json', {'model_dir': 'baseline'})
        (root / '.env').write_text('SECRET=must-not-be-tracked\n')
        self.events = []
        return root

    def split(self, root):
        self.events.append('verify_split')
        return {'samples': [{'split': p} for p in ('train', 'train', 'val', 'test')]}

    def train(self, root, run_id, *, on_epoch):
        self.events.append('train')
        for epoch in (1, 2):
            on_epoch({'epoch': epoch, 'train_loss': .5 / epoch,
                      'val': {'macro_f1': .5 + .1 * epoch, 'accuracy': .75}})
        directory = root / 'artifacts/vision' / run_id
        directory.mkdir(parents=True)
        (directory / 'classifier_head.pt').write_bytes(b'fake-weights-test-only')
        write_json(directory / 'manifest.json', {'head_sha256': sha256(directory / 'classifier_head.pt')})
        write_json(directory / 'training.json', {
            'test_used_in_training_or_selection': False, 'backbone_unchanged': True,
            'head_changed': True, 'selected_epoch': 2, 'selected_threshold': .5,
            'selected_validation_metrics': {'macro_f1': .7, 'accuracy': .75},
        })

    def evaluate(self, root, directory):
        self.events.append('evaluate')
        result = {
            'test': {'macro_f1': .6, 'accuracy': .75, 'confusion_matrix': [[1, 0], [1, 1]]},
            'test_with_abstention': {'macro_f1': .6, 'coverage': 1},
            'majority_baseline': {'macro_f1': .3},
        }
        write_json(directory / 'evaluation.json', result)
        return result

    def run_fixture(self, root, client, **kwargs):
        return run_experiment(root, 'fixture-run', sdk=client, entity='fixture-team', trainer=kwargs.pop('trainer', self.train),
                              evaluator=kwargs.pop('evaluator', self.evaluate), split_reader=self.split,
                              **kwargs)

    def test_one_run_contains_epochs_selection_test_provenance_and_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            original = (root / 'artifacts/vision/current.json').read_bytes()
            client = RecordingSDK()
            receipt = self.run_fixture(root, client)
            self.assertEqual(self.events, ['verify_split', 'train', 'evaluate'])
            self.assertEqual(client.created, 1)
            self.assertEqual(client.status, 'FINISHED')
            self.assertEqual(receipt['epoch_count'], 2)
            self.assertEqual(client.params['sample_counts']['train'], 2)
            self.assertEqual(client.summary['test_used_in_training_or_selection'], False)
            self.assertEqual(client.params['selection_data'], 'validation_only')
            self.assertIn(('train/loss', .25, 2), client.metrics)
            self.assertIn(('validation/macro_f1', .7, 2), client.metrics)
            self.assertIn(('test/macro_f1', .6, None), client.metrics)
            self.assertEqual((root / 'artifacts/vision/current.json').read_bytes(), original)
            self.assertTrue(receipt['active_model_unchanged'])
            self.assertIn('classifier_head.pt', {p.name for p, _ in client.artifacts})
            self.assertNotIn('.env', {p.name for p, _ in client.artifacts})
            self.assertEqual(client.init_kwargs['mode'], 'online')
            self.assertFalse(client.init_kwargs['save_code'])
            self.assertEqual(client.init_kwargs['resume'], 'never')

    def test_training_failure_marks_run_failed_and_does_not_evaluate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            def broken(*args, **kwargs):
                raise RuntimeError('fixture training failure')
            with self.assertRaisesRegex(RuntimeError, 'fixture training failure'):
                self.run_fixture(root, client, trainer=broken)
            self.assertEqual(client.status, 'FAILED')
            self.assertNotIn('evaluate', self.events)
            receipt = read_json(root / 'test/output/experiment-tracking/reports/fixture-run.json')
            self.assertEqual(receipt['status'], 'FAILED')
            self.assertEqual(receipt['error_type'], 'RuntimeError')

    def test_validation_only_run_never_calls_test_evaluator_or_logs_test_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            receipt = self.run_fixture(root, client, evaluate_test=False,
                                       experiment_parameters={'augmentation': 'fixture'})
            self.assertEqual(self.events, ['verify_split', 'train'])
            self.assertFalse(receipt['test_evaluated'])
            self.assertIsNone(receipt['test'])
            self.assertFalse(any(key.startswith('test/') for key, _, _ in client.metrics))
            self.assertEqual(client.params['evaluation_scope'], 'validation_only')
            self.assertFalse(client.summary['test_evaluated'])
            self.assertEqual(read_json(root / 'artifacts/vision/fixture-run/evaluation.json')['evaluation_scope'],
                             'validation_only')

    def test_expanded_configuration_is_logged_and_uploaded_instead_of_baseline_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            config = read_json(root / 'config/vision_v1.json')
            config.update(dataset_version='expanded-fixture', dataset_files_are_grayscale_rgb=True)
            write_json(root / 'config/expanded.json', config)
            client = RecordingSDK()
            receipt = self.run_fixture(root, client, evaluate_test=False, config_file='config/expanded.json')
            self.assertEqual(client.params['dataset_version'], 'expanded-fixture')
            self.assertEqual(receipt['config_sha256'], sha256(root / 'config/expanded.json'))
            names = [name for _, name in client.artifacts]
            self.assertIn('reproduction/config/expanded.json', names)
            self.assertNotIn('reproduction/config/vision_v1.json', names)

    def test_partial_training_requires_integrity_checks_and_uploads_changed_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            def partial(root, run_id, *, on_epoch):
                self.train(root, run_id, on_epoch=on_epoch)
                out = root / 'artifacts/vision' / run_id
                training = read_json(out / 'training.json')
                training.update(backbone_unchanged=False, frozen_trunk_unchanged=True,
                                batchnorm_unchanged=True, layer4_changed=True,
                                only_declared_parameters_trainable=True, checkpoint_roundtrip_verified=True)
                write_json(out / 'training.json', training)
                (out / 'layer4.pt').write_bytes(b'fixture-layer4-not-real-model')
                manifest = read_json(out / 'manifest.json')
                manifest['layer4_sha256'] = sha256(out / 'layer4.pt')
                write_json(out / 'manifest.json', manifest)
            receipt = self.run_fixture(root, client, trainer=partial, evaluate_test=False,
                                       training_mode='layer4_finetune')
            self.assertFalse(client.params['backbone_frozen'])
            self.assertIn('layer4_sha256', receipt)
            self.assertIn('model/layer4.pt', [name for _, name in client.artifacts])
            self.assertNotIn('evaluate', self.events)

    def test_partial_training_cannot_finish_if_batchnorm_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            def broken(root, run_id, *, on_epoch):
                self.train(root, run_id, on_epoch=on_epoch)
                path = root / 'artifacts/vision' / run_id / 'training.json'
                training = read_json(path)
                training.update(backbone_unchanged=False, batchnorm_unchanged=False)
                write_json(path, training)
            with self.assertRaisesRegex(ValueError, 'layer4 integrity'):
                self.run_fixture(root, client, trainer=broken, evaluate_test=False,
                                 training_mode='layer4_finetune')
            self.assertEqual(client.status, 'FAILED')

    def test_failed_run_id_cannot_overwrite_its_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            def broken(*args, **kwargs):
                raise RuntimeError('fixture failure')
            with self.assertRaises(RuntimeError):
                self.run_fixture(root, client, trainer=broken)
            path = root / 'test/output/experiment-tracking/reports/fixture-run.json'
            original = path.read_bytes()
            with self.assertRaisesRegex(ValueError, 'tracking receipt'):
                self.run_fixture(root, client)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(client.created, 1)

    def test_existing_checkpoint_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            path = root / 'artifacts/vision/fixture-run'
            path.mkdir()
            client = RecordingSDK()
            with self.assertRaisesRegex(ValueError, 'run already exists'):
                self.run_fixture(root, client)
            self.assertEqual(client.created, 0)

    def test_offline_run_is_not_reported_as_uploaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            receipt = self.run_fixture(root, client, mode='offline')
            self.assertEqual(receipt['status'], 'FINISHED')
            self.assertFalse(receipt['online_sync_finished'])
            self.assertIsNone(receipt['wandb_url'])
            self.assertEqual(client.init_kwargs['mode'], 'offline')

    def test_missing_workspace_fails_before_any_training_or_tracking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            from unittest.mock import patch
            with patch.dict('os.environ', {}, clear=True):
                with self.assertRaisesRegex(ValueError, 'workspace/team'):
                    run_experiment(root, 'fixture-run', sdk=client, trainer=self.train,
                                   evaluator=self.evaluate, split_reader=self.split)
            self.assertEqual(client.created, 0)
            self.assertEqual(self.events, [])

    def test_tracking_failure_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            def broken(*args, **kwargs):
                raise OSError('fixture tracking failure')
            client.log_artifact = broken
            with self.assertRaisesRegex(OSError, 'fixture tracking failure'):
                self.run_fixture(root, client)
            self.assertEqual(client.status, 'FAILED')

    def test_active_model_change_fails_the_tracking_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            def unexpected_activation(root, directory):
                result = self.evaluate(root, directory)
                write_json(root / 'artifacts/vision/current.json', {'model_dir': 'changed'})
                return result
            with self.assertRaisesRegex(ValueError, 'active model'):
                self.run_fixture(root, client, evaluator=unexpected_activation)
            self.assertEqual(client.status, 'FAILED')

    def test_nonfinite_metrics_are_rejected_and_structured_values_stay_in_artifacts(self):
        self.assertEqual(scalar_metrics({'f1': .7, 'classes': {'crack': {'recall': .8}},
                                         'confusion_matrix': [[1, 2], [3, 4]], 'checked': True}, 'test'),
                         {'test/f1': .7, 'test/classes/crack/recall': .8})
        with self.assertRaisesRegex(ValueError, 'nonfinite'):
            scalar_metrics({'f1': float('nan')}, 'test')

    def test_ineligible_training_report_cannot_finish_successfully(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.fixture(tmp)
            client = RecordingSDK()
            def contaminated(*args, **kwargs):
                self.train(*args, **kwargs)
                report = root / 'artifacts/vision/fixture-run/training.json'
                body = read_json(report)
                body['test_used_in_training_or_selection'] = True
                write_json(report, body)
            with self.assertRaisesRegex(ValueError, 'provenance'):
                self.run_fixture(root, client, trainer=contaminated)
            self.assertEqual(client.status, 'FAILED')
            self.assertNotIn('evaluate', self.events)


if __name__ == '__main__':
    unittest.main()
