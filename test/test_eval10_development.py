from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.eval10.budget import EvalBudget
from inspectbeforebuy_api.eval10.dataset import load
from inspectbeforebuy_api.eval10.development import DevelopmentRunner, REMAINING
from inspectbeforebuy_api.eval10.partial import OWNER
from inspectbeforebuy_api.eval10.workspace import DATASET, attach_image, review_image
from inspectbeforebuy_api.goal_messages import GoalMessages
from inspectbeforebuy_api.staging import StagingModel


class DevelopmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.budget = EvalBudget(Path(self.temp.name) / 'campaign.sqlite3')
        self.budget.initialize()
        self.data = load(DATASET)
        self.models = [StagingModel()] * 3
        self.runner = DevelopmentRunner(self.budget, self.data, attempt='development-completion-v1')
        for asset in ('A02', 'A04', 'B01', 'C02'):
            attach_image(self.budget, asset, (DATASET.parents[1] / 'generated' / (asset + '.png')).read_bytes(), self.data)
            review_image(self.budget, asset, 'approved', 'fixture')

    def tearDown(self):
        self.temp.cleanup()

    def test_seven_cases_use_real_workflow_and_terminal_replay_is_free(self):
        for task_id in REMAINING:
            with self.subTest(task_id=task_id):
                run = self.runner.advance(task_id, self.models)
                expected = {'D003': 'VERIFY_PRICE', 'D008': 'NO_SUITABLE_OPTION'}.get(task_id, 'BUY_READY')
                self.assertEqual(run['state'], expected)
                decision = run['payload']['decision']
                self.assertFalse(decision['order_submitted'])
                for advice in decision['recommendations']:
                    self.assertTrue(advice['coverage_reviewed'])
                    self.assertTrue(all(f['requirement_status'] == 'MET' for f in advice['findings']))
                for audit in run['payload'].get('closed_price_audit', {}).values():
                    self.assertEqual(audit['sent_after_final_reply'], [])
                    self.assertTrue(audit['outbox_count_unchanged'])
                repeated = self.runner.advance(task_id, self.models)
                self.assertEqual(repeated, self.runner.get(run['identity']))
                self.assertEqual(repeated['payload']['model_requests'], run['payload']['model_requests'])
                self.assertFalse(self.budget.status()['formal_enabled'])
        self.assertEqual(self.budget.status()['requests'], [])

    def test_delayed_text_does_not_satisfy_observation_and_late_image_refreshes_price(self):
        before = self.runner.advance('D005', self.models, hold_images=True)
        self.assertEqual(before['state'], 'WAITING_ASSET')
        self.assertEqual(before['payload']['virtual_minute'], 1)
        self.assertEqual(len(before['payload']['delivered']), 2)
        task = next(t for t in self.data['tasks'] if t['task_id'] == 'D005')
        _, service, _, _ = self.runner.open_worker(task, before['payload']['store'], self.models)
        self.assertEqual(service.view(OWNER, before['goal_id'])['recommendations'], [])
        worker, _, messages, _ = self.runner.open_worker(task, before['payload']['store'], self.models)
        sent = [s for c in worker.repo.candidates(OWNER, before['goal_id'])
            for s in messages.list(OWNER, before['goal_id'], c['candidate_id'])['outgoing']]
        self.assertEqual(len(sent), 2)
        repeated = self.runner.advance('D005', self.models, hold_images=True)
        self.assertEqual(repeated['payload']['model_requests'], before['payload']['model_requests'])
        resumed = self.runner.advance('D005', self.models)
        self.assertEqual(resumed['state'], 'BUY_READY')
        self.assertEqual(resumed['payload']['virtual_minute'], 360)
        self.assertTrue(resumed['payload']['refreshed'])
        self.assertEqual(len(resumed['payload']['delivered']), 4)
        sent = [s for c in worker.repo.candidates(OWNER, before['goal_id'])
            for s in messages.list(OWNER, before['goal_id'], c['candidate_id'])['outgoing']]
        self.assertEqual(len(sent), 2)

    def test_conflicting_image_excluded_and_front_photo_requires_review(self):
        conflict = self.runner.advance('D007', self.models)
        self.assertEqual([r['listing_id'] for r in conflict['payload']['decision']['recommendations']], ['d007-b'])
        image = conflict['payload']['delivered']['event-0']['images'][0]
        self.assertEqual(image['reading']['value'], 89)
        task = next(t for t in self.data['tasks'] if t['task_id'] == 'D007')
        worker, service, messages, _ = self.runner.open_worker(task, conflict['payload']['store'], self.models)
        candidate = next(c for c in worker.repo.candidates(OWNER, conflict['goal_id'])
            if c['item_id'] == conflict['payload']['mapping']['d007-a'])
        record = service.detail(OWNER, conflict['goal_id'], candidate['candidate_id'])['investigation']
        self.assertEqual(record['result']['suitability'], 'UNSUITABLE')
        self.assertTrue(record['result']['coverage_reviewed'])
        battery = next(f for f in record['result']['findings'] if f['attribute'] == 'battery_health_pct')
        self.assertEqual(battery['requirement_status'], 'UNMET')
        self.assertEqual(battery['evidence_status'], 'SUPPORTED')
        self.assertIn('cross_scope_conflict', battery)
        self.assertEqual(len(messages.list(OWNER, conflict['goal_id'], candidate['candidate_id'])['outgoing']), 1)
        self.assertFalse(any(not h['accepted'] for h in record.get('review_history', [])))
        screen = self.runner.advance('D009', self.models)
        self.assertEqual([r['listing_id'] for r in screen['payload']['decision']['recommendations']], ['d009-b'])
        self.assertEqual(screen['payload']['delivered']['event-0']['images'][0]['processing_status'], 'image_review_required')

    def test_reply_crash_replays_original_receipt_and_only_remaining_cases_allowed(self):
        with self.assertRaisesRegex(ValueError, 'remaining_seven'):
            self.runner.advance('D001', self.models)
        with patch.object(GoalMessages, 'receive', side_effect=RuntimeError('crash')):
            with self.assertRaisesRegex(RuntimeError, 'crash'):
                self.runner.advance('D002', self.models)
        task = next(t for t in self.data['tasks'] if t['task_id'] == 'D002')
        run = self.runner.get(self.runner.identity(task))
        receipt = run['payload']['delivered']['event-0']['reply']
        resumed = self.runner.advance('D002', self.models)
        self.assertEqual(resumed['payload']['delivered']['event-0']['reply'], receipt)
        self.assertEqual(resumed['state'], 'BUY_READY')
