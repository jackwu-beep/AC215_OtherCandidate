import copy
import json
import unittest
from pathlib import Path

from pydantic import ValidationError

from contracts.models import EvidenceBundle, Money
from contracts.validation import check_sources
from test.validate_contracts import validate

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'test/fixtures/golden_v1'


def case(name='after_87'):
    return json.loads((FIXTURES / f'{name}.json').read_text())


class ContractTests(unittest.TestCase):
    def test_frozen_cases_and_revisions(self):
        self.assertEqual(validate()['status'], 'passed')

    def test_missing_observation_stays_null(self):
        data = case('before')
        bundle = EvidenceBundle.model_validate(data)
        self.assertIsNone(bundle.results[0].observed)
        self.assertEqual(bundle.results[0].requirement_status, 'UNKNOWN')

    def test_strict_input_and_boundaries(self):
        changes = [
            ('unknown field', lambda d: d.update(unexpected=True)),
            ('bad status', lambda d: d['results'][0].update(evidence_status='UNMET')),
            ('battery above 100', lambda d: d['text_evidence'][0]['fact'].update(value=101)),
            ('battery below 0', lambda d: d['text_evidence'][0]['fact'].update(value=-1)),
            ('battery string', lambda d: d['text_evidence'][0]['fact'].update(value='87')),
            ('battery boolean', lambda d: d['text_evidence'][0]['fact'].update(value=True)),
            ('negative price', lambda d: d['listing']['asking_price'].update(amount_minor=-1)),
            ('invalid currency', lambda d: d['listing']['asking_price'].update(currency='EUR')),
            ('invalid hash', lambda d: d['sources'][0].update(sha256='not-a-hash')),
            ('missing simulated flag', lambda d: d['text_evidence'][0].pop('is_simulated')),
            ('invalid schema version', lambda d: d.update(schema_version='2.0')),
            ('zero storage', lambda d: d['seller_claims'][1]['fact'].update(value=0)),
        ]
        for name, change in changes:
            with self.subTest(name=name):
                data = case()
                change(data)
                with self.assertRaises(ValidationError):
                    EvidenceBundle.model_validate(data)
        self.assertEqual(Money(amount_minor=0, currency='USD').amount_minor, 0)
        for value in (0, 100):
            data = case()
            data['text_evidence'][0]['fact']['value'] = value
            self.assertEqual(EvidenceBundle.model_validate(data).text_evidence[0].fact.value, value)

    def test_reference_and_status_invariants(self):
        changes = [
            ('duplicate image', lambda d: d['listing']['images'].append(copy.deepcopy(d['listing']['images'][0]))),
            ('duplicate evidence', lambda d: d['text_evidence'].append(copy.deepcopy(d['text_evidence'][0]))),
            ('duplicate source', lambda d: d['sources'].append(copy.deepcopy(d['sources'][0]))),
            ('cross listing', lambda d: d['text_evidence'][0].update(listing_id='other_phone')),
            ('missing source', lambda d: d['text_evidence'][0]['source'].update(source_id='missing')),
            ('missing evidence', lambda d: d['results'][0].update(evidence_ids=['missing'])),
            ('guideline as evidence', lambda d: d['results'][0].update(evidence_ids=['guideline_synthetic'])),
            ('claim as evidence', lambda d: d['results'][0].update(evidence_ids=['claim_model'])),
            ('duplicate result ID', lambda d: d['results'][0].update(evidence_ids=['ocr_expected_87', 'ocr_expected_87'])),
            ('wrong field claim', lambda d: d['results'][0].update(claim_ids=['claim_model'])),
            ('wrong evidence scope', lambda d: d['results'][0].update(scope='image')),
            ('OCR without location', lambda d: d['text_evidence'][0]['source'].update(bbox=None)),
            ('OCR outside listing', lambda d: d['text_evidence'][0]['source'].update(source_id='listing_raw')),
            ('unverified staged association', lambda d: d['text_evidence'][0].update(association='unverified')),
            ('claim without original text', lambda d: d['seller_claims'][0]['source'].update(text_span=None)),
            ('false simulated flag', lambda d: d['text_evidence'][0].update(is_simulated=False)),
            ('UNKNOWN marked MET', lambda d: d['results'][0].update(evidence_status='UNKNOWN', requirement_status='MET')),
            ('supported without evidence', lambda d: d['results'][0].update(evidence_ids=[])),
            ('parent is self', lambda d: d.update(parent_bundle_id=d['bundle_id'])),
            ('unscored model finding', lambda d: d['visual_evidence'][0].update(finding='no_crack', abstain_reason=None)),
            ('device wide vision', lambda d: d['visual_evidence'][0].update(scope='listing_attribute')),
            ('reply attachment absent', lambda d: d['replies'][0]['attachments'][0].update(image_id='missing')),
        ]
        for name, change in changes:
            with self.subTest(name=name):
                data = case()
                change(data)
                with self.assertRaises(ValidationError):
                    EvidenceBundle.model_validate(data)
        data = case('after_conflict87')
        data['results'][0]['requirement_status'] = 'UNMET'
        with self.assertRaises(ValidationError):
            EvidenceBundle.model_validate(data)

    def test_crack_detection_requires_front_screen(self):
        data = case()
        data['visual_evidence'][0].update(finding='no_crack', model_score=0.8,
            score_type='softmax_uncalibrated', model_version='synthetic_test_only', dataset_version='synthetic_test_only', abstain_reason=None)
        EvidenceBundle.model_validate(data)
        data['visual_evidence'][0]['image_id'] = 'back'
        data['visual_evidence'][0]['source']['source_id'] = 'back'
        with self.assertRaises(ValidationError):
            EvidenceBundle.model_validate(data)

    def test_source_integrity_checks(self):
        changes = [
            ('corrupt hash', lambda d: d['sources'][0].update(sha256='0' * 64)),
            ('path escape', lambda d: d['sources'][0].update(path='../outside.json')),
            ('absolute path', lambda d: d['sources'][0].update(path='/tmp/source.json')),
            ('missing file', lambda d: d['sources'][0].update(path='test/fixtures/nonexistent.png')),
            ('wrong dimensions', lambda d: d['listing']['images'][0].update(width=1)),
            ('span overflow', lambda d: d['seller_claims'][0]['source']['text_span'].update(end=9999)),
            ('wrong quote', lambda d: d['seller_claims'][0]['source']['text_span'].update(quote='invented')),
            ('box overflow', lambda d: d['text_evidence'][0]['source']['bbox'].update(width=9999)),
            ('changed snapshot', lambda d: d['listing'].update(description='rewritten listing')),
        ]
        for name, change in changes:
            with self.subTest(name=name):
                data = case()
                change(data)
                with self.assertRaises(ValueError):
                    check_sources(EvidenceBundle.model_validate(data), ROOT)

    def test_conflict_preserves_both_values(self):
        bundle = EvidenceBundle.model_validate(case('after_conflict87'))
        self.assertEqual(next(c.fact.value for c in bundle.seller_claims if c.fact.field == 'battery_capacity_pct'), 95)
        self.assertEqual(bundle.text_evidence[0].fact.value, 87)
        self.assertIsNone(bundle.results[0].observed)
        self.assertEqual(bundle.results[0].evidence_status, 'CONFLICTING')

    def test_reply_does_not_change_original_snapshot(self):
        before = EvidenceBundle.model_validate(case('before'))
        after = EvidenceBundle.model_validate(case())
        self.assertEqual(before.listing.description, after.listing.description)
        self.assertEqual(len(before.listing.images), 3)
        self.assertEqual(len(after.listing.images), 4)
        self.assertEqual(before.visual_evidence, after.visual_evidence)


if __name__ == '__main__':
    unittest.main()
