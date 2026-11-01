import copy
import unittest

from inspectbeforebuy_app.request_view import current_request


class CurrentRequestTests(unittest.TestCase):
    def record(self):
        return {'status': 'DRAFT_READY', 'current_request_id': 'current', 'analysis': {'draft': 'full draft'},
            'requests': [{'request_id': 'old', 'status': 'DRAFT', 'text': 'old draft'},
                         {'request_id': 'current', 'status': 'DRAFT', 'text': 'selected subset'}]}

    def test_only_server_current_selection_is_shown_without_mutation(self):
        record = self.record(); before = copy.deepcopy(record)
        self.assertEqual(current_request(record)['request_id'], 'current')
        self.assertIsNone(current_request(record, result_fresh=False))
        self.assertEqual(record, before)

    def test_closed_assessment_or_invalid_pointer_cannot_surface_historical_draft(self):
        record = self.record()
        for status in ['DECLARED_UNSUITABLE', 'REVIEW_READY', 'UNRESOLVED', 'LISTING_UNAVAILABLE']:
            record['status'] = status
            self.assertIsNone(current_request(record))
        record['status'] = 'DRAFT_READY';record['current_request_id'] = None
        self.assertIsNone(current_request(record))

    def test_legacy_fallback_shows_one_matching_draft_and_waiting_uses_sent_request(self):
        record = self.record();record.pop('current_request_id')
        record['requests'][1]['text'] = 'full draft'
        self.assertEqual(current_request(record)['request_id'], 'current')
        record['requests'][1].update(text='Hi! Friendly final message. Thank you!', question_text='full draft')
        self.assertEqual(current_request(record)['text'], 'Hi! Friendly final message. Thank you!')
        record['status'] = 'AWAITING_REPLY';record['requests'][1]['status'] = 'AWAITING_REPLY'
        self.assertEqual(current_request(record)['request_id'], 'current')
