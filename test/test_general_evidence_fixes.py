import copy
import unittest

from inspectbeforebuy_api.investigation_questions import evidence_wait_signature, pending_check_ids
from inspectbeforebuy_api.investigator import assess


class GeneralEvidenceFixTests(unittest.TestCase):
    def record(self, attribute, operator, target, observed, claimed):
        criterion = {'requirement_id': 'buyer-condition', 'attribute': attribute, 'operator': operator,
            'target': target, 'evidence_kind': 'observation'}
        source = {'attribute': attribute, 'subject': 'offered-camera-or-computer', 'time': 'current',
            'certainty': 'asserted', 'supersedes': []}
        return {'product': {'subject': source['subject']},
            'intent': {'use': 'Inspect the offered item', 'requirements': [criterion]},
            'checks': {'current-check': {**criterion, 'check_id': 'current-check', 'importance': 'required',
                'applicability': 'APPLICABLE'}},
            'evidence': [{**source, 'evidence_id': 'measured-source', 'kind': 'observation', 'value': observed,
                'text': f'Current offered unit {attribute}: {observed}'},
                {**source, 'evidence_id': 'declared-source', 'kind': 'seller_statement', 'value': claimed,
                    'text': f'Seller declares current unit {attribute}: {claimed}'}],
            'context': {}, 'assertions': [], 'assumptions': {}}

    def test_failures_generalize_across_attributes_values_and_comparisons(self):
        cases = [('shutter_count', 'lte', 10000, 12000, 8000),
            ('memory_gb', 'gte', 32, 16, 64),
            ('lens_mount', 'eq', 'Canon RF', 'Sony E', 'Canon RF'),
            ('carrier_unlocked', 'eq', True, False, True),
            ('surface_scratched', 'eq', False, True, False),
            ('sensor_temperature_c', 'lt', 40, 40, 35),
            ('runtime_hours', 'gt', 4, 4, 6),
            ('delivery_window_days', 'between', [2, 6], 7, 4)]
        for case in cases:
            with self.subTest(attribute=case[0], operator=case[1]):
                record = self.record(*case)
                original = copy.deepcopy(record)
                result = assess(record)
                finding = result['findings'][0]
                self.assertEqual(result['suitability'], 'UNSUITABLE')
                self.assertEqual(finding['requirement_status'], 'UNMET')
                self.assertEqual(finding['evidence_status'], 'SUPPORTED')
                self.assertEqual(finding['evidence_ids'], ['measured-source'])
                self.assertEqual(set(finding['related_evidence_ids']), {'measured-source', 'declared-source'})
                self.assertIn('cross_scope_conflict', finding)
                self.assertEqual(record['intent'], original['intent'])
                self.assertEqual(record['evidence'], original['evidence'])

    def test_inclusive_boundaries_and_false_desired_values_still_pass(self):
        for case in [('shutter_count', 'lte', 10000, 10000, 10000),
                ('memory_gb', 'gte', 32, 32, 32), ('surface_scratched', 'eq', False, False, False),
                ('delivery_window_days', 'between', [2, 6], 2, 2),
                ('delivery_window_days', 'between', [2, 6], 6, 6)]:
            with self.subTest(case=case):
                finding = assess(self.record(*case))['findings'][0]
                self.assertEqual(finding['requirement_status'], 'MET')
                self.assertEqual(finding['evidence_status'], 'SUPPORTED')

    def test_pending_observations_survive_seller_text_for_non_battery_attributes(self):
        for attribute in ('shutter_count', 'memory_gb', 'screen_no_visible_cracks', 'lens_mount'):
            with self.subTest(attribute=attribute):
                record = self.record(attribute, 'known', None, None, None)
                record['evidence'] = []
                before = evidence_wait_signature(record, ['current-check'])
                declaration = {'attribute': attribute, 'subject': record['product']['subject'],
                    'time': 'current', 'certainty': 'asserted', 'supersedes': [], 'kind': 'seller_statement',
                    'evidence_id': 'text-answer', 'value': None, 'text': 'I will send a current image later.'}
                record['evidence'].append(declaration)
                self.assertEqual(before, evidence_wait_signature(record, ['current-check']))
                record['evidence'].append({**declaration, 'evidence_id': 'observed-answer',
                    'kind': 'observation', 'value': 'readable current unit fact'})
                self.assertNotEqual(before, evidence_wait_signature(record, ['current-check']))

    def test_waits_preserve_pending_check_scope_and_unknown_send_outcomes(self):
        delivery = {'status': 'SENT', 'replied': True, 'awaiting_current': False,
            'check_ids': ['observed-shutter', 'declared-price'], 'evidence_wait_check_ids': ['observed-shutter'],
            'awaiting_evidence_check_ids': ['observed-shutter']}
        self.assertEqual(pending_check_ids(delivery), {'observed-shutter'})
        self.assertEqual(pending_check_ids({**delivery, 'awaiting_evidence_check_ids': []}), set())
        self.assertEqual(pending_check_ids({**delivery, 'status': 'UNKNOWN'}), {'observed-shutter', 'declared-price'})
        self.assertEqual(pending_check_ids({**delivery, 'status': 'DISPATCHING'}), {'observed-shutter', 'declared-price'})
