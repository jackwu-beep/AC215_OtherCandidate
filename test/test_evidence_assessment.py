"""Profile-driven assessment regressions using isolated, temporary SQLite data.

Phase 0 snapshots are adapted from public pipeline inputs only. No expected
outcomes, synthetic truth, or human/gold screen annotations enter assessment.
Hand-built observations below are labeled assessor unit inputs, not measured
OCR output. The companion HTTP smoke test exercises the actual OCR service.
"""

import base64
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'services/api/src'))

from contracts.buyer_profiles import BuyerProfile, BuyerProfileRequirements, normalize_storage_gb
from contracts.evidence_assessment import BuyerEvidenceAssessment, BuyerRequirementAssessment
from inspectbeforebuy_api.assessment import analyze_profile, extract_identity, extract_listing_facts
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.planner import extract
from test.agent_helpers import payload, picture

FIXTURES = ROOT / 'test/fixtures/p0_workflow_v1'
FIELD = {'model': 'model', 'storage': 'storage_gb', 'budget': 'asking_price_plus_shipping',
         'battery': 'battery_capacity_pct', 'carrier': 'carrier_lock', 'screen': 'visible_crack'}


def requirements(**changes):
    return BuyerProfileRequirements.model_validate(changes).model_dump(mode='json')


def criterion(target, importance='required'):
    return {'importance': importance, 'target': target}


def money(cents):
    return {'amount_minor': cents, 'currency': 'USD'}


def normalized_profile(criteria):
    return BuyerProfile(profile_id='buyer_unit_fixture', revision=1, name='Assessor unit input',
                        requirements=BuyerProfileRequirements.model_validate(criteria),
                        created_at='2026-10-13T12:00:00Z', updated_at='2026-10-13T12:00:00Z').model_dump(mode='json')


def facts(**changes):
    return {'model': 'iPhone 13', 'storage_gb': 128, 'item_price': money(28000),
            'shipping_price': money(2000), 'sale_type': 'fixed_price', **changes}


def observation(value, identifier='battery_image', association='seller_asserted_unit', view='battery_settings'):
    """Explicit synthetic assessor input; no claim that Tesseract ran here."""
    image = {'image_id': 'img_' + identifier, 'view': view, 'association': association,
             'observations': [], 'ocr_text': f'Maximum Capacity {value}%'}
    row = {'field': 'battery_capacity_pct', 'value': value, 'evidence_id': 'ev_' + identifier,
           'claim_id': image['image_id'] + ':0', 'source_id': image['image_id'],
           'image_id': image['image_id'], 'association': association, 'scope': 'image',
           'method': 'tesseract_eng', 'bbox': {'x': 0, 'y': 0, 'width': 100, 'height': 30},
           'quote': f'Maximum Capacity {value}%', 'start': 0, 'end': len(f'Maximum Capacity {value}%')}
    image['observations'] = [row]
    return image, row


def attachment_fixture(image):
    """Stub OCR semantics while retaining real input bytes and their digest."""
    def read(entry, root):
        from inspectbeforebuy_api.object_storage import install_local
        raw = base64.b64decode(entry['data_base64'], validate=True)
        result = copy.deepcopy(image)
        result['sha256'] = hashlib.sha256(raw).hexdigest()
        install_local(Path(root) / 'attachments' / result['sha256'], raw)
        return result
    return read


def assessor_record(criteria, title='Apple iPhone 13 128 GB', description='', listing_facts=None, observations=()):
    text = title + '\n' + description
    claims, _, _ = extract(text, 'listing')
    claims.extend(extract_identity(text, 'listing'))
    if listing_facts is not None:
        claims.extend(extract_listing_facts(listing_facts, 'listing_facts'))
    images = [copy.deepcopy(pair[0]) for pair in observations]
    return {'buyer_profile': {'profile': normalized_profile(criteria), 'applied_to_assessment': True},
            'title': title, 'snapshot': {'title': title, 'description': description},
            'listing_facts': copy.deepcopy(listing_facts), 'claims': claims,
            'observations': [copy.deepcopy(pair[1]) for pair in observations], 'images': images,
            'goals': {'evidence': 'observable_artifact'}, 'context': {'inventory': 'single', 'access': 'available', 'power': 'available'},
            'listing_status': 'active', 'replies': [], 'requests': [], 'evidence_corrections': [],
            'guidelines': [], 'is_simulated': True}


def finding(result, field):
    return next(item for item in result['findings'] if item['field'] == FIELD.get(field, field))


def assert_consistent(test, analysis):
    for item in analysis['findings']:
        threshold_agreement = (item['field'] == 'battery_capacity_pct' and item['evidence_status'] == 'CONFLICTING'
                               and not item['material_conflict'] and bool(item.get('observed_values')))
        if item['evidence_status'] in ('UNKNOWN', 'CONFLICTING') and not threshold_agreement:
            test.assertEqual(item['requirement_status'], 'UNKNOWN', item)
        if item['requirement_status'] in ('MET', 'UNMET'):
            test.assertTrue(item['evidence_status'] == 'SUPPORTED' or threshold_agreement, item)


class ProfileAssessmentTests(unittest.TestCase):
    def test_battery_discrepancy_preserves_values_without_blocking_same_side_decisions(self):
        for stated, observed, minimum, expected in ((92, 93, 90, 'MET'), (82, 83, 90, 'UNMET'), (92, 93, 93, 'UNKNOWN')):
            record = assessor_record({'battery': criterion(minimum)}, description=f'Battery health {stated}%',
                                     observations=[observation(observed)])
            before = copy.deepcopy(record)
            result = analyze_profile(record)
            row = finding(result, 'battery')
            self.assertEqual(row['requirement_status'], expected)
            self.assertEqual(row['evidence_status'], 'CONFLICTING')
            self.assertEqual(row['material_conflict'], expected == 'UNKNOWN')
            self.assertEqual(record, before)
            self.assertEqual(row['observed_values'], [] if expected == 'UNKNOWN' else [float(observed)])
            self.assertEqual(row['declared_values'], [float(stated)])

    def test_distinct_battery_observations_are_not_replaced_with_one_arbitrary_value(self):
        result = analyze_profile(assessor_record({'battery': criterion(90)},
            observations=[observation(92, 'one'), observation(93, 'two')]))
        row = finding(result, 'battery')
        self.assertEqual(row['requirement_status'], 'MET')
        self.assertIsNone(row['observed_value'])
        self.assertEqual(row['observed_values'], [92.0, 93.0])

    def test_disclosed_failure_is_not_a_verified_observation_or_a_preference_veto(self):
        for importance, expected in (('required', 'UNSUITABLE'), ('preferred', 'SUITABLE')):
            result = analyze_profile(assessor_record({'battery': criterion(90, importance)}, description='Battery health 82%'))
            row = finding(result, 'battery')
            self.assertTrue(row['declared_failure'])
            self.assertEqual(row['requirement_status'], 'UNKNOWN')
            self.assertEqual(row['evidence_status'], 'UNKNOWN')
            self.assertEqual(row['basis'], 'seller_statement')
            self.assertEqual(result['suitability'], expected)
            self.assertFalse(result['all_device_facts_independently_verified'])

    def test_uncertain_or_contradicted_disclosure_cannot_stop_a_purchase(self):
        for record in (assessor_record({'battery': criterion(90)}, description='Maybe battery health 82%'),
                       assessor_record({'battery': criterion(90)}, description='Battery health 82%', observations=[observation(93)])):
            result = analyze_profile(record)
            self.assertFalse(finding(result, 'battery')['declared_failure'])
            self.assertEqual(result['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_multiple_disclosures_keep_each_value_without_manufacturing_an_observation(self):
        for values, failed in (((82, 83), True), ((92, 93), False)):
            record = assessor_record({'battery': criterion(90)}, description=f'Battery health {values[0]}%')
            claims, _, _ = extract(f'Battery health {values[1]}%', 'reply')
            record['claims'].extend(claims)
            result = self.assess(record)
            row = finding(result, 'battery')
            self.assertEqual(row['declared_values'], list(values))
            self.assertIsNone(row['declared_value'])
            self.assertIsNone(row['observed_value'])
            self.assertEqual(row['observed_values'], [])
            self.assertEqual(row['requirement_status'], 'UNKNOWN')
            self.assertEqual(row['declared_failure'], failed)
            self.assertEqual([gap['gap_type'] for gap in result['gaps']], [] if failed else ['MISSING_SUPPORT'])

    def test_same_side_sample_image_cannot_promote_a_positive_declaration(self):
        for association in ('sample', 'unknown'):
            result = self.assess(assessor_record({'battery': criterion(90)}, description='Battery health 92%',
                observations=[observation(93, association=association)]))
            row = finding(result, 'battery')
            self.assertEqual(row['requirement_status'], 'UNKNOWN')
            self.assertEqual(row['observed_values'], [])
            self.assertFalse(row['declared_failure'])

    def test_carrier_disclosed_failure_preserves_unverified_attribution(self):
        for importance in ('required', 'preferred'):
            result = self.assess(assessor_record({'carrier': criterion('unlocked', importance)},
                description='Carrier locked'))
            row = finding(result, 'carrier')
            self.assertTrue(row['declared_failure'])
            self.assertEqual(row['requirement_status'], 'UNKNOWN')
            self.assertEqual(row['basis'], 'seller_statement')
            self.assertEqual(result['suitability'], 'UNSUITABLE' if importance == 'required' else 'SUITABLE')

    def test_existing_contract_payloads_default_the_additive_evidence_fields(self):
        row = self.assess(assessor_record({'battery': criterion(90)}, observations=[observation(92)]))['criteria'][0]
        for key in ('observed_values', 'declared_values', 'declared_failure'):
            row.pop(key)
        parsed = BuyerRequirementAssessment.model_validate(row)
        self.assertEqual(parsed.observed_value, 92)
        self.assertEqual(parsed.observed_values, [])
        self.assertEqual(parsed.declared_values, [])
        self.assertFalse(parsed.declared_failure)

    def assess(self, record):
        before = copy.deepcopy(record)
        result = analyze_profile(record)
        self.assertEqual(record, before, 'assessment must not erase or mutate historical evidence')
        assert_consistent(self, result)
        BuyerEvidenceAssessment.model_validate({key: result[key] for key in
            ('schema_version', 'profile_ref', 'listing_available', 'suitability', 'criteria',
             'all_device_facts_independently_verified')})
        return result

    def test_exact_variants_do_not_match_base_model(self):
        result = self.assess(assessor_record({'model': criterion('iPhone 13')},
                                           title='Apple iPhone 13 Pro 128 GB', listing_facts=facts(model='iPhone 13 Pro')))
        row = finding(result, 'model')
        self.assertEqual(row['requirement_status'], 'UNMET')
        self.assertEqual(row['observed_value'], 'iPhone 13 Pro')
        self.assertFalse(result['all_device_facts_independently_verified'])

    def test_missing_identity_stays_unknown_without_catalog_inference(self):
        result = self.assess(assessor_record({'model': criterion('iPhone 13')}, title='Used unlocked phone', listing_facts=facts(model=None)))
        self.assertEqual(finding(result, 'model')['requirement_status'], 'UNKNOWN')

    def test_title_and_structured_model_conflict_preserves_both_sources(self):
        record = assessor_record({'model': criterion('iPhone 13')}, title='iPhone 13 Pro 128 GB', listing_facts=facts())
        row = finding(self.assess(record), 'model')
        self.assertEqual(row['evidence_status'], 'CONFLICTING')
        self.assertEqual(row['requirement_status'], 'UNKNOWN')
        self.assertGreaterEqual(len(row['active_source_ids']), 2)

    def test_storage_is_minimum_and_tb_uses_decimal_gb(self):
        for minimum, storage, status in ((128, 128, 'MET'), (256, 128, 'UNMET'), (1000, 1000, 'MET')):
            with self.subTest(minimum=minimum, storage=storage):
                title = f'iPhone 13 {"1 TB" if storage == 1000 else str(storage) + " GB"}'
                result = self.assess(assessor_record({'storage': criterion(minimum)}, title=title, listing_facts=facts(storage_gb=storage)))
                self.assertEqual(finding(result, 'storage')['requirement_status'], status)

    def test_budget_compares_item_plus_shipping_with_exact_boundary(self):
        for shipping, status in ((1999, 'MET'), (2000, 'MET'), (2001, 'UNMET')):
            with self.subTest(shipping=shipping):
                result = self.assess(assessor_record({'budget': criterion(money(30000))}, listing_facts=facts(shipping_price=money(shipping))))
                self.assertEqual(finding(result, 'budget')['requirement_status'], status)
                self.assertEqual(finding(result, 'budget')['observed_value']['amount_minor'], 28000 + shipping)

    def test_missing_shipping_or_nonfinal_auction_price_cannot_support_budget(self):
        for value in (facts(shipping_price=None), facts(item_price=None), facts(sale_type='auction'), facts(sale_type='unknown')):
            with self.subTest(value=value):
                result = self.assess(assessor_record({'budget': criterion(money(40000))}, listing_facts=value))
                self.assertEqual(finding(result, 'budget')['requirement_status'], 'UNKNOWN')

    def test_legacy_float_asking_price_cannot_imply_free_shipping_or_usd(self):
        record = assessor_record({'budget': criterion(money(40000))})
        record['asking_price'] = 280.0
        self.assertEqual(finding(self.assess(record), 'budget')['requirement_status'], 'UNKNOWN')

    def test_battery_claim_needs_observable_support_by_default(self):
        result = self.assess(assessor_record({'battery': criterion(90)}, description='Battery health 92%'))
        row = finding(result, 'battery')
        self.assertEqual(row['requirement_status'], 'UNKNOWN')
        self.assertEqual(row['declared_value'], 92)
        self.assertTrue(row['claim_ids'])
        self.assertFalse(row['evidence_ids'])

    def test_profile_battery_assertion_never_inherits_legacy_seller_statement_permission(self):
        record = assessor_record({'battery': criterion(90)}, description='Battery health 92%')
        record['goals']['evidence'] = 'seller_statement'
        row = finding(self.assess(record), 'battery')
        self.assertEqual(row['requirement_status'], 'UNKNOWN')
        self.assertEqual(row['declared_value'], 92)

    def test_associated_readable_capacity_supports_battery_at_image_scope(self):
        result = self.assess(assessor_record({'battery': criterion(90)}, observations=[observation(90)]))
        row = finding(result, 'battery')
        self.assertEqual(row['requirement_status'], 'MET')
        self.assertEqual(row['observed_value'], 90)
        self.assertFalse(result['all_device_facts_independently_verified'])

    def test_sample_unlinked_wrongview_or_missingimage_never_supports_battery(self):
        pairs = [observation(92, association='sample'), observation(92, association='unknown'), observation(92, view='other')]
        for pair in pairs:
            with self.subTest(image=pair[0]):
                result = self.assess(assessor_record({'battery': criterion(90)}, observations=[pair]))
                self.assertEqual(finding(result, 'battery')['requirement_status'], 'UNKNOWN')
        record = assessor_record({'battery': criterion(90)}, observations=[observation(92)])
        record['images'] = []
        self.assertEqual(finding(self.assess(record), 'battery')['requirement_status'], 'UNKNOWN')

    def test_carrier_settings_pass_fail_and_association_limits(self):
        for value, association, expected in (('unlocked', 'seller_asserted_unit', 'MET'),
                                             ('locked', 'seller_asserted_unit', 'UNMET'),
                                             ('unlocked', 'unknown', 'UNKNOWN'),
                                             ('unlocked', 'sample', 'UNKNOWN')):
            image, observed = observation(92, 'carrier', association=association, view='device_info')
            observed.update(field='carrier_lock', value=value, quote='No SIM restrictions' if value == 'unlocked' else 'Carrier locked')
            image['observations'] = [observed]
            with self.subTest(value=value, association=association):
                result = self.assess(assessor_record({'carrier': criterion('unlocked')}, observations=[(image, observed)]))
                row = finding(result, 'carrier')
                self.assertEqual(row['requirement_status'], expected)
                self.assertEqual(row['scope'], 'seller_associated_settings')

    def test_generic_exterior_review_cannot_identify_profile_front_screen_condition(self):
        for value in (True, False):
            image = {'image_id': 'img_unqualified_exterior', 'view': 'exterior', 'association': 'seller_asserted_unit'}
            observed = {'field': 'visible_crack', 'value': value, 'evidence_id': 'review_unknown_side',
                        'image_id': image['image_id'], 'association': 'seller_asserted_unit',
                        'scope': 'image', 'method': 'buyer_image_review'}
            with self.subTest(visible_crack=value):
                result = self.assess(assessor_record({'screen': criterion('no_visible_crack')}, observations=[(image, observed)]))
                self.assertEqual(finding(result, 'screen')['requirement_status'], 'UNKNOWN')

    def test_profile_no_crack_needs_explicit_front_view_and_coverage(self):
        for value, coverage, expected in ((True, False, 'UNMET'), (False, False, 'UNKNOWN'), (False, True, 'MET')):
            image = {'image_id': 'img_explicit_front', 'view': 'front_screen', 'association': 'seller_asserted_unit'}
            observed = {'field': 'visible_crack', 'value': value, 'evidence_id': 'review_explicit_front',
                        'image_id': image['image_id'], 'association': 'seller_asserted_unit', 'scope': 'image',
                        'method': 'buyer_image_review', 'front_screen_confirmed': True, 'sufficient_coverage': coverage}
            with self.subTest(visible_crack=value, coverage=coverage):
                result = self.assess(assessor_record({'screen': criterion('no_visible_crack')}, observations=[(image, observed)]))
                self.assertEqual(finding(result, 'screen')['requirement_status'], expected)

    def test_material_and_immaterial_contradictions_never_become_supported(self):
        for second, material in ((87, True), (93, False)):
            with self.subTest(second=second):
                record = assessor_record({'battery': criterion(90)}, description='Battery health 92%',
                                         observations=[observation(92, 'initial'), observation(second, 'later')])
                row = finding(self.assess(record), 'battery')
                self.assertEqual(row['evidence_status'], 'CONFLICTING')
                self.assertEqual(row['requirement_status'], 'UNKNOWN' if material else 'MET')
                self.assertEqual(row['material_conflict'], material)
                self.assertEqual([value['value'] for value in record['observations']], [92, second])

    def test_named_supported_correction_resolves_only_named_sources_and_preserves_ledger(self):
        record = assessor_record({'battery': criterion(90)}, observations=[observation(87, 'old'), observation(92, 'new')])
        record['evidence_corrections'] = [{'superseded_ids': ['ev_old'], 'replacement_id': 'ev_new',
                                          'reason': 'Old screenshot predates the replacement battery.'}]
        row = finding(self.assess(record), 'battery')
        self.assertEqual(row['requirement_status'], 'MET')
        self.assertIn('ev_old', row['superseded_source_ids'])
        self.assertNotIn('ev_old', row['active_source_ids'])
        self.assertEqual(len(record['observations']), 2)

    def test_invalid_correction_cannot_silently_remove_conflicting_evidence(self):
        record = assessor_record({'battery': criterion(90)}, observations=[observation(87, 'old'), observation(92, 'new')])
        for replacement in ('missing', 'sample'):
            current = copy.deepcopy(record)
            if replacement == 'sample':
                image, row = observation(92, 'sample', association='sample')
                current['images'].append(image)
                current['observations'].append(row)
            current['evidence_corrections'] = [{'superseded_ids': ['ev_old'], 'replacement_id': 'ev_' + replacement, 'reason': 'Correction'}]
            with self.subTest(replacement=replacement):
                self.assertEqual(finding(self.assess(current), 'battery')['evidence_status'], 'CONFLICTING')

    def test_explicit_declaration_correction_resolves_typo_without_promoting_claim_to_proof(self):
        record = assessor_record({'battery': criterion(90)}, description='Battery health 92%', observations=[observation(93)])
        reply_claims, _, _ = extract('Battery health 93%', 'reply_confirmed')
        record['claims'].extend(reply_claims)
        old = next(row for row in record['claims'] if row['field'] == 'battery_capacity_pct' and row['value'] == 92)
        record['evidence_corrections'] = [{'superseded_ids': [old['claim_id']],
            'replacement_id': reply_claims[0]['claim_id'], 'reason': 'Seller identifies listing92 as a typo, confirmed by current screenshot.'}]
        self.assertEqual(finding(self.assess(record), 'battery')['requirement_status'], 'MET')
        record['observations'], record['images'] = [], []
        self.assertEqual(finding(self.assess(record), 'battery')['requirement_status'], 'UNKNOWN')
        self.assertEqual(len(record['claims']), 4)  # two identity rows plus two battery declarations

    def test_observation_cannot_be_superseded_by_a_weaker_seller_declaration(self):
        record = assessor_record({'battery': criterion(90)}, description='Battery health 92%', observations=[observation(87)])
        replacement = next(row['claim_id'] for row in record['claims'] if row['field'] == 'battery_capacity_pct')
        record['evidence_corrections'] = [{'superseded_ids': ['ev_battery_image'], 'replacement_id': replacement, 'reason': 'Seller says ignore the image.'}]
        self.assertEqual(finding(self.assess(record), 'battery')['evidence_status'], 'CONFLICTING')

    def test_required_and_preferred_failures_have_different_candidate_effect(self):
        for importance in ('required', 'preferred'):
            record = assessor_record({'model': criterion('iPhone 13', importance)}, title='iPhone 13 Pro', listing_facts=facts(model='iPhone 13 Pro'))
            result = self.assess(record)
            self.assertEqual(finding(result, 'model')['requirement_status'], 'UNMET')
            self.assertEqual(result['suitability'], 'UNSUITABLE' if importance == 'required' else 'SUITABLE')

    def test_unused_profile_battery_does_not_inherit_legacy_threshold(self):
        record = assessor_record({'model': criterion('iPhone 13')}, listing_facts=facts())
        record['goals']['minimum_battery'] = 90.0
        self.assertNotIn('battery_capacity_pct', [row['field'] for row in self.assess(record)['findings']])

    def test_rag_general_guidance_never_satisfies_device_battery(self):
        record = assessor_record({'battery': criterion(90)})
        record['guidelines'] = [{'field': 'battery_capacity_pct', 'passages': [{'text': 'Battery capacity is 92%', 'evidence_scope': 'general_guidance_only'}]}]
        self.assertEqual(finding(self.assess(record), 'battery')['requirement_status'], 'UNKNOWN')

    def test_contract_rejects_inconsistent_supported_conflicting_and_target_states(self):
        result = self.assess(assessor_record({'battery': criterion(90)}, observations=[observation(92)]))
        valid = result['criteria'][0]
        invalid = [
            {**valid, 'evidence_status': 'CONFLICTING', 'discrepancy': True, 'material_conflict': True},
            {**valid, 'evidence_status': 'UNKNOWN'},
            {**valid, 'requirement_status': 'UNMET'},
            {**valid, 'target': True},
            {**valid, 'active_source_ids': []},
            {**valid, 'superseded_source_ids': valid['active_source_ids']},
            {**valid, 'scope': 'listing_attribute'},
        ]
        for body in invalid:
            with self.subTest(body=body), self.assertRaises(ValidationError):
                BuyerRequirementAssessment.model_validate(body)

    def test_contract_bounds_threshold_agreement_and_disclosed_failure(self):
        result = analyze_profile(assessor_record({'battery': criterion(90)}, description='Battery health 92%',
                                                observations=[observation(93)]))
        row = result['criteria'][0]
        BuyerRequirementAssessment.model_validate(row)
        for changes in ({'basis': 'seller_statement'}, {'evidence_ids': []}, {'active_source_ids': []},
                        {'declared_values': [87.0], 'declared_value': 87.0},
                        {'observed_values': [87.0, 93.0], 'observed_value': None}, {'declared_failure': True}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                BuyerRequirementAssessment.model_validate({**row, **changes})
        failure = analyze_profile(assessor_record({'battery': criterion(90)}, description='Battery health 82%'))['criteria'][0]
        for changes in ({'declared_values': [92.0], 'declared_value': 92.0}, {'claim_ids': []}, {'material_conflict': True}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                BuyerRequirementAssessment.model_validate({**failure, **changes})

    def test_contract_rejects_duplicate_criteria_and_false_suitability(self):
        result = self.assess(assessor_record({'battery': criterion(90)}))
        body = {key: result[key] for key in ('schema_version', 'profile_ref', 'listing_available',
                'suitability', 'criteria', 'all_device_facts_independently_verified')}
        with self.assertRaises(ValidationError):
            BuyerEvidenceAssessment.model_validate({**body, 'suitability': 'SUITABLE'})
        with self.assertRaises(ValidationError):
            BuyerEvidenceAssessment.model_validate({**body, 'criteria': body['criteria'] * 2})

    def test_identity_extraction_keeps_exact_spans_and_ignores_accessory_context(self):
        text = 'Apple iPhone 13 Pro Max 1 TB. Not iPhone 13. Case for iPhone 14.'
        rows = extract_identity(text, 'source_test')
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(text[row['start']:row['end']], row['quote'])
            self.assertEqual(row['source_id'], 'source_test')
        models = [row['value'] for row in rows if row['field'] == 'model']
        self.assertIn('iPhone 13 Pro Max', models)
        self.assertNotIn('iPhone 13', models)
        self.assertNotIn('iPhone 14', models)
        self.assertIn(1000, [row['value'] for row in rows if row['field'] == 'storage_gb'])

    def test_device_settings_identity_requires_labels_and_never_uses_free_capacity(self):
        for text in ('Model Name: iPhone 13 Pro\nCapacity: 256 GB\nAvailable Capacity: 64 GB\nOther picture iPhone 14',
                     'Model Name: iPhone 13 Pro Capacity: 256 GB Available Capacity: 64 GB',
                     'Model Name iPhone 13 Pro Capacity 256 GB Available Capacity 64 GB'):
            with self.subTest(text=text):
                rows = extract_identity(text, 'settings_input', settings_only=True)
                self.assertEqual([(row['field'], row['value']) for row in rows], [('model', 'iPhone 13 Pro'), ('storage_gb', 256)])
                for row in rows:
                    self.assertEqual(text[row['start']:row['end']], row['quote'])

    def test_identity_extraction_preserves_legacy_s_family_and_variant(self):
        for text, expected in (('iPhone 6s Plus 128 GB', 'iPhone 6s Plus'), ('Model Name: iPhone 6s Plus', 'iPhone 6s Plus')):
            with self.subTest(text=text):
                rows = extract_identity(text, 'legacy_model', settings_only=text.startswith('Model Name'))
                self.assertEqual([row['value'] for row in rows if row['field'] == 'model'], [expected])

    def test_ambiguous_choices_ram_and_available_capacity_do_not_become_selected_storage(self):
        for text in ('Choose iPhone 13 or iPhone 14 128 GB', 'iPhone 13 128/256 GB', 'iPhone 13 8 GB RAM'):
            with self.subTest(text=text):
                rows = extract_identity(text, 'choice')
                self.assertNotIn('storage_gb', [row['field'] for row in rows])

    def test_question_uncertainty_and_free_capacity_are_not_explicit_identity_claims(self):
        for text in ('Is this iPhone 13 128 GB?', 'Possibly iPhone 13',
                     'Case for iPhone 13 128 GB', 'Available Capacity: 64 GB', '64 GB available capacity'):
            with self.subTest(text=text):
                self.assertFalse(extract_identity(text, 'unqualified_identity'))

    def test_battery_question_with_matching_source_span_is_not_a_declaration(self):
        record = assessor_record({'battery': criterion(90)}, description='Battery health 92%?')
        result = self.assess(record)
        self.assertEqual(finding(result, 'battery')['requirement_status'], 'UNKNOWN')
        self.assertIsNone(finding(result, 'battery')['declared_value'])

    def test_phase0_snapshot_identity_and_price_regressions_exclude_future_labels(self):
        before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in FIXTURES.iterdir() if path.is_file()}
        wanted = {'p0-006-model-variant-mismatch': ('model', 'UNMET'),
                  'p0-007-model-title-aspect-conflict': ('model', 'UNKNOWN'),
                  'p0-008-storage-below-minimum': ('storage', 'UNMET'),
                  'p0-009-terabyte-normalization': ('storage', 'MET'),
                  'p0-010-model-missing-resolved': ('model', 'UNKNOWN'),
                  'p0-011-shipping-missing-then-over-budget': ('budget', 'UNKNOWN'),
                  'p0-012-shipping-total-at-budget': ('budget', 'MET'),
                  'p0-013-shipping-total-over-budget': ('budget', 'UNMET'),
                  'p0-016-auction-bid-not-final-price': ('budget', 'UNKNOWN')}
        count = 0
        for line in (FIXTURES / 'cases.jsonl').read_text().splitlines():
            case = json.loads(line)
            if case['case_id'] not in wanted:
                continue
            field, expected = wanted[case['case_id']]
            # Explicit input allowlist: never read expected, truth, or gold annotations.
            snapshot = case['listing_snapshot']
            preferences = {field: case['buyer_preferences'][field]}
            listing_facts = {'model': snapshot.get('model_aspect'),
                             'storage_gb': normalize_storage_gb(snapshot['storage_aspect']) if snapshot.get('storage_aspect') else None,
                             'item_price': snapshot.get('price'), 'shipping_price': snapshot.get('shipping'),
                             'sale_type': 'fixed_price' if snapshot.get('buying_option') == 'FIXED_PRICE' else 'auction'}
            with self.subTest(case=case['case_id']):
                record = assessor_record(preferences, snapshot['title'], snapshot['description'], listing_facts)
                self.assertEqual(finding(self.assess(record), field)['requirement_status'], expected)
            count += 1
        self.assertEqual(count, len(wanted))
        self.assertEqual(before, {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in FIXTURES.iterdir() if path.is_file()})


class ProfileEvidenceApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='inspectbeforebuy-evidence-tests-')
        self.root = Path(self.directory.name)
        self.app = create_app(self.root, 'http://127.0.0.1:9')
        self.client = TestClient(self.app)
        self.guidance = patch('inspectbeforebuy_api.main.add_guidance', side_effect=lambda record, _: record)
        self.guidance.start()

    def tearDown(self):
        self.guidance.stop()
        self.client.close()
        self.directory.cleanup()

    def profile(self, **criteria):
        response = self.client.post('/buyer-profiles', json={'name': 'Evidence test', 'requirements': criteria})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def create(self, profile=None, **changes):
        body = payload(**{'goals': {}, 'title': 'Apple iPhone 13 128 GB', 'listing_facts': facts(), **changes})
        if profile:
            body.update(buyer_profile_id=profile['profile_id'], buyer_profile_revision=profile['revision'])
        response = self.client.post('/trackers', json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def action(self, record, route, event, **changes):
        body = {'event_id': event, 'expected_revision': record['revision'], **changes}
        response = self.client.post(f"/trackers/{record['tracker_id']}/{route}", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), body

    def send(self, record, event='sent'):
        request = next(item for item in reversed(record['requests']) if item['status'] == 'DRAFT')
        return self.action(record, 'sent', event, request_id=request['request_id'], mode='simulation', confirmation=True)[0]

    def test_real_ocr_same_side_difference_does_not_draft_a_conflict_question(self):
        profile = self.profile(battery=criterion(90))
        record = self.create(profile, description='Battery health 92%', images=[picture('Maximum Capacity 93%')])
        self.assertEqual(finding(record['analysis'], 'battery')['requirement_status'], 'MET')
        self.assertEqual(finding(record['analysis'], 'battery')['evidence_status'], 'CONFLICTING')
        self.assertFalse(record['analysis']['selected'])
        self.assertFalse(record['requests'])

    def test_declared_battery_failure_stops_outreach_without_changing_the_snapshot(self):
        profile = self.profile(battery=criterion(90), carrier=criterion('unlocked'))
        record = self.create(profile, description='Battery health 82%')
        self.assertEqual(record['status'], 'DECLARED_UNSUITABLE')
        self.assertFalse(record['analysis']['selected'])
        self.assertFalse(record['requests'])
        self.assertEqual(record['snapshot']['description'], 'Battery health 82%')

    def test_identity_artifacts_respect_sealed_access_and_power_prerequisites(self):
        profile = self.profile(model=criterion('iPhone 13'), storage=criterion(128))
        for changes in ({'sealed': True}, {'access': 'unavailable'}, {'power': 'unavailable'}):
            context = {'inventory': 'single', 'access': 'available', 'power': 'available', **changes}
            record = self.create(profile, title='Unspecified phone', listing_facts=None, context=context)
            for gap in record['analysis']['selected']:
                self.assertIsNone(gap['requested_artifact'])
                self.assertNotIn('About', gap['question'])
                self.assertEqual(gap['capability'], 'unavailable')

    def test_unknown_identity_capability_is_conditional_and_shared_about_view_uses_one_photo(self):
        profile = self.profile(model=criterion('iPhone 13'), storage=criterion(128), battery=criterion(90))
        record = self.create(profile, title='Unspecified phone', listing_facts=None,
            context={'inventory': 'single', 'access': 'unknown', 'power': 'unknown'})
        self.assertEqual({g['field'] for g in record['analysis']['selected']}, {'model', 'storage_gb', 'battery_capacity_pct'})
        self.assertTrue(all(g['capability'] == 'conditional' for g in record['analysis']['selected']))
        self.assertEqual(record['analysis']['draft'].count('About'), 1)
        self.assertEqual(len(record['analysis']['draft'].splitlines()), 2)

    def test_create_applies_pinned_profile_before_drafting(self):
        profile = self.profile(model=criterion('iPhone 13'), storage=criterion(128), budget=criterion(money(30000)))
        record = self.create(profile)
        self.assertTrue(record['buyer_profile']['applied_to_assessment'])
        for key in ('model', 'storage', 'budget'):
            self.assertEqual(finding(record['analysis'], key)['requirement_status'], 'MET')
        self.assertFalse(record['analysis']['selected'])
        self.assertFalse(record['requests'])
        self.assertNotIn('buyer_profile_id', record['snapshot'])

    def test_hard_missing_criteria_precede_preferred_criteria_in_questions(self):
        profile = self.profile(model=criterion('iPhone 13'), battery=criterion(90),
                               carrier=criterion('unlocked'), screen=criterion('no_visible_crack', 'preferred'))
        record = self.create(profile)
        selected = record['analysis']['selected']
        self.assertTrue(selected)
        priorities = [row['importance'] for row in selected]
        self.assertEqual(priorities, sorted(priorities, key=lambda value: value != 'required'))
        self.assertIn('battery_capacity_pct', [row['field'] for row in selected])
        self.assertLessEqual(len(selected), 3)
        self.assertLessEqual(sum(bool(row['requested_artifact']) for row in selected), 2)

    def test_profile_link_reassesses_and_detach_restores_explicit_legacy_goals(self):
        plain = self.create()
        snapshot = copy.deepcopy(plain['snapshot'])
        profile = self.profile(model=criterion('iPhone 13 Pro'))
        linked, _ = self.action(plain, 'buyer-profile', 'link', profile_id=profile['profile_id'], profile_revision=1)
        self.assertEqual(finding(linked['analysis'], 'model')['requirement_status'], 'UNMET')
        self.assertEqual(linked['snapshot'], snapshot)
        detached, _ = self.action(linked, 'buyer-profile', 'detach', profile_id=None, profile_revision=None)
        self.assertNotIn('buyer_profile', detached)
        self.assertEqual(detached['goals'], plain['goals'])
        self.assertEqual(detached['analysis'], plain['analysis'])
        history = self.client.get(f"/trackers/{plain['tracker_id']}/history").json()
        self.assertEqual(history[0], plain)
        self.assertEqual(history[1]['buyer_profile']['profile'], profile)

    def test_profile_required_battery_overrides_old_seller_statement_policy(self):
        profile = self.profile(battery=criterion(90))
        record = self.create(profile, description='Battery health 92%',
                             goals={'minimum_battery': 90.0, 'evidence': 'seller_statement'})
        self.assertEqual(finding(record['analysis'], 'battery')['requirement_status'], 'UNKNOWN')
        self.assertIn('battery_capacity_pct', [item['field'] for item in record['analysis']['selected']])
        self.assertEqual(record['goals']['evidence'], 'seller_statement', 'Preserve the legacy goal for later detach.')

    def test_explicit_auxiliary_legacy_goal_remains_required_with_a_profile(self):
        profile = self.profile(model=criterion('iPhone 13'))
        record = self.create(profile, goals={'account_unlocked': True})
        self.assertEqual(finding(record['analysis'], 'model')['requirement_status'], 'MET')
        activation = finding(record['analysis'], 'activation_lock')
        self.assertEqual(activation['requirement_status'], 'UNKNOWN')
        self.assertEqual(activation['importance'], 'required')
        self.assertIn('activation_lock', [item['field'] for item in record['analysis']['selected']])
        self.assertEqual(record['analysis']['decision'], 'MORE_INFORMATION_NEEDED')
        analysis = record['analysis']
        BuyerEvidenceAssessment.model_validate({key: analysis[key] for key in
            ('schema_version', 'profile_ref', 'listing_available', 'suitability', 'criteria',
             'auxiliary_requirements', 'all_device_facts_independently_verified')})

    def test_relink_stales_old_drafts_and_preserves_an_outstanding_request(self):
        profile = self.profile(battery=criterion(90))
        plain = self.create(goals={'minimum_battery': 90.0})
        old_draft = plain['requests'][-1]['request_id']
        linked, _ = self.action(plain, 'buyer-profile', 'link', profile_id=profile['profile_id'], profile_revision=1)
        self.assertEqual(next(item for item in linked['requests'] if item['request_id'] == old_draft)['status'], 'STALE')
        self.assertEqual(sum(item['status'] == 'DRAFT' for item in linked['requests']), 1)
        sent = self.send(linked)
        outstanding = next(item for item in sent['requests'] if item['status'] == 'AWAITING_REPLY')
        relinked, _ = self.action(sent, 'buyer-profile', 'relink', profile_id=profile['profile_id'], profile_revision=1)
        current = next(item for item in relinked['requests'] if item['request_id'] == outstanding['request_id'])
        self.assertEqual(current, outstanding)
        self.assertEqual(relinked['status'], 'AWAITING_REPLY')
        self.assertFalse(any(item['status'] == 'DRAFT' for item in relinked['requests']))

    def test_listing_price_update_reassesses_without_rewriting_original_snapshot(self):
        profile = self.profile(budget=criterion(money(30000)))
        initial = self.create(profile)
        updated, _ = self.action(initial, 'update', 'shipping-update', listing_facts=facts(shipping_price=money(2001)))
        self.assertEqual(finding(updated['analysis'], 'budget')['requirement_status'], 'UNMET')
        self.assertEqual(updated['snapshot'], initial['snapshot'])
        history = self.client.get(f"/trackers/{initial['tracker_id']}/history").json()
        self.assertEqual(finding(history[0]['analysis'], 'budget')['requirement_status'], 'MET')

    def test_typed_seller_price_reply_resolves_missing_shipping_without_rewriting_snapshot(self):
        profile = self.profile(budget=criterion(money(30000)))
        initial = self.create(profile, listing_facts=facts(shipping_price=None))
        self.assertEqual(finding(initial['analysis'], 'budget')['requirement_status'], 'UNKNOWN')
        self.assertEqual(initial['analysis']['selected'][0]['field'], 'asking_price_plus_shipping')
        sent = self.send(initial)
        result, body = self.action(sent, 'reply', 'confirmed-price', request_id=sent['requests'][-1]['request_id'],
            message='The fixed price is $280 and shipping is $20 in USD.', listing_facts=facts())
        self.assertEqual(finding(result['analysis'], 'budget')['requirement_status'], 'MET')
        self.assertEqual(finding(result['analysis'], 'budget')['observed_value']['amount_minor'], 30000)
        self.assertEqual(result['snapshot'], initial['snapshot'])
        self.assertIsNone(result['snapshot']['listing_facts']['shipping_price'])
        self.assertEqual(result['replies'][-1]['facts_attribution'], 'buyer_entered_seller_confirmation')
        self.assertEqual(result['replies'][-1]['listing_facts']['shipping_price']['amount_minor'], 2000)
        replay = self.client.post(f"/trackers/{result['tracker_id']}/reply", json=body)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), result)

    def test_listing_refresh_preserves_conflicting_seller_price_until_named_correction(self):
        profile = self.profile(budget=criterion(money(30000)), battery=criterion(90))
        initial = self.create(profile)
        self.assertEqual(finding(initial['analysis'], 'budget')['requirement_status'], 'MET')
        sent = self.send(initial)
        quoted, _ = self.action(sent, 'reply', 'seller-price-quote',
            request_id=sent['requests'][-1]['request_id'],
            message='The item is $280 and shipping is $30; I will check the battery.',
            listing_facts=facts(shipping_price=money(3000)))
        seller_claim = next(item for item in quoted['claims']
                            if item['field'] == 'asking_price_plus_shipping'
                            and item['source_id'] == 'reply_seller-price-quote')
        self.assertEqual(seller_claim['value']['amount_minor'], 31000)
        self.assertEqual(finding(quoted['analysis'], 'budget')['evidence_status'], 'CONFLICTING')

        refreshed, _ = self.action(quoted, 'update', 'refresh-listing-price', listing_facts=facts())
        budget = finding(refreshed['analysis'], 'budget')
        self.assertEqual(budget['evidence_status'], 'CONFLICTING')
        self.assertEqual(budget['requirement_status'], 'UNKNOWN')
        self.assertIn(seller_claim['claim_id'], budget['active_source_ids'])
        self.assertNotIn(seller_claim['claim_id'], budget['superseded_source_ids'])
        self.assertIn(seller_claim, refreshed['claims'])
        self.assertEqual(refreshed['snapshot'], initial['snapshot'])
        replacement = next(item for item in refreshed['claims']
                           if item['field'] == 'asking_price_plus_shipping'
                           and item['source_id'] == 'listing_update_refresh-listing-price')
        corrected, _ = self.action(refreshed, 'correct-evidence', 'correct-seller-price',
            superseded_ids=[seller_claim['claim_id']], replacement_id=replacement['claim_id'],
            reason='Seller confirms the $30 shipping quote was a typo; the listing shipping is $20.')
        resolved = finding(corrected['analysis'], 'budget')
        self.assertEqual(resolved['requirement_status'], 'MET')
        self.assertEqual(resolved['observed_value']['amount_minor'], 30000)
        self.assertIn(seller_claim['claim_id'], resolved['superseded_source_ids'])
        self.assertEqual(corrected['claims'], refreshed['claims'])
        history = self.client.get(f"/trackers/{initial['tracker_id']}/history").json()
        self.assertEqual(history[-2], refreshed)
        self.assertEqual(history[-1], corrected)
        self.assertEqual(finding(history[-2]['analysis'], 'budget')['evidence_status'], 'CONFLICTING')

    def test_legacy_float_price_update_invalidates_old_typed_total(self):
        profile = self.profile(budget=criterion(money(30000)))
        initial = self.create(profile)
        updated, _ = self.action(initial, 'update', 'legacy-price-update', asking_price=281.0)
        self.assertEqual(finding(updated['analysis'], 'budget')['requirement_status'], 'UNKNOWN')
        self.assertIsNone(finding(updated['analysis'], 'budget')['observed_value'])
        self.assertEqual(updated['snapshot'], initial['snapshot'])
        self.assertTrue(updated['evidence_retractions'])

    def test_unavailable_listing_is_unsuitable_even_when_all_profile_criteria_are_met(self):
        profile = self.profile(model=criterion('iPhone 13'), budget=criterion(money(30000)))
        initial = self.create(profile)
        updated, _ = self.action(initial, 'update', 'sold', status='sold')
        self.assertTrue(all(item['requirement_status'] == 'MET' for item in updated['analysis']['criteria']))
        self.assertFalse(updated['analysis']['listing_available'])
        self.assertEqual(updated['analysis']['suitability'], 'UNSUITABLE')
        self.assertEqual(updated['status'], 'LISTING_UNAVAILABLE')
        self.assertFalse(updated['analysis']['selected'])

    def test_profile_variant_change_archives_old_claims_and_observations(self):
        profile = self.profile(model=criterion('iPhone 13'), battery=criterion(90))
        image, _ = observation(92)
        with patch('inspectbeforebuy_api.main.inspect_attachment', side_effect=attachment_fixture(image)):
            initial = self.create(profile, description='Battery health 92%',
                images=[{'data_base64': 'YQ==', 'view': 'battery_settings', 'association': 'seller_asserted_unit'}])
        self.assertEqual(finding(initial['analysis'], 'battery')['requirement_status'], 'MET')
        updated, _ = self.action(initial, 'update', 'different-unit', variant='Different offered unit')
        for field in ('battery', 'model'):
            self.assertEqual(finding(updated['analysis'], field)['requirement_status'], 'UNKNOWN')
        self.assertFalse(updated['claims'])
        self.assertFalse(updated['observations'])
        archive = updated['archived_evidence'][-1]
        self.assertEqual(archive['claims'], initial['claims'])
        self.assertEqual(archive['observations'], initial['observations'])
        self.assertEqual(updated['snapshot'], initial['snapshot'])

    def test_current_generic_exterior_review_api_cannot_fail_a_profile_screen_requirement(self):
        profile = self.profile(screen=criterion('no_visible_crack'))
        image = {'image_id': 'img_generic_exterior', 'view': 'exterior', 'association': 'seller_asserted_unit',
                 'observations': [], 'error': 'exterior needs human review', 'sha256': 'synthetic',
                 'ocr_text': '', 'width': 100, 'height': 100, 'media_type': 'image/png'}
        with patch('inspectbeforebuy_api.main.inspect_attachment', side_effect=attachment_fixture(image)):
            initial = self.create(profile, images=[{'data_base64': 'YQ==', 'view': 'exterior', 'association': 'seller_asserted_unit'}])
        reviewed, _ = self.action(initial, 'review-image', 'unknown-side-review', image_id=image['image_id'], visible_crack=True)
        self.assertEqual(finding(reviewed['analysis'], 'screen')['requirement_status'], 'UNKNOWN')
        self.assertEqual(reviewed['analysis']['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertEqual(reviewed['observations'][-1]['value'], True, 'Preserve the visible crack observation without inventing the pictured side.')

    def test_profile_revision_change_does_not_retroactively_change_assessment(self):
        profile = self.profile(budget=criterion(money(30000)))
        tracker = self.create(profile)
        response = self.client.put(f"/buyer-profiles/{profile['profile_id']}", json={
            'event_id': 'lower-budget', 'expected_revision': 1, 'name': profile['name'],
            'requirements': {'budget': criterion(money(20000))}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(f"/trackers/{tracker['tracker_id']}").json(), tracker)
        relinked, _ = self.action(tracker, 'buyer-profile', 'relink', profile_id=profile['profile_id'], profile_revision=2)
        self.assertEqual(finding(relinked['analysis'], 'budget')['requirement_status'], 'UNMET')

    def test_profiled_reply_correction_retains_claims_observations_and_history(self):
        profile = self.profile(battery=criterion(90))
        record = self.create(profile, description='Battery health 92%')
        record = self.send(record)
        image, row = observation(87)
        with patch('inspectbeforebuy_api.main.inspect_attachment', side_effect=attachment_fixture(image)):
            result, reply_body = self.action(record, 'reply', 'reply-conflict', request_id=record['requests'][-1]['request_id'],
                                            message='This screenshot is from the offered phone.',
                                            images=[{'data_base64': 'YQ==', 'view': 'battery_settings', 'association': 'seller_asserted_unit'}])
        self.assertEqual(finding(result['analysis'], 'battery')['evidence_status'], 'CONFLICTING')
        old_claim = next(item for item in result['claims'] if item['field'] == 'battery_capacity_pct')
        corrected, body = self.action(result, 'correct-evidence', 'correct', superseded_ids=[old_claim['claim_id']],
                                      replacement_id=row['evidence_id'], reason='Seller confirms the listing battery percentage was a typo.')
        self.assertEqual(finding(corrected['analysis'], 'battery')['requirement_status'], 'UNMET')
        self.assertEqual(corrected['claims'], result['claims'])
        self.assertEqual(corrected['observations'], result['observations'])
        self.assertEqual(len(corrected['evidence_corrections']), 1)
        replay = self.client.post(f"/trackers/{result['tracker_id']}/correct-evidence", json=body)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), corrected)
        history = self.client.get(f"/trackers/{result['tracker_id']}/history").json()
        self.assertEqual(finding(history[-2]['analysis'], 'battery')['evidence_status'], 'CONFLICTING')
        self.assertEqual(history[-1], corrected)
        with TestClient(create_app(self.root, 'http://127.0.0.1:9')) as restarted:
            self.assertEqual(restarted.get(f"/trackers/{record['tracker_id']}").json(), corrected)

    def test_invalid_correction_does_not_mutate_current_or_history(self):
        profile = self.profile(battery=criterion(90))
        record = self.create(profile, description='Battery health 92%')
        claim = next(row for row in record['claims'] if row['field'] == 'battery_capacity_pct')
        for event, change in [('missing', {'replacement_id': 'missing'}), ('empty', {'reason': '   '})]:
            body = {'event_id': event, 'expected_revision': record['revision'], 'superseded_ids': [claim['claim_id']],
                    'replacement_id': claim['claim_id'], 'reason': 'Correction', **change}
            response = self.client.post(f"/trackers/{record['tracker_id']}/correct-evidence", json=body)
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.get(f"/trackers/{record['tracker_id']}").json(), record)
        self.assertEqual(self.client.get(f"/trackers/{record['tracker_id']}/history").json(), [record])

    def test_persisted_pre_phase2_reply_and_update_event_digests_replay_after_restart(self):
        from inspectbeforebuy_api.tracking import add_reply, apply_update

        initial = self.create(goals={'minimum_battery': 90.0})
        sent = self.send(initial)
        # Persist actual previous-version wire shapes: no listing_facts key existed.
        old_reply = {'event_id': 'previous-version-reply', 'expected_revision': sent['revision'],
                     'request_id': sent['requests'][-1]['request_id'], 'message': 'Battery health 92%',
                     'conversation_id': '', 'images': [], 'context': None, 'associated_image_ids': [],
                     'declined_fields': [], 'action': 'reply'}
        replied = self.app.state.store.update(sent['tracker_id'], old_reply['event_id'], sent['revision'], old_reply,
            lambda record: add_reply(record, old_reply, [], extract(old_reply['message'], 'reply_' + old_reply['event_id'])))
        old_update = {'event_id': 'previous-version-update', 'expected_revision': replied['revision'],
                      'goals': None, 'context': None, 'status': 'sold', 'variant': None, 'asking_price': None,
                      'action': 'update'}
        updated = self.app.state.store.update(replied['tracker_id'], old_update['event_id'], replied['revision'], old_update,
            lambda record: apply_update(record, old_update))
        expected_history = self.app.state.store.history(updated['tracker_id'])
        with TestClient(create_app(self.root, 'http://127.0.0.1:9')) as restarted:
            for route, old_body in (('reply', old_reply), ('update', old_update)):
                body = {key: value for key, value in old_body.items() if key != 'action'}
                response = restarted.post(f"/trackers/{updated['tracker_id']}/{route}", json=body)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), updated)
            self.assertEqual(restarted.get(f"/trackers/{updated['tracker_id']}/history").json(), expected_history)

    def test_price_validation_rejects_nonusd_negative_ambiguous_and_boolean_amounts(self):
        profile = self.profile(budget=criterion(money(40000)))
        invalid = ({'amount_minor': -1, 'currency': 'USD'}, {'amount_minor': 28000, 'currency': 'EUR'},
                   {'amount_minor': True, 'currency': 'USD'}, {'amount_minor': 28000.5, 'currency': 'USD'})
        for value in invalid:
            with self.subTest(value=value):
                body = payload(title='iPhone 13', goals={}, listing_facts=facts(item_price=value),
                               buyer_profile_id=profile['profile_id'], buyer_profile_revision=1)
                response = self.client.post('/trackers', json=body)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.get('/trackers').json(), [])

    def test_no_profile_legacy_claim_policy_remains_unchanged(self):
        record = self.create(description='Battery health 92%', goals={'minimum_battery': 90.0, 'evidence': 'seller_statement'})
        self.assertNotIn('buyer_profile', record)
        self.assertEqual(record['analysis']['findings'][0]['requirement_status'], 'MET')
        self.assertEqual(record['status'], 'REVIEW_READY')


if __name__ == '__main__':
    unittest.main()
