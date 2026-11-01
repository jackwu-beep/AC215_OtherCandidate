from contextlib import contextmanager
import copy
from pathlib import Path
import tempfile
import unittest

from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
from test.agent_helpers import payload, picture
from inspectbeforebuy_api.agent.policy import apply_seller_updates
from inspectbeforebuy_api.evidence import active_rows
from inspectbeforebuy_api.planner import extract
from inspectbeforebuy_api.seller_semantics import current_declaration, evidence_path_unavailable, normalize_reply


class SellerSemanticBoundaryTests(unittest.TestCase):
    @contextmanager
    def case(self, images=None):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            case_id = adapter.start_case(payload('Battery health 92%', images=images or []))
            adapter.advance(case_id)
            state = adapter.observe(case_id)
            task = next((t for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send'), None)
            if task:
                adapter.apply_event(case_id, {'kind': 'sent', 'actor': 'simulated_buyer', 'payload': {
                    'event_id': 'send-1', 'expected_revision': state['record']['revision'],
                    'request_id': task['request_id'], 'mode': 'simulation', 'confirmation': True}})
                adapter.advance(case_id)
            yield adapter, case_id

    def reply(self, adapter, case_id, message, event_id='reply-1'):
        state = adapter.observe(case_id)
        task = next((t for t in state['run']['pending_tasks'] if t['kind'] == 'seller_reply'), {})
        event = {'kind': 'seller_evidence', 'actor': 'simulated_seller', 'payload': {
            'event_id': event_id, 'expected_revision': state['record']['revision'],
            'request_id': task.get('request_id'), 'message': message}}
        adapter.apply_event(case_id, event)
        adapter.advance(case_id)
        return adapter.observe(case_id), event

    def battery(self, state):
        return next(f for f in state['run']['current_result']['findings'] if f['field'] == 'battery_capacity_pct')

    def test_current_chinese_update_retires_only_old_declaration(self):
        with self.case() as (adapter, case_id):
            state, event = self.reply(adapter, case_id, '这台手机我刚确认过，电池最大容量是87%。')
            self.assertEqual(self.battery(state)['declared_value'], 87)
            self.assertEqual(state['run']['current_result']['suitability'], 'UNSUITABLE')
            self.assertTrue(any(c['value'] == 92 for c in state['record']['claims']))
            self.assertTrue(state['record']['evidence_corrections'])
            trace = adapter.export_trace(case_id)
            adapter.apply_event(case_id, event)
            adapter.advance(case_id)
            self.assertEqual(adapter.observe(case_id), state)
            self.assertEqual(adapter.export_trace(case_id), trace)

    def test_other_device_stays_in_history_without_current_pollution(self):
        with self.case() as (adapter, case_id):
            state, _ = self.reply(adapter, case_id, 'My other phone battery health is 87 percent.')
            self.assertEqual(self.battery(state)['declared_value'], 92)
            self.assertEqual(self.battery(state)['evidence_status'], 'UNKNOWN')
            self.assertTrue(any(c['value'] == 87 for c in state['record']['claims']))

    def test_unavailable_screenshot_stops_repeated_outreach(self):
        with self.case() as (adapter, case_id):
            state, _ = self.reply(adapter, case_id,
                "I cannot access this phone's settings and cannot provide a battery screenshot.")
            self.assertEqual(state['record']['context']['access'], 'unavailable')
            self.assertEqual([t['kind'] for t in state['run']['pending_tasks']], ['purchase_decision'])
            self.assertEqual(state['run']['current_result']['suitability'], 'INSUFFICIENTLY_VERIFIED')
            self.assertEqual(sum(bool(r['sent_at']) for r in state['record']['requests']), 1)

    def test_supported_current_updates_in_both_languages(self):
        for message, value in (
                ('I just checked this phone. Battery health is 87 percent.', 87),
                ('The maximum battery capacity is 85.5%.', 85.5),
                ('本机电池健康度为88.5％。', 88.5),
                ('这部手机电池最大容量是94%。', 94)):
            with self.subTest(message=message), self.case() as (adapter, case_id):
                state, _ = self.reply(adapter, case_id, message)
                finding = self.battery(state)
                self.assertEqual(finding['declared_value'], value)
                self.assertIsNone(finding['observed_value'])
                self.assertEqual(finding['requirement_status'], 'UNKNOWN')
                self.assertEqual(state['run']['current_result']['suitability'],
                    'UNSUITABLE' if value < 90 else 'INSUFFICIENTLY_VERIFIED')

    def test_ambiguous_or_foreign_text_cannot_replace_current_facts(self):
        for message in (
                '另一台手机电池健康度是81%。',
                'Battery health is 81% on my other phone.',
                'Last year battery health was 81 percent.',
                'Battery health is 81% last year.',
                '以前电池最大容量是81%。',
                'Maybe battery health is 81%.',
                '如果电池健康度是81%，我会告诉你。',
                'Battery health is 81%, is that right?',
                '电池健康度是81%？',
                'This phone charge is 81%.',
                '这台手机电量是81%。',
                'Pretend battery health is 81%.'):
            with self.subTest(message=message), self.case() as (adapter, case_id):
                state, _ = self.reply(adapter, case_id, message)
                self.assertEqual(self.battery(state)['declared_value'], 92)
                self.assertEqual(self.battery(state)['evidence_status'], 'UNKNOWN')

    def test_mixed_device_and_historical_clauses_keep_only_current_fact(self):
        for message in (
                'My other phone battery health is 81%, but this phone battery health is 88.5%.',
                '另一台手机电池健康度是81%，但这台手机电池健康度是88.5%。',
                'Last year battery health was 81%. Now battery health is 88.5%.'):
            with self.subTest(message=message), self.case() as (adapter, case_id):
                state, _ = self.reply(adapter, case_id, message)
                self.assertEqual(self.battery(state)['declared_value'], 88.5)
                self.assertEqual(self.battery(state)['evidence_status'], 'UNKNOWN')
                self.assertTrue(any(c['value'] == 81 for c in state['record']['claims']))

    def test_text_update_never_retires_or_overrides_observed_image(self):
        with self.case([picture('Maximum Capacity 92%')]) as (adapter, case_id):
            state, _ = self.reply(adapter, case_id, '这台手机电池健康度是87%。')
            finding = self.battery(state)
            self.assertEqual(finding['declared_value'], 87)
            self.assertEqual(finding['evidence_status'], 'CONFLICTING')
            self.assertIsNone(finding['observed_value'])
            self.assertTrue(state['record']['observations'])
            retired = {i for c in state['record']['evidence_corrections'] for i in c['superseded_ids']}
            self.assertFalse(retired & {o['evidence_id'] for o in state['record']['observations']})
            self.assertEqual(state['run']['current_result']['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_refusal_is_scoped_and_survives_restart_without_idle_calls(self):
        for message, access in (
                ('I cannot provide a battery screenshot.', 'available'),
                ('我无法提供电池截图。', 'available'),
                ('本机无法打开设置，也无法提供电池截图。', 'unavailable')):
            with self.subTest(message=message), self.case() as (adapter, case_id):
                state, _ = self.reply(adapter, case_id, message)
                self.assertEqual(state['record']['context']['access'], access)
                self.assertEqual([t['kind'] for t in state['run']['pending_tasks']], ['purchase_decision'])
                self.assertTrue(state['record']['replies'][-1]['semantic_facts'])
                adapter.restart(case_id)
                trace = adapter.export_trace(case_id)
                adapter.advance(case_id)
                self.assertEqual(adapter.observe(case_id), state)
                self.assertEqual(adapter.export_trace(case_id), trace)

    def test_explicit_recovery_reopens_path_without_erasing_refusal(self):
        with self.case() as (adapter, case_id):
            self.reply(adapter, case_id, "I cannot access this phone's settings and cannot provide a battery screenshot.")
            state, _ = self.reply(adapter, case_id,
                "I can now access this phone's settings and can now provide a battery screenshot.", 'reply-2')
            self.assertEqual(state['record']['context']['access'], 'available')
            self.assertFalse(evidence_path_unavailable(state['record'], 'battery_capacity_pct'))
            self.assertIn('manual_send', [t['kind'] for t in state['run']['pending_tasks']])
            self.assertEqual(len(state['record']['replies']), 2)


class SemanticVerificationTests(unittest.TestCase):
    def record(self, message, sent=True):
        reply = {'reply_id': 'reply_one', 'request_id': 'request_one', 'message': message,
                 'variant': 'one', 'image_ids': []}
        claims, _, _ = extract(message, reply['reply_id'])
        return {'variant': 'one', 'claims': claims, 'replies': [reply], 'observations': [],
                'context': {'access': 'available'}, 'requests': [{'request_id': 'request_one',
                'fields': ['battery_capacity_pct'], 'sent_at': 'sent' if sent else None}]}

    def test_bare_number_requires_an_actually_sent_targeted_request(self):
        for sent in (False, True):
            record = self.record('  86.5% ', sent)
            apply_seller_updates(record)
            self.assertEqual([c['value'] for c in active_rows(record['claims'], record)], [86.5] if sent else [])

    def test_forged_value_span_and_method_cannot_bypass_verification(self):
        record = self.record('Battery health is 88%.')
        original = record['claims'][0]
        for changes in ({'value': 99}, {'end': 1}, {'quote': 'Battery health is 99%'}, {'value': True}):
            self.assertFalse(current_declaration({**original, **changes}, record))
        record = self.record('My other phone battery health is 88%.')
        self.assertFalse(current_declaration({**record['claims'][0], 'scope': 'current_unit'}, record))

    def test_foreign_historical_and_conditional_capabilities_do_not_close_path(self):
        for message in (
                "My other phone cannot access settings and cannot provide a battery screenshot.",
                '另一台手机无法打开设置，无法提供电池截图。',
                'Last year I cannot provide a battery screenshot.',
                'If I cannot provide a battery screenshot, I will let you know.',
                'I can provide a battery screenshot if I get access.'):
            with self.subTest(message=message):
                record = self.record(message)
                self.assertEqual(normalize_reply(record, record['replies'][0]), [])
                self.assertEqual(record['context']['access'], 'available')
                self.assertFalse(evidence_path_unavailable(record, 'battery_capacity_pct'))

    def test_old_records_are_backfilled_once_without_superseding_later_updates(self):
        record = self.record('这台手机电池最大容量是88%。')
        record['claims'] = []
        record['agent_processed_replies'] = ['reply_one']
        apply_seller_updates(record)
        first = copy.deepcopy(record)
        self.assertEqual([c['value'] for c in active_rows(record['claims'], record)], [88])
        self.assertEqual(apply_seller_updates(record), [])
        self.assertEqual(record, first)

    def test_profile_and_legacy_share_device_qualification(self):
        from test.test_evidence_assessment import assessor_record, criterion
        from inspectbeforebuy_api.assessment import analyze_profile
        record = assessor_record({'battery': criterion(90)}, description='My other phone battery health is 81%. This phone battery health is 94%.')
        finding = next(f for f in analyze_profile(record)['findings'] if f['field'] == 'battery_capacity_pct')
        self.assertEqual(finding['declared_value'], 94)
        self.assertEqual(finding['evidence_status'], 'UNKNOWN')
