"""Phase 1 contracts and persistence tests, without future matching assertions.

The Phase 0 scenarios are portable evaluation envelopes. Only buyer preferences
are adapted here: an unused target becomes null; evidence and gold labels are
never consumed. Every API test uses a temporary SQLite database.
"""

import copy
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'services/api/src'))

from contracts.buyer_profiles import (
    BuyerProfile,
    BuyerProfileRequirements,
    known_purchase_total,
    normalize_phone_model,
    normalize_storage_gb,
    normalize_usd_money,
)
from inspectbeforebuy_api.main import create_app
from test.agent_helpers import payload

FIXTURES = ROOT / 'test/fixtures/p0_workflow_v1'


def profile_body(name='My phone search'):
    return {
        'name': name,
        'requirements': {
            'model': {'importance': 'required', 'target': 'iPhone 13'},
            'storage': {'importance': 'required', 'target': 128},
            'budget': {'importance': 'required', 'target': {'amount_minor': 40000, 'currency': 'USD'}},
            'battery': {'importance': 'required', 'target': 90},
            'carrier': {'importance': 'required', 'target': 'unlocked'},
            'screen': {'importance': 'preferred', 'target': 'no_visible_crack'},
        },
    }


def fixture_profile(case):
    """Adapt profile inputs only; ignore all future outcomes and evidence."""
    requirements = {
        field: {'importance': 'unused', 'target': None}
        if criterion['importance'] == 'unused' else copy.deepcopy(criterion)
        for field, criterion in case['buyer_preferences'].items()
    }
    return {'name': case['case_id'], 'requirements': requirements}


class BuyerRequirementContractTests(unittest.TestCase):
    def test_exact_phone_variants_normalize_without_collapsing_variants(self):
        cases = {
            ' Apple  iPhone 13  ': 'iPhone 13',
            'IPHONE 13 PRO': 'iPhone 13 Pro',
            'iphone 13 pro max': 'iPhone 13 Pro Max',
            'iphone 13 mini': 'iPhone 13 mini',
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(normalize_phone_model(value), expected)
        self.assertNotEqual(normalize_phone_model('iPhone 13'), normalize_phone_model('iPhone 13 Pro'))

    def test_ambiguous_or_non_phone_model_rejected(self):
        for value in ('', 'iPhone', 'iPhone SE', 'iPhone 13 or iPhone 14', 'Samsung Galaxy', 13, True):
            with self.subTest(value=value), self.assertRaises((ValidationError, ValueError, TypeError)):
                normalize_phone_model(value)

    def test_storage_units_produce_exact_integer_gb(self):
        for value, expected in ((128, 128), ('128 GB', 128), ('256gb', 256), ('1 TB', 1000), ('2tb', 2000)):
            with self.subTest(value=value):
                self.assertEqual(normalize_storage_gb(value), expected)

    def test_invalid_storage_rejected(self):
        for value in (True, 0, -128, 128.0, '', '128', '128 GB or 256 GB', '128 MB', '1.1 GB',
                      '123456789012345678901234567890.1 GB'):
            with self.subTest(value=value), self.assertRaises((ValidationError, ValueError, TypeError)):
                normalize_storage_gb(value)

    def test_long_storage_units_never_silently_round(self):
        digits = '123456789012345678901234567890'
        for text, expected in ((digits + '.0 GB', int(digits)), (digits + ' TB', int(digits) * 1000)):
            with self.subTest(value=text):
                try:
                    actual = normalize_storage_gb(text)
                except ValueError as error:
                    # A documented range rejection is safe; an altered amount is not.
                    self.assertTrue(str(error))
                    continue
                self.assertEqual(actual, expected)

    def test_usd_values_preserve_exact_cents(self):
        for value, cents in ((Decimal('399.99'), 39999), ('399.99', 39999), ('$0.01', 1),
                             ('0', 0), ({'amount_minor': 40000, 'currency': 'USD'}, 40000)):
            with self.subTest(value=value):
                money = normalize_usd_money(value)
                self.assertEqual(money.amount_minor, cents)
                self.assertEqual(money.currency, 'USD')

    def test_long_dollar_strings_and_decimals_never_silently_round_cents(self):
        dollars = '123456789012345678901234567890.99'
        expected = int('12345678901234567890123456789099')
        for value in (dollars, Decimal(dollars)):
            with self.subTest(value=value):
                try:
                    money = normalize_usd_money(value)
                except ValueError as error:
                    # An explicit range rejection must never be replaced by rounding.
                    self.assertTrue(str(error))
                    continue
                self.assertEqual(money.amount_minor, expected)

    def test_ambiguous_non_usd_or_non_integral_cents_rejected(self):
        for value in (True, 400, 399.99, '-1.00', '400.001', Decimal('400.001'), 'NaN', 'Infinity', Decimal('NaN'),
                      {'amount_minor': 1.5, 'currency': 'USD'}, {'amount_minor': True, 'currency': 'USD'},
                      {'amount_minor': -1, 'currency': 'USD'}, {'amount_minor': 100, 'currency': 'EUR'},
                      {'amount_minor': 100, 'currency': 'USD', 'unexpected': True}):
            with self.subTest(value=value), self.assertRaises((ValidationError, ValueError, TypeError)):
                normalize_usd_money(value)

    def test_purchase_total_uses_exact_item_plus_known_shipping_excluding_tax(self):
        item = normalize_usd_money('299.99')
        shipping = normalize_usd_money('15.01')
        total = known_purchase_total(item, shipping)
        self.assertEqual(total.amount_minor, 31500)
        self.assertEqual(total.currency, 'USD')
        self.assertEqual(known_purchase_total(item, normalize_usd_money('0')).amount_minor, 29999)
        self.assertEqual(item.amount_minor, 29999)
        self.assertEqual(shipping.amount_minor, 1501)

    def test_missing_shipping_or_item_price_never_becomes_zero_cost(self):
        known = normalize_usd_money('299.99')
        self.assertIsNone(known_purchase_total(known, None))
        self.assertIsNone(known_purchase_total(None, known))
        self.assertIsNone(known_purchase_total(None, None))

    def test_required_preferred_and_unused_are_distinct(self):
        data = profile_body()['requirements']
        data['battery']['importance'] = 'preferred'
        data['screen'] = {'importance': 'unused', 'target': None}
        model = BuyerProfileRequirements.model_validate(data)
        self.assertEqual(model.model.importance, 'required')
        self.assertEqual(model.battery.importance, 'preferred')
        self.assertEqual(model.screen.importance, 'unused')
        self.assertIsNone(model.screen.target)
        self.assertEqual(model.schema_version, '2.0')
        self.assertEqual(BuyerProfileRequirements.model_validate(model.model_dump()).model_dump(), model.model_dump())

    def test_omitted_fields_mean_unused(self):
        model = BuyerProfileRequirements.model_validate({})
        for field in ('model', 'storage', 'budget', 'battery', 'carrier', 'screen'):
            criterion = getattr(model, field)
            self.assertEqual(criterion.importance, 'unused')
            self.assertIsNone(criterion.target)

    def test_battery_boundaries_and_strict_finite_values(self):
        for value in (0, 100, 90.5):
            with self.subTest(value=value):
                model = BuyerProfileRequirements.model_validate({'battery': {'importance': 'required', 'target': value}})
                self.assertEqual(model.battery.target, value)
        for value in (True, -0.01, 100.01, '90', float('nan'), float('inf')):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                BuyerProfileRequirements.model_validate({'battery': {'importance': 'required', 'target': value}})

    def test_unknown_contract_fields_and_invalid_criteria_rejected(self):
        alterations = (
            {'future_feature': True},
            {'model': {'importance': 'must', 'target': 'iPhone 13'}},
            {'model': {'importance': 'required', 'target': None}},
            {'model': {'target': 'iPhone 13'}},
            {'storage': {'importance': 'preferred', 'target': 128, 'weight': 20}},
            {'carrier': {'importance': 'required', 'target': 'maybe_unlocked'}},
            {'screen': {'importance': 'required', 'target': 'perfect'}},
            {'schema_version': '1.0'},
        )
        for data in alterations:
            with self.subTest(data=data), self.assertRaises(ValidationError):
                BuyerProfileRequirements.model_validate(data)

    def test_unused_criterion_retained_target_is_canonicalized_to_null(self):
        model = BuyerProfileRequirements.model_validate({'model': {'importance': 'unused', 'target': 'iPhone 13'}})
        self.assertEqual(model.model.importance, 'unused')
        self.assertIsNone(model.model.target)

    def test_all_phase0_buyer_inputs_validate_without_consuming_future_labels(self):
        before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in FIXTURES.iterdir() if path.is_file()}
        cases = [json.loads(line) for line in (FIXTURES / 'cases.jsonl').read_text().splitlines()]
        self.assertEqual(len(cases), 36)
        modes = set()
        for case in cases:
            with self.subTest(case_id=case['case_id']):
                profile = BuyerProfileRequirements.model_validate(fixture_profile(case)['requirements'])
                raw_profile = BuyerProfileRequirements.model_validate(case['buyer_preferences'])
                self.assertEqual(raw_profile.model_dump(), profile.model_dump())
                for field, criterion in case['buyer_preferences'].items():
                    modes.add(criterion['importance'])
                    actual = getattr(profile, field)
                    if criterion['importance'] == 'unused':
                        self.assertEqual(actual.importance, 'unused')
                        self.assertIsNone(actual.target)
                    else:
                        self.assertEqual(actual.importance, criterion['importance'])
        self.assertEqual(modes, {'required', 'preferred', 'unused'})
        after = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in FIXTURES.iterdir() if path.is_file()}
        self.assertEqual(before, after)


class BuyerProfileApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='inspectbeforebuy-profile-tests-')
        self.root = Path(self.directory.name)
        self.app = create_app(self.root, 'http://127.0.0.1:9')
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def create_profile(self, body=None):
        response = self.client.post('/buyer-profiles', json=body or profile_body())
        self.assertEqual(response.status_code, 201, response.text)
        result = response.json()
        BuyerProfile.model_validate(result)
        return result

    def update_body(self, record, event='profile-update', **changes):
        body = {'event_id': event, 'expected_revision': record['revision'],
                'name': record['name'], 'requirements': copy.deepcopy(record['requirements'])}
        body.update(changes)
        return body

    def update_profile(self, record, body):
        response = self.client.put(f"/buyer-profiles/{record['profile_id']}", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        BuyerProfile.model_validate(result)
        return result

    def test_create_get_list_normalize_and_share_contract(self):
        body = profile_body('  Travel phone  ')
        body['requirements']['model']['target'] = ' APPLE iphone 13 PRO MAX '
        body['requirements']['storage']['target'] = '1 TB'
        body['requirements']['budget']['target'] = '$399.99'
        record = self.create_profile(body)
        self.assertEqual(record['revision'], 1)
        self.assertEqual(record['name'], 'Travel phone')
        self.assertEqual(record['requirements']['model']['target'], 'iPhone 13 Pro Max')
        self.assertEqual(record['requirements']['storage']['target'], 1000)
        self.assertEqual(record['requirements']['budget']['target']['amount_minor'], 39999)
        self.assertEqual(self.client.get(f"/buyer-profiles/{record['profile_id']}").json(), record)
        self.assertEqual(self.client.get('/buyer-profiles').json(), [record])
        self.assertEqual(self.client.get(f"/buyer-profiles/{record['profile_id']}/history").json(), [record])
        self.assertEqual(self.client.get('/trackers').json(), [])

    def test_empty_profile_and_preferred_only_are_not_default_hard_requirements(self):
        record = self.create_profile({'name': 'No criteria', 'requirements': {}})
        for key in ('model', 'storage', 'budget', 'battery', 'carrier', 'screen'):
            self.assertEqual(record['requirements'][key], {'importance': 'unused', 'target': None})
        record = self.create_profile({'name': 'Preference only', 'requirements': {'battery': {'importance': 'preferred', 'target': 95}}})
        self.assertEqual(record['requirements']['battery']['importance'], 'preferred')
        self.assertEqual(record['requirements']['model'], {'importance': 'unused', 'target': None})

    def test_all_phase0_profiles_roundtrip_without_assessment_or_trackers(self):
        cases = [json.loads(line) for line in (FIXTURES / 'cases.jsonl').read_text().splitlines()]
        for case in cases:
            with self.subTest(case_id=case['case_id']):
                body = fixture_profile(case)
                record = self.create_profile(body)
                expected = BuyerProfileRequirements.model_validate(body['requirements']).model_dump(mode='json')
                self.assertEqual(record['requirements'], expected)
                self.assertEqual(self.client.get(f"/buyer-profiles/{record['profile_id']}").json()['requirements'], expected)
        self.assertEqual(len(self.client.get('/buyer-profiles').json()), 36)
        self.assertEqual(self.client.get('/trackers').json(), [])

    def test_update_preserves_immutable_history_and_creation_time(self):
        initial = self.create_profile()
        body = self.update_body(initial, name='Higher budget')
        body['requirements']['budget']['target']['amount_minor'] = 45000
        updated = self.update_profile(initial, body)
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(updated['created_at'], initial['created_at'])
        self.assertEqual(updated['requirements']['budget']['target']['amount_minor'], 45000)
        history = self.client.get(f"/buyer-profiles/{initial['profile_id']}/history").json()
        self.assertEqual(history, [initial, updated])
        self.assertEqual(history[0]['requirements']['budget']['target']['amount_minor'], 40000)

    def test_put_replaces_all_criteria_and_clears_omitted_requirements(self):
        initial = self.create_profile()
        body = self.update_body(initial, requirements={'battery': {'importance': 'preferred', 'target': 95}})
        updated = self.update_profile(initial, body)
        self.assertEqual(updated['requirements']['battery'], {'importance': 'preferred', 'target': 95.0})
        for field in ('model', 'storage', 'budget', 'carrier', 'screen'):
            self.assertEqual(updated['requirements'][field], {'importance': 'unused', 'target': None})
        self.assertEqual(self.client.get(f"/buyer-profiles/{initial['profile_id']}/history").json()[0], initial)

    def test_exact_event_replay_is_idempotent_but_reuse_with_new_content_conflicts(self):
        initial = self.create_profile()
        body = self.update_body(initial, name='Revised')
        updated = self.update_profile(initial, body)
        again = self.update_profile(initial, body)
        self.assertEqual(again, updated)
        changed = copy.deepcopy(body)
        changed['name'] = 'Different payload'
        response = self.client.put(f"/buyer-profiles/{initial['profile_id']}", json=changed)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(len(self.client.get(f"/buyer-profiles/{initial['profile_id']}/history").json()), 2)

    def test_replay_after_later_event_returns_original_result_without_rewinding_current(self):
        initial = self.create_profile()
        first = self.update_body(initial, event='first', name='First')
        second_record = self.update_profile(initial, first)
        second = self.update_body(second_record, event='second', name='Second')
        latest = self.update_profile(second_record, second)
        replay = self.update_profile(initial, first)
        self.assertEqual(replay, second_record)
        self.assertEqual(replay['revision'], 2)
        self.assertEqual(self.client.get(f"/buyer-profiles/{initial['profile_id']}").json(), latest)
        self.assertEqual(len(self.client.get(f"/buyer-profiles/{initial['profile_id']}/history").json()), 3)

    def test_historical_revision_endpoint_returns_exact_snapshot(self):
        initial = self.create_profile()
        updated = self.update_profile(initial, self.update_body(initial, name='Latest'))
        base = f"/buyer-profiles/{initial['profile_id']}/revisions"
        self.assertEqual(self.client.get(base + '/1').json(), initial)
        self.assertEqual(self.client.get(base + '/2').json(), updated)
        self.assertEqual(self.client.get(base + '/99').status_code, 404)

    def test_stale_update_cannot_overwrite_current(self):
        initial = self.create_profile()
        updated = self.update_profile(initial, self.update_body(initial, event='first', name='First'))
        response = self.client.put(f"/buyer-profiles/{initial['profile_id']}", json=self.update_body(initial, event='stale', name='Stale'))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.client.get(f"/buyer-profiles/{initial['profile_id']}").json(), updated)

    def test_concurrent_same_revision_has_one_winner(self):
        initial = self.create_profile()
        url = f"/buyer-profiles/{initial['profile_id']}"
        bodies = [self.update_body(initial, event=f'race-{i}', name=f'Race {i}') for i in range(2)]

        def send(body):
            with TestClient(create_app(self.root, 'http://127.0.0.1:9')) as client:
                return client.put(url, json=body).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(send, bodies))
        self.assertEqual(sorted(statuses), [200, 409])
        self.assertEqual(self.client.get(url).json()['revision'], 2)
        self.assertEqual(len(self.client.get(url + '/history').json()), 2)

    def test_same_event_id_is_scoped_to_each_profile(self):
        a = self.create_profile(profile_body('A'))
        b = self.create_profile(profile_body('B'))
        self.update_profile(a, self.update_body(a, event='shared-event', name='A revised'))
        self.update_profile(b, self.update_body(b, event='shared-event', name='B revised'))
        self.assertNotEqual(a['profile_id'], b['profile_id'])

    def test_unknown_ids_return_404_without_creating_rows(self):
        for path in ('/buyer-profiles/missing', '/buyer-profiles/missing/history'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
        body = {'event_id': 'missing', 'expected_revision': 1, **profile_body()}
        self.assertEqual(self.client.put('/buyer-profiles/missing', json=body).status_code, 404)
        self.assertEqual(self.client.get('/buyer-profiles').json(), [])

    def test_invalid_inputs_never_persist_partial_records(self):
        bodies = [
            {**profile_body(), 'name': '   '},
            {**profile_body(), 'name': 'x' * 101},
            {**profile_body(), 'unknown': 'field'},
            {'name': 'Invalid battery', 'requirements': {'battery': {'importance': 'required', 'target': True}}},
            {'name': 'Invalid money', 'requirements': {'budget': {'importance': 'required', 'target': 399.99}}},
            {'name': 'Invalid mode', 'requirements': {'model': {'importance': 'optional', 'target': 'iPhone 13'}}},
        ]
        for body in bodies:
            with self.subTest(body=body):
                response = self.client.post('/buyer-profiles', json=body)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.get('/buyer-profiles').json(), [])

    def test_invalid_update_keeps_current_and_history(self):
        initial = self.create_profile()
        bodies = [self.update_body(initial, event='missing-revision'), self.update_body(initial, event='bad-revision'),
                  self.update_body(initial, event=''), self.update_body(initial, event='bad-requirements')]
        del bodies[0]['expected_revision']
        bodies[1]['expected_revision'] = True
        bodies[3]['requirements']['battery']['target'] = 101
        for body in bodies:
            with self.subTest(body=body):
                response = self.client.put(f"/buyer-profiles/{initial['profile_id']}", json=body)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.client.get(f"/buyer-profiles/{initial['profile_id']}").json(), initial)
        self.assertEqual(self.client.get(f"/buyer-profiles/{initial['profile_id']}/history").json(), [initial])

    def test_profiles_and_revisions_persist_after_restart(self):
        initial = self.create_profile()
        updated = self.update_profile(initial, self.update_body(initial, name='Persisted'))
        with TestClient(create_app(self.root, 'http://127.0.0.1:9')) as restarted:
            self.assertEqual(restarted.get(f"/buyer-profiles/{initial['profile_id']}").json(), updated)
            self.assertEqual(restarted.get(f"/buyer-profiles/{initial['profile_id']}/history").json(), [initial, updated])

    def test_existing_tracker_goals_remain_explicit_and_unchanged(self):
        with patch('inspectbeforebuy_api.main.add_guidance', side_effect=lambda record, _: record):
            response = self.client.post('/trackers', json=payload('Battery health 92%', goals={'minimum_battery': 90.0, 'evidence': 'seller_statement'}))
        self.assertEqual(response.status_code, 201, response.text)
        tracker = response.json()
        old_goals = copy.deepcopy(tracker['goals'])
        initial = self.create_profile()
        self.update_profile(initial, self.update_body(initial, name='Unrelated profile change'))
        current = self.client.get(f"/trackers/{tracker['tracker_id']}").json()
        self.assertEqual(current, tracker)
        self.assertEqual(current['goals'], old_goals)
        self.assertEqual(current['revision'], 1)

    def create_tracker(self, **changes):
        with patch('inspectbeforebuy_api.main.add_guidance', side_effect=lambda record, _: record):
            response = self.client.post('/trackers', json=payload('Battery health 92%',
                goals={'minimum_battery': 90.0, 'evidence': 'seller_statement'}, **changes))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def link_body(self, tracker, profile, event='link-profile'):
        return {'event_id': event, 'expected_revision': tracker['revision'],
                'profile_id': profile['profile_id'], 'profile_revision': profile['revision']}

    def test_attach_profile_reassesses_without_changing_goals_or_snapshot(self):
        tracker = self.create_tracker()
        profile = self.create_profile()
        body = self.link_body(tracker, profile)
        response = self.client.post(f"/trackers/{tracker['tracker_id']}/buyer-profile", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        linked = response.json()
        self.assertEqual(linked['revision'], tracker['revision'] + 1)
        self.assertEqual(linked['buyer_profile'], {'profile': profile, 'applied_to_assessment': True})
        for field in ('goals', 'snapshot', 'claims', 'observations'):
            self.assertEqual(linked[field], tracker[field])
        self.assertEqual(linked['analysis']['schema_version'], '2.0')
        self.assertNotEqual(linked['analysis'], tracker['analysis'])
        self.assertEqual(self.client.post(f"/trackers/{tracker['tracker_id']}/buyer-profile", json=body).json(), linked)
        history = self.client.get(f"/trackers/{tracker['tracker_id']}/history").json()
        self.assertEqual(history[0], tracker)
        self.assertEqual(history[1], linked)

    def test_new_tracker_can_pin_an_old_profile_revision(self):
        initial = self.create_profile()
        updated = self.update_profile(initial, self.update_body(initial, name='Current profile'))
        tracker = self.create_tracker(buyer_profile_id=initial['profile_id'], buyer_profile_revision=initial['revision'])
        self.assertEqual(tracker['buyer_profile']['profile'], initial)
        self.assertTrue(tracker['buyer_profile']['applied_to_assessment'])
        self.assertEqual(self.client.get(f"/buyer-profiles/{initial['profile_id']}").json(), updated)
        self.assertNotIn('buyer_profile_id', tracker['snapshot'])
        self.assertNotIn('buyer_profile_revision', tracker['snapshot'])

    def test_profile_changes_never_retroactively_change_tracker_snapshot(self):
        initial = self.create_profile()
        tracker = self.create_tracker(buyer_profile_id=initial['profile_id'], buyer_profile_revision=1)
        updated = self.update_profile(initial, self.update_body(initial, name='Later changes'))
        self.assertEqual(updated['revision'], 2)
        current = self.client.get(f"/trackers/{tracker['tracker_id']}").json()
        self.assertEqual(current, tracker)
        self.assertEqual(current['buyer_profile']['profile'], initial)
        self.assertEqual(len(self.client.get(f"/trackers/{tracker['tracker_id']}/history").json()), 1)

    def test_detach_profile_preserves_previous_link_in_tracker_history(self):
        profile = self.create_profile()
        tracker = self.create_tracker(buyer_profile_id=profile['profile_id'], buyer_profile_revision=1)
        response = self.client.post(f"/trackers/{tracker['tracker_id']}/buyer-profile", json={
            'event_id': 'detach', 'expected_revision': 1, 'profile_id': None, 'profile_revision': None})
        self.assertEqual(response.status_code, 200, response.text)
        detached = response.json()
        self.assertNotIn('buyer_profile', detached)
        self.assertEqual(detached['goals'], tracker['goals'])
        history = self.client.get(f"/trackers/{tracker['tracker_id']}/history").json()
        self.assertEqual(history[0]['buyer_profile']['profile'], profile)
        self.assertNotIn('buyer_profile', history[1])

    def test_invalid_or_missing_profile_links_do_not_mutate_tracker(self):
        profile = self.create_profile()
        tracker = self.create_tracker()
        bodies = [
            (self.link_body(tracker, {**profile, 'profile_id': 'missing'}), 404),
            (self.link_body(tracker, {**profile, 'revision': 99}), 404),
            ({**self.link_body(tracker, profile), 'profile_revision': None}, 422),
            ({**self.link_body(tracker, profile), 'profile_id': None}, 422),
            ({**self.link_body(tracker, profile), 'expected_revision': 99}, 409),
            ({'event_id': 'missing-pair', 'expected_revision': tracker['revision']}, 422),
            ({'event_id': 'missing-id', 'expected_revision': tracker['revision'], 'profile_revision': None}, 422),
            ({'event_id': 'missing-revision', 'expected_revision': tracker['revision'], 'profile_id': None}, 422),
        ]
        url = f"/trackers/{tracker['tracker_id']}/buyer-profile"
        for body, expected in bodies:
            with self.subTest(body=body):
                response = self.client.post(url, json=body)
                self.assertEqual(response.status_code, expected, response.text)
        self.assertEqual(self.client.get(f"/trackers/{tracker['tracker_id']}").json(), tracker)
        self.assertEqual(self.client.get(f"/trackers/{tracker['tracker_id']}/history").json(), [tracker])

    def test_incomplete_profile_pair_is_rejected_during_tracker_creation(self):
        profile = self.create_profile()
        bodies = (
            {'buyer_profile_id': profile['profile_id']},
            {'buyer_profile_revision': 1},
            {'buyer_profile_id': profile['profile_id'], 'buyer_profile_revision': 99},
        )
        for extras in bodies:
            with self.subTest(extras=extras):
                response = self.client.post('/trackers', json=payload(**extras))
                self.assertIn(response.status_code, (404, 422), response.text)
        self.assertEqual(self.client.get('/trackers').json(), [])

    def test_null_profile_pair_preserves_original_tracker_snapshot_hash(self):
        plain = self.create_tracker()
        explicit_null = self.create_tracker(buyer_profile_id=None, buyer_profile_revision=None)
        self.assertEqual(plain['snapshot'], explicit_null['snapshot'])
        self.assertEqual(plain['snapshot_sha256'], explicit_null['snapshot_sha256'])
        self.assertNotIn('buyer_profile', plain)
        self.assertNotIn('buyer_profile', explicit_null)

    def test_link_event_reuse_and_stale_actions_are_rejected(self):
        profile = self.create_profile()
        tracker = self.create_tracker()
        body = self.link_body(tracker, profile)
        url = f"/trackers/{tracker['tracker_id']}/buyer-profile"
        response = self.client.post(url, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        linked = response.json()
        changed = {**body, 'profile_id': None, 'profile_revision': None}
        self.assertEqual(self.client.post(url, json=changed).status_code, 409)
        stale = {**changed, 'event_id': 'stale-link'}
        self.assertEqual(self.client.post(url, json=stale).status_code, 409)
        self.assertEqual(self.client.get(f"/trackers/{tracker['tracker_id']}").json(), linked)


class BuyerProfileLegacyMigrationTests(unittest.TestCase):
    def test_additive_sqlite_migration_preserves_legacy_payload_bytes(self):
        with tempfile.TemporaryDirectory(prefix='inspectbeforebuy-legacy-profile-') as directory:
            root = Path(directory)
            path = root / 'tracking.sqlite3'
            legacy = {'tracker_id': 'trk_legacy', 'revision': 1, 'timeline': [], 'goals': {'minimum_battery': 90.0},
                      'snapshot': {'title': 'Teammate snapshot', 'description': 'Battery health 92%'},
                      'status': 'REVIEW_READY', 'historical_unknown_field': {'preserve': True}}
            # Keep noncanonical whitespace to prove the migration does not rewrite JSON.
            raw = json.dumps(legacy, indent=3)
            digest = 'legacy-event-digest'
            with sqlite3.connect(path) as db:
                db.executescript('CREATE TABLE trackers(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL); '
                                 'CREATE TABLE revisions(id TEXT, revision INTEGER, payload TEXT NOT NULL, PRIMARY KEY(id,revision)); '
                                 'CREATE TABLE events(id TEXT, event_id TEXT, digest TEXT NOT NULL, PRIMARY KEY(id,event_id));')
                db.execute('INSERT INTO trackers VALUES(?,?,?)', ('trk_legacy', 1, raw))
                db.execute('INSERT INTO revisions VALUES(?,?,?)', ('trk_legacy', 1, raw))
                db.execute('INSERT INTO events VALUES(?,?,?)', ('trk_legacy', 'old-event', digest))
            with TestClient(create_app(root, 'http://127.0.0.1:9')) as client:
                self.assertEqual(client.get('/trackers/trk_legacy').json(), legacy)
                self.assertEqual(client.get('/trackers/trk_legacy/history').json(), [legacy])
                response = client.post('/buyer-profiles', json=profile_body())
                self.assertEqual(response.status_code, 201, response.text)
                record = response.json()
                update = {'event_id': 'new-profile-event', 'expected_revision': 1,
                          'name': 'Updated profile', 'requirements': record['requirements']}
                self.assertEqual(client.put(f"/buyer-profiles/{record['profile_id']}", json=update).status_code, 200)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT id,revision,payload FROM trackers').fetchall(), [('trk_legacy', 1, raw)])
                self.assertEqual(db.execute('SELECT id,revision,payload FROM revisions').fetchall(), [('trk_legacy', 1, raw)])
                self.assertEqual(db.execute('SELECT id,event_id,digest FROM events').fetchall(), [('trk_legacy', 'old-event', digest)])
            with TestClient(create_app(root, 'http://127.0.0.1:9')) as restarted:
                self.assertEqual(restarted.get('/trackers/trk_legacy').json(), legacy)
                self.assertEqual(restarted.get('/buyer-profiles').json()[0]['revision'], 2)


if __name__ == '__main__':
    unittest.main()
