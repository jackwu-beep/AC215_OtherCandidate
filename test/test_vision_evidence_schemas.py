"""Independent exported Vision schema checks; no API or Pydantic imports.

Synthetic wire examples test shape and documented conditional guarantees. Score
arithmetic, response-to-image binding, and workflow decisions are also checked
by runtime/client tests; JSON Schema cannot prove those dynamic relationships.
"""

import copy
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]


def example():
    """Labeled synthetic schema input; fingerprints come from frozen metadata."""
    manifest = json.loads((ROOT / 'artifacts/vision/resnet18-head-v2/manifest.json').read_text())
    provenance = {key: manifest[key] for key in
                  ('model_version', 'dataset_version', 'head_sha256', 'backbone_sha256')}
    provenance.update(preprocessing_version=manifest['config']['preprocessing']['version'],
                      threshold=manifest['confidence_threshold'], execution_mode='live')
    return {
        'schema_version': '3.0', 'evidence_id': 'vision_schema_control',
        'image_id': 'img_schema_control', 'image_sha256': 'a' * 64,
        'field': 'visible_crack', 'value': False, 'method': 'resnet18_classifier',
        'source_id': 'listing', 'association': 'seller_asserted_unit', 'scope': 'image',
        'image_view': 'front_screen', 'relevance': 'phone_front', 'coverage': 'full',
        'image_metadata_source': 'caller_declared',
        'finding': 'no_crack', 'model_score': 0.96,
        'score_type': 'softmax_uncalibrated',
        'probabilities': {'no_crack': 0.96, 'crack': 0.04},
        'status': 'provisional',
        'reason': 'Synthetic provisional classifier suggestion; human review is required.',
        'model_provenance': provenance, 'classifier_floor': 0.9,
        'independent_device_verification': False, 'is_simulated': True,
    }


class VisionEvidenceJsonSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads((ROOT / 'contracts/VisionEvidenceObservation.schema.json').read_text())
        cls.validator = Draft202012Validator(cls.schema)

    def valid(self, body):
        self.validator.validate(body)

    def invalid(self, body):
        self.assertTrue(list(self.validator.iter_errors(body)), f'Unexpectedly accepted {body!r}')

    def test_schema_is_draft_2020_12_and_accepts_both_provisional_findings(self):
        self.assertEqual(self.schema['$schema'], 'https://json-schema.org/draft/2020-12/schema')
        Draft202012Validator.check_schema(self.schema)
        self.valid(example())
        body = example()
        body.update(value=True, finding='crack', probabilities={'crack': 0.96, 'no_crack': 0.04})
        self.valid(body)

    def test_strict_envelope_and_non_independent_scope(self):
        for change in ({'schema_version': '2.0'}, {'future_device_proof': True},
                       {'independent_device_verification': True}, {'scope': 'device'},
                       {'method': 'human_review'}, {'field': 'battery_capacity_pct'}):
            with self.subTest(change=change):
                self.invalid({**example(), **change})

    def test_hashes_identifiers_scores_and_wire_types(self):
        for change in ({'image_sha256': 'short'}, {'image_sha256': 'G' * 64},
                       {'image_id': ''}, {'evidence_id': ''}, {'source_id': ''},
                       {'model_score': -0.01}, {'model_score': 1.01},
                       {'model_score': '0.96'}, {'model_score': True},
                       {'value': 'false'}, {'is_simulated': 'true'}):
            with self.subTest(change=change):
                self.invalid({**example(), **change})
        for key in ('head_sha256', 'backbone_sha256'):
            body = example()
            body['model_provenance'][key] = 'bad'
            self.invalid(body)

    def test_required_wire_fields_cannot_be_omitted(self):
        required = self.schema['required']
        self.assertTrue({'image_sha256', 'model_provenance', 'probabilities', 'status'} <= set(required))
        for key in required:
            body = example()
            del body[key]
            with self.subTest(missing=key):
                self.invalid(body)

    def test_failure_and_skip_have_no_invented_prediction_or_model_metadata(self):
        for status in ('skipped', 'unavailable', 'invalid_response'):
            body = example()
            body.update(status=status, value=None, finding=None, model_score=None,
                        score_type=None, probabilities=None, model_provenance=None,
                        reason='Synthetic unavailable or ineligible input.')
            with self.subTest(status=status):
                self.valid(body)
                for key in ('value', 'model_score', 'model_provenance'):
                    wrong = copy.deepcopy(body)
                    wrong[key] = example()[key]
                    self.invalid(wrong)

    def test_abstention_keeps_verified_model_provenance_but_no_prediction(self):
        body = example()
        body.update(status='abstained', value=None, finding='abstain', model_score=None,
                    score_type=None, probabilities=None, reason='blank_or_uninformative_image')
        self.valid(body)
        self.invalid({**body, 'model_score': 0.99})
        self.invalid({**body, 'value': False})
        self.invalid({**body, 'reason': ''})

    def test_uncertain_predictions_cannot_be_asserted_as_definitive_values(self):
        body = example()
        body.update(status='uncertain', value=None, model_score=0.75,
                    probabilities={'no_crack': 0.75, 'crack': 0.25},
                    reason='Below conservative classifier floor.')
        self.valid(body)
        self.invalid({**body, 'value': False})
        self.invalid({**body, 'value': True})
        for coverage in ('partial', 'unknown'):
            current = example()
            current.update(status='uncertain', value=None, coverage=coverage,
                           reason='Incomplete image coverage.')
            self.valid(current)
            self.invalid({**current, 'status': 'provisional', 'value': False})

    def test_provisional_suggestions_require_relevant_full_front_view_and_scores(self):
        for change in ({'value': None}, {'model_score': None}, {'model_provenance': None},
                       {'finding': 'abstain'}, {'score_type': None}, {'probabilities': None},
                       {'image_view': 'other'}, {'relevance': 'unknown'}, {'relevance': 'unrelated'},
                       {'coverage': 'partial'}, {'coverage': 'unknown'}, {'model_score': 0.75}):
            with self.subTest(change=change):
                self.invalid({**example(), **change})


if __name__ == '__main__':
    unittest.main()
