"""Independent wire-schema checks with no API or Pydantic imports.

These examples test exported shapes, types, and documented schema conditionals.
JSON Schema cannot compare two dynamic values, calculate purchase totals, or
derive suitability from required criteria. Runtime contract and workflow tests
in test_evidence_assessment.py cover those semantic checks separately.
"""

import copy
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {
    'BuyerRequirements', 'CanonicalListing', 'SellerClaim', 'TextEvidence',
    'VisualEvidence', 'GuidelinePassage', 'RequirementResult', 'SellerReply',
    'EvidenceBundle', 'ErrorDetail', 'BuyerProfileRequirements', 'BuyerProfile',
    'BuyerRequirementAssessment', 'BuyerEvidenceAssessment',
    'VisionEvidenceObservation',
    'PlannerDecision', 'ReviewerDecision', 'GoalPlan',
}
FIELD_CONFIG = {
    'model': ('model', 'eq', 'listing_attribute', 'iPhone 13', 'iPhone 13'),
    'storage_gb': ('storage', 'gte', 'listing_attribute', 128, 256),
    'asking_price_plus_shipping': ('budget', 'lte', 'listing_attribute',
                                  {'amount_minor': 40000, 'currency': 'USD'}, {'amount_minor': 30000, 'currency': 'USD'}),
    'battery_capacity_pct': ('battery', 'gte', 'seller_associated_settings', 90, 92),
    'carrier_lock': ('carrier', 'eq', 'seller_associated_settings', 'unlocked', 'unlocked'),
    'visible_crack': ('screen', 'eq', 'image', False, False),
}


def requirement_example(field='battery_capacity_pct'):
    criterion, operator, scope, target, observed = FIELD_CONFIG[field]
    device_field = scope != 'listing_attribute'
    return {
        'schema_version': '2.0', 'field': field, 'profile_criterion': criterion,
        'importance': 'required', 'operator': operator, 'target': copy.deepcopy(target),
        'observed_value': copy.deepcopy(observed), 'declared_value': None,
        'evidence_status': 'SUPPORTED', 'requirement_status': 'MET', 'scope': scope,
        'claim_ids': [] if device_field else ['listing:fact:0'],
        'evidence_ids': ['ev_schema_input'] if device_field else [],
        'active_source_ids': ['ev_schema_input' if device_field else 'listing:fact:0'],
        'superseded_source_ids': [], 'discrepancy': False, 'material_conflict': False,
        'basis': 'image_with_seller_asserted_association' if device_field else 'advertised_listing',
        'reason': 'Synthetic exported-schema control, not a real device observation.',
        'device_verification': 'not_independently_verified',
    }


def assessment_example():
    return {'schema_version': '2.0', 'profile_ref': {'profile_id': 'buyer_schema_control', 'revision': 1},
            'listing_available': True, 'suitability': 'SUITABLE',
            'criteria': [requirement_example(field) for field in FIELD_CONFIG],
            'auxiliary_requirements': [], 'all_device_facts_independently_verified': False}


class EvidenceAssessmentJsonSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schemas = {name: json.loads((ROOT / 'contracts' / f'{name}.schema.json').read_text()) for name in SCHEMAS}
        cls.validators = {name: Draft202012Validator(cls.schemas[name]) for name in
                          ('BuyerRequirementAssessment', 'BuyerEvidenceAssessment')}

    def valid(self, value, name='BuyerRequirementAssessment'):
        self.validators[name].validate(value)

    def invalid(self, value, name='BuyerRequirementAssessment'):
        self.assertTrue(list(self.validators[name].iter_errors(value)), f'{name} unexpectedly accepted {value!r}')

    def test_all_exported_schemas_follow_draft_2020_12(self):
        actual = {path.name.removesuffix('.schema.json') for path in (ROOT / 'contracts').glob('*.schema.json')}
        self.assertEqual(actual, SCHEMAS)
        for name, schema in self.schemas.items():
            with self.subTest(schema=name):
                self.assertEqual(schema['$schema'], 'https://json-schema.org/draft/2020-12/schema')
                Draft202012Validator.check_schema(schema)

    def test_six_field_positive_shapes_and_nested_bundle_validate(self):
        for field in FIELD_CONFIG:
            with self.subTest(field=field):
                row = requirement_example(field)
                self.valid(row)
                self.assertEqual(row['field'], field)
        self.valid(assessment_example(), 'BuyerEvidenceAssessment')

    def test_field_specific_types_ranges_and_usd_amounts_are_enforced(self):
        invalid_values = {
            'model': (True, 13, 'iPhone 13 or iPhone 14'),
            'storage_gb': (True, 0, -1, 128.5, '128 GB'),
            'asking_price_plus_shipping': (30000, {'amount_minor': -1, 'currency': 'USD'},
                {'amount_minor': True, 'currency': 'USD'}, {'amount_minor': 1.5, 'currency': 'USD'},
                {'amount_minor': 30000, 'currency': 'EUR'}),
            'battery_capacity_pct': (True, -1, 100.1, '92', {'amount_minor': 92, 'currency': 'USD'}),
            'carrier_lock': (True, 1, 'unknown', 'UNLOCKED'),
            'visible_crack': ('false', 0, 1),
        }
        for field, values in invalid_values.items():
            for key in ('target', 'observed_value', 'declared_value'):
                for value in values:
                    with self.subTest(field=field, key=key, value=value):
                        self.invalid({**requirement_example(field), key: value})
        self.invalid({**requirement_example('visible_crack'), 'target': True})

    def test_unknown_and_conflicting_states_require_unknown_outcome_and_null_observation(self):
        for status in ('UNKNOWN', 'CONFLICTING'):
            row = {**requirement_example(), 'evidence_status': status, 'requirement_status': 'UNKNOWN',
                   'observed_value': None, 'discrepancy': status == 'CONFLICTING',
                   'material_conflict': status == 'CONFLICTING'}
            self.valid(row)
            for change in ({'requirement_status': 'MET'}, {'requirement_status': 'UNMET'}, {'observed_value': 92}):
                with self.subTest(status=status, change=change):
                    self.invalid({**row, **change})
        self.invalid({**requirement_example(), 'evidence_status': 'CONFLICTING',
                      'requirement_status': 'UNKNOWN', 'observed_value': None, 'discrepancy': False})

    def test_supported_states_need_an_observation_active_sources_and_no_discrepancy(self):
        row = requirement_example()
        for change in ({'observed_value': None}, {'requirement_status': 'UNKNOWN'},
                       {'active_source_ids': []}, {'discrepancy': True}, {'material_conflict': True}):
            with self.subTest(change=change):
                self.invalid({**row, **change})
        self.valid({**row, 'requirement_status': 'UNMET', 'observed_value': 87})

    def test_same_side_battery_exception_is_bounded_and_values_remain_typed(self):
        row = {**requirement_example(), 'evidence_status': 'CONFLICTING', 'discrepancy': True,
               'observed_value': None, 'observed_values': [92, 93], 'declared_values': [92], 'declared_failure': False}
        self.valid(row)
        for changes in ({'material_conflict': True}, {'basis': 'seller_statement'}, {'evidence_ids': []},
                        {'observed_values': []}, {'observed_values': [92, '93']}, {'declared_values': [True]},
                        {'observed_values': [92, 92]}, {'declared_failure': True}):
            with self.subTest(changes=changes):
                self.invalid({**row, **changes})
        for field in ('storage_gb', 'carrier_lock', 'visible_crack'):
            self.invalid({**requirement_example(field), 'evidence_status': 'CONFLICTING', 'discrepancy': True})

    def test_disclosed_failure_requires_attribution_without_observation_support(self):
        row = {**requirement_example(), 'evidence_status': 'UNKNOWN', 'requirement_status': 'UNKNOWN',
               'observed_value': None, 'declared_value': 82, 'declared_values': [82], 'declared_failure': True,
               'claim_ids': ['listing:0'], 'active_source_ids': ['listing:0'], 'evidence_ids': [], 'basis': 'seller_statement'}
        self.valid(row)
        for changes in ({'claim_ids': []}, {'material_conflict': True}, {'basis': 'image_with_seller_asserted_association'},
                        {'requirement_status': 'UNMET'}, {'observed_values': [82]}):
            with self.subTest(changes=changes):
                self.invalid({**row, **changes})

    def test_field_criterion_operator_scope_and_strict_envelope(self):
        for field in FIELD_CONFIG:
            row = requirement_example(field)
            wrong_field = 'storage_gb' if field != 'storage_gb' else 'model'
            for key in ('profile_criterion', 'operator', 'scope'):
                wrong = requirement_example(wrong_field)[key]
                if wrong == row[key]:
                    wrong = 'lte' if key == 'operator' else 'image' if key == 'scope' and row[key] != 'image' else 'listing_attribute'
                with self.subTest(field=field, key=key):
                    self.invalid({**row, key: wrong})
        self.invalid({**requirement_example(), 'scope': 'staged_device_attribute'})
        self.invalid({**requirement_example(), 'future_score': 1})
        self.invalid({**requirement_example(), 'schema_version': '1.0'})
        self.invalid({**assessment_example(), 'future_score': 1}, 'BuyerEvidenceAssessment')
        self.invalid({**assessment_example(), 'all_device_facts_independently_verified': True}, 'BuyerEvidenceAssessment')

    def test_required_wire_keys_identifiers_and_revision_types(self):
        row = requirement_example()
        required = self.schemas['BuyerRequirementAssessment']['required']
        for key in required:
            missing = {name: value for name, value in row.items() if name != key}
            with self.subTest(missing=key):
                self.invalid(missing)
        assessment = assessment_example()
        for revision in (0, True, '1'):
            with self.subTest(revision=revision):
                self.invalid({**assessment, 'profile_ref': {'profile_id': 'buyer_schema_control', 'revision': revision}}, 'BuyerEvidenceAssessment')
        self.invalid({**row, 'active_source_ids': ['']})
        self.invalid({**row, 'reason': ''})

    def test_legacy_auxiliary_checks_have_a_separate_bounded_shape(self):
        assessment = assessment_example()
        auxiliary = {'field': 'activation_lock', 'importance': 'required', 'evidence_status': 'UNKNOWN',
                     'requirement_status': 'UNKNOWN', 'declared_failure': False, 'claim_ids': [],
                     'evidence_ids': [], 'reason': 'No linked account-settings evidence.'}
        self.valid({**assessment, 'suitability': 'INSUFFICIENTLY_VERIFIED', 'auxiliary_requirements': [auxiliary]}, 'BuyerEvidenceAssessment')
        for change in ({'field': 'battery_capacity_pct'}, {'importance': 'preferred'}, {'extra': True}):
            with self.subTest(change=change):
                self.invalid({**assessment, 'auxiliary_requirements': [{**auxiliary, **change}]}, 'BuyerEvidenceAssessment')


if __name__ == '__main__':
    unittest.main()
