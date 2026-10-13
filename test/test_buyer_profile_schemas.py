"""Independent JSON Schema coverage; deliberately no Pydantic or API imports.

Schemas describe accepted wire shapes and normalization inputs. Exact model
names, timezone contents, and other semantic normalization remain authoritative
in the backend contracts and are exercised by test_buyer_profiles.py.
"""

import copy
import hashlib
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ('model', 'storage', 'budget', 'battery', 'carrier', 'screen')


def requirements_example():
    return {
        'schema_version': '2.0',
        'model': {'importance': 'required', 'target': 'iPhone 13'},
        'storage': {'importance': 'required', 'target': 128},
        'budget': {'importance': 'required', 'target': {'schema_version': '1.0', 'amount_minor': 40000, 'currency': 'USD'}},
        'battery': {'importance': 'preferred', 'target': 90.0},
        'carrier': {'importance': 'required', 'target': 'unlocked'},
        'screen': {'importance': 'unused', 'target': None},
    }


def profile_example():
    return {
        'schema_version': '2.0',
        'profile_id': 'buyer_schema_control',
        'revision': 1,
        'name': 'Reusable schema control',
        'requirements': requirements_example(),
        'created_at': '2026-10-13T12:00:00+00:00',
        'updated_at': '2026-10-13T12:00:00+00:00',
    }


class BuyerProfileJsonSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schemas = {
            name: json.loads((ROOT / 'contracts' / f'{name}.schema.json').read_text())
            for name in ('BuyerProfileRequirements', 'BuyerProfile')
        }
        cls.validators = {name: Draft202012Validator(schema) for name, schema in cls.schemas.items()}

    def valid(self, instance, name='BuyerProfileRequirements'):
        self.validators[name].validate(instance)

    def invalid(self, instance, name='BuyerProfileRequirements'):
        errors = list(self.validators[name].iter_errors(instance))
        self.assertTrue(errors, f'{name} unexpectedly accepted {instance!r}')

    def test_schema_definitions_follow_draft_2020_12(self):
        for name, schema in self.schemas.items():
            with self.subTest(schema=name):
                self.assertEqual(schema['$schema'], 'https://json-schema.org/draft/2020-12/schema')
                Draft202012Validator.check_schema(schema)

    def test_all_36_raw_phase0_buyer_preferences_validate_without_mutation(self):
        path = ROOT / 'test/fixtures/p0_workflow_v1/cases.jsonl'
        original_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        cases = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(len(cases), 36)
        for case in cases:
            with self.subTest(case_id=case['case_id']):
                before = copy.deepcopy(case['buyer_preferences'])
                self.valid(case['buyer_preferences'])
                self.assertEqual(case['buyer_preferences'], before)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), original_hash)

    def test_canonical_profile_and_required_record_fields(self):
        record = profile_example()
        self.valid(record['requirements'])
        self.valid(record, 'BuyerProfile')
        for field in ('profile_id', 'revision', 'name', 'requirements', 'created_at', 'updated_at'):
            missing = copy.deepcopy(record)
            del missing[field]
            with self.subTest(missing=field):
                self.invalid(missing, 'BuyerProfile')
        for changes in ({'revision': 0}, {'revision': True}, {'name': ''}, {'name': 'x' * 101},
                        {'schema_version': '1.0'}, {'profile_id': 'invalid profile id'}):
            with self.subTest(changes=changes):
                self.invalid({**record, **changes}, 'BuyerProfile')

    def test_missing_null_and_explicit_unused_inputs_are_allowed(self):
        self.valid({})
        self.valid({field: None for field in FIELDS})
        self.valid({field: {'importance': 'unused', 'target': None} for field in FIELDS})
        dormant = requirements_example()
        dormant['screen']['target'] = 'no_visible_crack'
        for field in FIELDS:
            dormant[field]['importance'] = 'unused'
        self.valid(dormant)
        # JSON Schema validation does not perform the backend's canonicalization.
        self.assertEqual(dormant['battery']['target'], 90.0)

    def test_active_targets_require_a_value_and_explicit_importance(self):
        targets = {'model': 'iPhone 13', 'storage': 128, 'budget': {'amount_minor': 40000, 'currency': 'USD'},
                   'battery': 90, 'carrier': 'unlocked', 'screen': 'no_visible_crack'}
        for field, target in targets.items():
            for importance in ('required', 'preferred'):
                with self.subTest(field=field, importance=importance):
                    self.valid({field: {'importance': importance, 'target': target}})
                    self.invalid({field: {'importance': importance}})
                    self.invalid({field: {'importance': importance, 'target': None}})
            with self.subTest(field=field, missing_importance=True):
                self.invalid({field: {'target': target}})

    def test_extra_keys_invalid_importance_and_wrong_types_are_rejected(self):
        self.invalid({'unexpected': True})
        self.invalid({**profile_example(), 'unexpected': True}, 'BuyerProfile')
        self.invalid({'battery': {'importance': 'required', 'target': 90, 'weight': 10}})
        self.invalid({'budget': {'importance': 'required', 'target': {'amount_minor': 40000, 'currency': 'USD', 'fee': 0}}})
        self.invalid({'schema_version': '1.0'})
        for field in FIELDS:
            with self.subTest(field=field):
                self.invalid({field: {'importance': 'optional', 'target': None}})
        for field, target in (('model', 13), ('storage', True), ('carrier', 'maybe'), ('screen', 'perfect')):
            with self.subTest(field=field, target=target):
                self.invalid({field: {'importance': 'required', 'target': target}})

    def test_battery_and_usd_minor_amount_boundaries(self):
        for target in (0, 100, 90.5):
            with self.subTest(valid_battery=target):
                self.valid({'battery': {'importance': 'required', 'target': target}})
        for target in (-0.01, 100.01, True, '90'):
            with self.subTest(invalid_battery=target):
                self.invalid({'battery': {'importance': 'required', 'target': target}})
        self.valid({'budget': {'importance': 'required', 'target': {'amount_minor': 0, 'currency': 'USD'}}})
        for target in ({'amount_minor': -1, 'currency': 'USD'}, {'amount_minor': True, 'currency': 'USD'},
                       {'amount_minor': 1.5, 'currency': 'USD'}, {'amount_minor': 100, 'currency': 'EUR'}):
            with self.subTest(invalid_money=target):
                self.invalid({'budget': {'importance': 'required', 'target': target}})

    def test_storage_and_dollar_strings_use_explicit_lexical_forms(self):
        for target in (128, '128 GB', '256gb', '1 TB'):
            with self.subTest(valid_storage=target):
                self.valid({'storage': {'importance': 'required', 'target': target}})
        for target in (0, -1, '128', '128 or 256', '128 MB'):
            with self.subTest(invalid_storage=target):
                self.invalid({'storage': {'importance': 'required', 'target': target}})
        for target in ('399.99', '$399.99', '0', '$0.01'):
            with self.subTest(valid_dollars=target):
                self.valid({'budget': {'importance': 'required', 'target': target}})
        for target in ('NaN', 'Infinity', '-1.00', '400.001'):
            with self.subTest(invalid_dollars=target):
                self.invalid({'budget': {'importance': 'required', 'target': target}})


if __name__ == '__main__':
    unittest.main()
