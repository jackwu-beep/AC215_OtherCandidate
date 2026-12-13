import copy
import unittest

from inspectbeforebuy_api.investigator import assess


class ObservedFailureTests(unittest.TestCase):
    def record(self, observed=89, claimed=95):
        criterion = {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte',
            'target': 90, 'evidence_kind': 'observation'}
        entry = {'attribute': 'battery_health_pct', 'subject': 'unit', 'time': 'current', 'certainty': 'asserted', 'supersedes': []}
        return {'product': {'subject': 'unit'}, 'intent': {'use': 'Check battery health', 'requirements': [criterion]},
            'checks': {'battery': {**criterion, 'check_id': 'battery', 'importance': 'required', 'applicability': 'APPLICABLE'}},
            'evidence': [{**entry, 'evidence_id': 'observed', 'kind': 'observation', 'value': observed, 'text': f'Maximum Capacity {observed}%'},
                {**entry, 'evidence_id': 'claimed', 'kind': 'seller_statement', 'value': claimed, 'text': f'Battery health {claimed}%'}],
            'assertions': [], 'assumptions': {}}

    def test_failed_observation_is_terminal_and_keeps_both_original_sources(self):
        record = self.record()
        original = copy.deepcopy(record['evidence'])
        result = assess(record)
        self.assertEqual(result['suitability'], 'UNSUITABLE')
        finding = result['findings'][0]
        self.assertEqual(finding['requirement_status'], 'UNMET')
        self.assertEqual(finding['evidence_status'], 'SUPPORTED')
        self.assertEqual(finding['evidence_ids'], ['observed'])
        self.assertEqual(set(finding['related_evidence_ids']), {'observed', 'claimed'})
        self.assertIn('cross_scope_conflict', finding)
        self.assertEqual(record['evidence'], original)

    def test_passing_observation_and_conflicting_eligible_observations_stay_unresolved(self):
        records = [self.record(95, 89)]
        for other in (88, 95):
            record = self.record()
            record['evidence'].append({**record['evidence'][0], 'evidence_id': 'other-observed', 'value': other})
            records.append(record)
        for record in records:
            with self.subTest(record=record):
                finding = assess(record)['findings'][0]
                self.assertEqual(finding['requirement_status'], 'UNKNOWN')
                self.assertEqual(finding['evidence_status'], 'CONFLICTING')

    def test_wrong_unit_past_and_uncertain_readings_do_not_establish_failure(self):
        for change in ({'subject': 'another-unit'}, {'time': 'past'}, {'certainty': 'uncertain'}):
            record = self.record()
            record['evidence'][0].update(change)
            self.assertEqual(assess(record)['findings'][0]['requirement_status'], 'UNKNOWN')

    def test_correcting_observation_and_inclusive_boundary_remain_supported(self):
        record = self.record()
        record['evidence'].append({**record['evidence'][0], 'evidence_id': 'corrected', 'value': 95, 'supersedes': ['observed']})
        finding = assess(record)['findings'][0]
        self.assertEqual(finding['requirement_status'], 'MET')
        self.assertEqual(finding['evidence_ids'], ['corrected'])
        self.assertNotIn('cross_scope_conflict', finding)
        self.assertEqual(assess(self.record(90, 90))['findings'][0]['requirement_status'], 'MET')
