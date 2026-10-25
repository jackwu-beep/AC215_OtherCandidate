import copy
from pathlib import Path
import tempfile
import unittest

from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
from inspectbeforebuy_api.tracking import mark_sent, refresh_analysis, set_current_draft
from test.agent_helpers import payload


class DraftLifecycleTests(unittest.TestCase):
    def test_same_assessment_and_unrelated_reply_reuse_one_draft_through_worker(self):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            state = adapter.observe(case)
            record = state['record']
            identity = record['current_request_id']
            for _ in range(3):
                refresh_analysis(record)
            self.assertEqual(record['current_request_id'], identity)
            self.assertEqual(len(record['requests']), 1)
            adapter.apply_event(case, {'kind': 'seller_evidence', 'actor': 'simulated_seller', 'payload': {
                'event_id': 'thanks', 'expected_revision': state['record']['revision'], 'message': 'Thanks.'}})
            adapter.advance(case)
            current = adapter.observe(case)
            self.assertEqual(current['record']['current_request_id'], identity)
            self.assertEqual([r['request_id'] for r in current['record']['requests'] if r['status'] == 'DRAFT'], [identity])
            self.assertEqual(current['run']['pending_tasks'][0]['request_id'], identity)

    def test_disqualifying_update_invalidates_old_drafts_and_cannot_be_sent(self):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            state = adapter.observe(case)
            identity = state['record']['current_request_id']
            adapter.apply_event(case, {'kind': 'seller_evidence', 'actor': 'simulated_seller', 'payload': {
                'event_id': 'lower', 'expected_revision': state['record']['revision'], 'message': 'Battery health is 87%.'}})
            adapter.advance(case)
            current = adapter.observe(case)
            self.assertIsNone(current['record']['current_request_id'])
            self.assertFalse(any(r['status'] == 'DRAFT' for r in current['record']['requests']))
            self.assertEqual(next(r for r in current['record']['requests'] if r['request_id'] == identity)['status'], 'STALE')
            with self.assertRaises(ValueError):
                mark_sent(current['record'], {'request_id': identity, 'mode': 'simulation', 'confirmation': True, 'deadline_hours': 48})

    def test_requirement_change_invalidates_even_identical_message_text(self):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            record = adapter.observe(case)['record']
            old = next(r for r in record['requests'] if r['request_id'] == record['current_request_id'])
            adapter._request('POST', '/trackers/' + record['tracker_id'] + '/update', {
                'event_id': 'minimum-change', 'expected_revision': record['revision'],
                'goals': {**record['goals'], 'minimum_battery': 85}})
            current = adapter.observe(case)['record']
            new = next(r for r in current['requests'] if r['request_id'] == current['current_request_id'])
            self.assertEqual(new['text'], old['text'])
            self.assertNotEqual(new['request_id'], old['request_id'])
            self.assertEqual(next(r for r in current['requests'] if r['request_id'] == old['request_id'])['status'], 'STALE')

    def test_legacy_duplicate_drafts_are_retained_as_history_with_one_current(self):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            record = adapter.observe(case)['record']
            record.pop('current_request_id')
            record['requests'][0].pop('draft_signature')
            record['requests'].append({**record['requests'][0], 'request_id': 'legacy-duplicate'})
            with self.assertRaisesRegex(ValueError, 'current executable'):
                mark_sent(record, {'request_id': record['requests'][0]['request_id'],
                    'mode': 'simulation', 'confirmation': True, 'deadline_hours': 48})
            refresh_analysis(record)
            self.assertEqual(record['current_request_id'], 'legacy-duplicate')
            self.assertEqual([r['status'] for r in record['requests']], ['STALE', 'DRAFT'])
            before = copy.deepcopy(record)
            refresh_analysis(record)
            self.assertEqual(record, before)

    def test_direct_send_rejects_noncurrent_draft_and_profile_change_changes_signature(self):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            record = adapter.observe(case)['record']
            old = record['requests'][0]
            record['requests'].append({**old, 'request_id': 'noncurrent'})
            with self.assertRaisesRegex(ValueError, 'current executable'):
                mark_sent(record, {'request_id': 'noncurrent', 'mode': 'simulation', 'confirmation': True, 'deadline_hours': 48})
            record['buyer_profile'] = {'profile_id': 'pinned', 'revision': 1}
            first = set_current_draft(record, old['text'], old['gap_ids'], old['fields'])
            self.assertEqual(set_current_draft(record, old['text'], old['gap_ids'], old['fields'])['request_id'], first['request_id'])
            record['buyer_profile']['revision'] = 2
            second = set_current_draft(record, old['text'], old['gap_ids'], old['fields'])
            self.assertNotEqual(second['request_id'], first['request_id'])
            self.assertEqual(first['status'], 'STALE')
