import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.eval10.budget import EvalBudget
from inspectbeforebuy_api.eval10.dataset import load
from inspectbeforebuy_api.eval10.partial import PartialRunner, OWNER, FrozenMarket, requests_battery_photo
from inspectbeforebuy_api.eval10.workspace import DATASET, attach_image, review_image
from inspectbeforebuy_api.goal_messages import GoalMessages
from inspectbeforebuy_api.staging import StagingModel


class PartialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.budget = EvalBudget(Path(self.temp.name) / 'campaign.sqlite3')
        self.budget.initialize()
        self.data = load(DATASET)
        self.models = [StagingModel()] * 3
        self.runner = PartialRunner(self.budget, self.data)

    def tearDown(self):
        self.temp.cleanup()

    def image(self):
        raw = (DATASET.parents[1] / 'generated/A02.png').read_bytes()
        attach_image(self.budget, 'A02', raw, self.data)
        review_image(self.budget, 'A02', 'approved', 'fixture')

    def test_missing_fixture_pauses_without_advancing_seller_clock_or_repeating_models(self):
        first = self.runner.advance('D004', self.models, hold_images=True)
        second = self.runner.advance('D004', self.models, hold_images=True)
        self.assertEqual(first['state'], 'WAITING_ASSET')
        self.assertEqual(second['state'], 'WAITING_ASSET')
        self.assertEqual(first['identity'], second['identity'])
        self.assertEqual(second['payload']['virtual_minute'], 0)
        self.assertEqual(second['payload']['waiting_assets'], ['A02'])
        self.assertEqual(first['payload']['model_requests'], second['payload']['model_requests'])
        with self.budget.connect() as db:
            count = db.execute("SELECT COUNT(*) FROM partial_events WHERE kind='seller_request_sent'").fetchone()[0]
        self.assertEqual(count, 4)
        self.assertEqual(self.budget.status()['requests'], [])

    def test_resume_uses_actual_bytes_same_goal_and_receipt_then_runs_worker(self):
        before = self.runner.advance('D004', self.models, hold_images=True)
        self.image()
        resumed = self.runner.advance('D004', self.models)
        self.assertEqual(resumed['goal_id'], before['goal_id'])
        self.assertEqual(resumed['payload']['virtual_minute'], 15)
        self.assertTrue(all(v['applied'] for v in resumed['payload']['delivered'].values()))
        task = self.data['tasks'][3]
        worker, _, messages, _ = self.runner.open_worker(task, resumed['payload']['store'], self.models)
        inbox = [m for c in worker.repo.candidates(OWNER, resumed['goal_id'])
            for m in messages.list(OWNER, resumed['goal_id'], c['candidate_id'])['incoming']]
        self.assertEqual(len(inbox), 2)
        self.assertTrue(all(m['images'][0]['reading']['value'] == 95 for m in inbox))
        after = self.runner.advance('D004', self.models)
        self.assertGreater(resumed['payload']['model_requests'], before['payload']['model_requests'])
        self.assertEqual(resumed['payload']['model_requests'], after['payload']['model_requests'])
        self.assertEqual(len(after['payload']['delivered']), 2)

    def test_delivery_receipt_survives_crash_and_replay_without_new_timestamp(self):
        run = self.runner.advance('D004', self.models, hold_images=True)
        self.image()
        with patch.object(GoalMessages, 'receive', side_effect=RuntimeError('crash')):
            with self.assertRaisesRegex(RuntimeError, 'crash'):
                self.runner.advance('D004', self.models)
        saved = self.runner.get(run['identity'])['payload']['delivered']['event-0']['reply']
        resumed = self.runner.advance('D004', self.models)
        self.assertEqual(resumed['payload']['delivered']['event-0']['reply'], saved)

    def test_only_development_tasks_and_pinned_dataset_can_resume(self):
        with self.assertRaisesRegex(ValueError, 'development_only'):
            self.runner.advance('T001', self.models)
        self.runner.advance('D004', self.models, hold_images=True)
        self.runner.data = copy.deepcopy(self.data)
        self.runner.data['tasks'][0]['label'] += ' changed'
        with self.assertRaisesRegex(ValueError, 'dataset_changed'):
            self.runner.advance('D004', self.models)

    def test_market_does_not_expose_private_truth(self):
        task = copy.deepcopy(self.data['tasks'][3])
        before = FrozenMarket(task).snapshots
        task['world'] = {'secret': 'not shown to actor'}
        task['expected'] = {'outcome': 'secret'}
        after = FrozenMarket(task).snapshots
        self.assertEqual({k: v['raw'] for k, v in before.items()}, {k: v['raw'] for k, v in after.items()})

    def test_screen_photo_does_not_trigger_battery_photo_event(self):
        self.assertFalse(requests_battery_photo('Confirm battery health. Send a photo of the screen glass.'))
        self.assertTrue(requests_battery_photo('Please send current screenshots of Battery Health for that unit.'))
