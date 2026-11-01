import unittest

from inspectbeforebuy_app.investigation_view import presentation


class InvestigationViewTests(unittest.TestCase):
    def test_budget_stopped_draft_is_visible_but_not_executable(self):
        record = self.record()
        record.update(status='BUDGET_EXHAUSTED', result_fresh=False, input_fingerprint='current',
            pending_tasks=[{'kind': 'seller_contact', 'status': 'PENDING', 'input_fingerprint': 'current', 'text': 'Saved question'}])
        shown = presentation(record)
        self.assertEqual(shown['draft_preview']['text'], 'Saved question')
        self.assertIsNone(shown['task'])
        self.assertFalse(shown['purchase_allowed'])
        record['pending_tasks'][0]['input_fingerprint'] = 'stale'
        self.assertIsNone(presentation(record)['draft_preview'])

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

    def test_false_answer_is_visible_and_seller_claim_remains_distinct(self):
        record = self.record()
        record['checks'] = {'c': {'attribute': 'compatible', 'importance': 'required',
            'requirement_status': 'UNKNOWN', 'evidence_status': 'CONFLICTING', 'evidence_ids': ['official', 'seller']}}
        record['assertions'] = [{'attribute': 'compatible', 'source_id': 'official', 'kind': 'manufacturer_spec', 'value': False}]
        record['evidence'] = [{'attribute': 'compatible', 'evidence_id': 'seller', 'kind': 'seller_statement', 'value': True}]
        answer = presentation(record)['reasons'][0]['answers']
        self.assertIn('Manufacturer specification: No', answer)
        self.assertIn('Seller statement: Yes', answer)

    def test_closed_case_has_no_executable_pending_action(self):
        record = self.record()
        record.update(lifecycle='DECLINED', pending_tasks=[{'kind': 'seller_contact', 'status': 'PENDING'}])
        self.assertIsNone(presentation(record)['task'])
        self.assertEqual(presentation(record)['next_step'], 'Your decision is saved')

    def test_incomplete_analysis_does_not_relabel_product_or_offer_sending(self):
        record = {**self.record(), 'status': 'RESPONSE_INCOMPLETE', 'result_fresh': False,
            'response_retry_remaining': 1, 'pending_tasks': [{'kind': 'seller_contact', 'status': 'PENDING'}]}
        shown = presentation(record)
        self.assertIn('did not finish', shown['recommendation'])
        self.assertIn('Retry', shown['next_step'])
        self.assertIsNone(shown['task'])
        self.assertFalse(shown['purchase_allowed'])
        record['response_retry_remaining'] = 0
        self.assertIn('allowance reached', presentation(record)['next_step'])
