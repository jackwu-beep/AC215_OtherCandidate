import unittest

from inspectbeforebuy_app.investigation_view import presentation


class InvestigationViewTests(unittest.TestCase):
    def record(self):
        return {'status': 'COMPLETE', 'lifecycle': 'OPEN', 'result_fresh': True, 'checks': {},
            'pending_tasks': [], 'result': {'suitability': 'SUITABLE', 'coverage_reviewed': True}}

    def test_purchase_requires_current_reviewed_result(self):
        record = self.record()
        self.assertTrue(presentation(record)['purchase_allowed'])
        for change in ({'result_fresh': False}, {'lifecycle': 'DECLINED'}, {'result': {'suitability': 'SUITABLE', 'coverage_reviewed': False}}):
            self.assertFalse(presentation({**record, **change})['purchase_allowed'])

    def test_offline_mode_cannot_look_like_completed_intelligent_research(self):
        record = {**self.record(), 'status': 'MODEL_UNAVAILABLE', 'result_fresh': False}
        self.assertIn('not completed', presentation(record)['recommendation'])
        self.assertFalse(presentation(record)['purchase_allowed'])
        self.assertIn('not enabled', presentation(record)['next_step'])

    def test_single_pending_task_and_waiting_reply_have_different_actions(self):
        record = self.record()
        record['result']['suitability'] = 'INSUFFICIENTLY_VERIFIED'
        record['pending_tasks'] = [{'task_id': 'x', 'kind': 'seller_contact', 'status': 'PENDING'}]
        self.assertEqual(presentation(record)['next_step'], 'Review the seller question')
        record['pending_tasks'][0]['status'] = 'AWAITING_REPLY'
        self.assertEqual(presentation(record)['next_step'], 'Waiting for the seller')
