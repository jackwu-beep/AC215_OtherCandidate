"""Synthetic Browse responses; no credentials, live sellers or LLM calls."""

import copy
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/api/src'))
from inspectbeforebuy_api.ebay import EbayClient, EbayError, EbaySettings, content_hash, normalize_item, parse_listing_url, safe_image_url
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.tracking_store import Store
from test.test_buyer_profiles import profile_body

FIXTURES = ROOT / 'test/fixtures/ebay_v1'
URL = 'https://www.ebay.com/itm/123456789012'


def listing():
    return json.loads((FIXTURES / 'listing.json').read_text())


class FakeBrowse:
    """Only the exact official endpoints and fixture image hosts are accepted."""
    def __init__(self):
        self.item = listing()
        self.group = json.loads((FIXTURES / 'group.json').read_text())
        self.requests = []
        self.status = None
        self.auth_status = None
        self.error = None
        self.image_data = None

    def __call__(self, request):
        self.requests.append(request)
        if request.url.host == 'i.ebayimg.com':
            assert 'authorization' not in request.headers
            asset = ('battery_92.png' if request.url.path.endswith('.png') else 'screen_intact.jpeg')
            data = self.image_data if self.image_data is not None else (ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets' / asset).read_bytes()
            return httpx.Response(200, content=data)
        assert request.url.host in ('api.ebay.com', 'api.sandbox.ebay.com')
        if request.url.path == '/identity/v1/oauth2/token':
            if self.auth_status:
                return httpx.Response(self.auth_status, json={'secret': 'MUST_NOT_BE_RETURNED'})
            return httpx.Response(200, json={'access_token': 'synthetic-token', 'expires_in': 7200})
        if self.error:
            raise self.error
        if self.status:
            return httpx.Response(self.status, headers={'Retry-After': '30'}, json={'secret': 'MUST_NOT_BE_RETURNED'})
        if request.url.path.endswith('/get_item_by_legacy_id'):
            variant = request.url.params.get('legacy_variation_id')
            item = next((i for i in self.group['items'] if i['itemId'].endswith('|' + variant)), None) if variant else self.item
            return httpx.Response(200, json=item or self.item)
        if request.url.path.endswith('/get_items_by_item_group'):
            return httpx.Response(200, json=self.group)
        raise AssertionError('Unexpected endpoint')


def connector(fake, environment='production'):
    return EbayClient(EbaySettings('synthetic-client', 'synthetic-secret', environment), httpx.MockTransport(fake))


class EbayNormalizationTests(unittest.TestCase):
    def test_urls_are_canonicalized_without_tracking_parameters(self):
        for url in (URL, URL+'?tracking=abc#fragment', 'https://ebay.com/itm/phone/123456789012'):
            self.assertEqual(parse_listing_url(url), ('123456789012', None, URL))
        self.assertEqual(parse_listing_url(URL+'?var=987654321001&tracking=abc')[1], '987654321001')

    def test_invalid_urls_never_become_arbitrary_network_requests(self):
        for url in ('http://www.ebay.com/itm/123456789012', URL.replace('www.ebay.com', 'www.ebay.com.evil.test'),
                    URL.replace('www.ebay.com', 'localhost'), URL.replace('www.ebay.com', 'user@www.ebay.com'),
                    URL.replace('www.ebay.com', 'www.ebay.com:8443'), URL+'?var=bad', URL+'?var=987654321001&var=987654321002',
                    'https://ebay.us/short', 'https://www.ebay.com/sch/iphone', 'not a url'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                parse_listing_url(url)

    def test_usd_and_normalized_identity_keep_raw_source_pointers(self):
        item = normalize_item(listing())
        facts = item['listing_facts']
        self.assertEqual(facts['model'], 'iPhone 13')
        self.assertEqual(facts['storage_gb'], 128)
        self.assertEqual(facts['item_price']['amount_minor'], 34999)
        self.assertEqual(facts['shipping_price']['amount_minor'], 1000)
        self.assertEqual(item['fact_sources']['storage_gb'], ['/localizedAspects/1/value'])
        self.assertIn('Battery health 92%', item['description'])
        self.assertNotIn('12%', item['description'])
        self.assertIn('Battery Health: 92%', item['description'])

    def test_uncertain_or_destination_dependent_shipping_is_not_free(self):
        cases = ([], [{'shippingCostType': 'CALCULATED', 'shippingCost': {'value': '10.00', 'currency': 'USD'}}],
            [{'shippingCostType': 'FIXED'}], [{'shippingCostType': 'FIXED', 'shippingCost': {'value': '10.00', 'currency': 'EUR'}}],
            [{'shippingCostType': 'FIXED', 'shippingCost': {'value': '10.00', 'currency': 'USD'}},
             {'shippingCostType': 'FIXED', 'shippingCost': {'value': '15.00', 'currency': 'USD'}}])
        for shipping in cases:
            raw = listing(); raw['shippingOptions'] = shipping
            self.assertIsNone(normalize_item(raw)['listing_facts']['shipping_price'])

    def test_bad_money_and_auction_do_not_establish_purchase_total(self):
        for price in ({'value': '12.345', 'currency': 'USD'}, {'value': 12.34, 'currency': 'USD'},
                      {'value': '-2.00', 'currency': 'USD'}, {'value': '300.00', 'currency': 'EUR'},
                      {'value': '300.00', 'currency': 'USD', 'convertedFromCurrency':'EUR'}, None):
            raw = listing(); raw['price'] = price
            self.assertIsNone(normalize_item(raw)['listing_facts']['item_price'])
        raw = listing(); raw['buyingOptions'] = ['AUCTION']; raw.pop('price')
        self.assertEqual(normalize_item(raw)['listing_facts']['sale_type'], 'auction')
        self.assertIsNone(normalize_item(raw)['listing_facts']['item_price'])
        raw['buyingOptions'] = ['AUCTION', 'FIXED_PRICE']
        self.assertEqual(normalize_item(raw)['listing_facts']['sale_type'], 'auction')

    def test_ambiguous_aspects_do_not_pick_a_model_or_storage(self):
        raw = listing(); raw['localizedAspects'] = [{'name': 'Model', 'value': 'iPhone 13 or iPhone 14'},
            {'name': 'Storage Capacity', 'value': '128 GB'}, {'name': 'Storage Capacity', 'value': '256 GB'}]
        facts = normalize_item(raw)['listing_facts']
        self.assertIsNone(facts['model']); self.assertIsNone(facts['storage_gb'])

    def test_image_hosts_are_limited_and_gallery_is_deduplicated(self):
        for value in ('http://i.ebayimg.com/image', 'https://i.ebayimg.com.evil.test/image',
                      'https://127.0.0.1/image', 'https://user@i.ebayimg.com/image'):
            self.assertFalse(safe_image_url(value))
        raw = listing(); raw['additionalImages'] += [raw['image'], {'imageUrl': 'https://localhost/private'}]
        self.assertEqual(len(normalize_item(raw)['gallery']), 2)


class EbayApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fake = FakeBrowse(); self.ebay = connector(self.fake)
        self.app = create_app(self.temp.name, 'http://127.0.0.1:9', 'http://127.0.0.1:9', self.ebay)
        self.store = self.app.state.store
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close(); self.temp.cleanup()

    def preview(self, url=URL):
        response = self.client.post('/ebay/previews', json={'url': url})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def confirm(self, preview, **changes):
        return self.client.post('/ebay/imports', json={'preview_id': preview['preview_id'],
            'confirmation': True, 'goals': {'minimum_battery': 90.0},
            'context': {'inventory': 'single', 'access': 'available', 'power': 'available'}, **changes})

    def test_preview_is_read_only_and_source_survives_import_and_restart(self):
        preview = self.preview()
        self.assertEqual(self.store.list(), [])
        self.assertNotIn('raw', preview)
        response = self.confirm(preview)
        self.assertEqual(response.status_code, 201, response.text)
        record = response.json()['tracker']
        self.assertFalse(record['use_llm']); self.assertFalse(record['is_simulated'])
        self.assertEqual(record['observations'], [])
        self.assertEqual(record['analysis']['findings'][0]['requirement_status'], 'UNKNOWN')
        self.assertEqual(record['claims'][0]['value'], 92.0)
        source = self.client.get('/trackers/' + record['tracker_id'] + '/ebay-source').json()
        self.assertEqual(source['raw'][0]['payload'], self.fake.item)
        self.assertEqual(content_hash(source['raw']), record['ebay_source']['sha256'])
        reopened = Store(self.temp.name)
        self.assertEqual(reopened.get(record['tracker_id']), record)
        self.assertEqual(reopened.ebay_preview(preview['preview_id']), source)

    def test_duplicate_import_and_new_preview_preserve_history_and_preferences(self):
        preview = self.preview(); record = self.confirm(preview).json()['tracker']
        path = '/trackers/' + record['tracker_id']
        req = record['requests'][-1]
        sent = self.client.post(path+'/sent', json={'event_id':'sent','expected_revision':1,
            'request_id':req['request_id'],'mode':'manual','confirmation':True}).json()
        again = self.confirm(self.preview(), goals={'minimum_battery': 95.0})
        self.assertEqual(again.status_code, 200)
        self.assertFalse(again.json()['created'])
        self.assertEqual(again.json()['tracker'], sent)
        self.assertEqual(len(self.store.list()), 1)
        self.assertEqual(len(self.store.history(record['tracker_id'])), 2)

    def test_confirmation_and_selection_are_strict(self):
        preview = self.preview()
        for value in (False, 'true', 1, None):
            self.assertEqual(self.confirm(preview, confirmation=value).status_code, 422)
        for extra in ({'is_simulated':True}, {'use_llm':True}, {'listing_facts':{'storage_gb':256}}):
            self.assertEqual(self.confirm(preview, **extra).status_code, 422)
        self.assertEqual(self.confirm(preview, images=[{'image_index':0},{'image_index':0}]).status_code, 422)
        self.assertEqual(self.confirm(preview, images=[{'image_index':2}]).status_code, 422)
        self.assertEqual(self.confirm(preview, buyer_profile_id='missing').status_code, 422)
        self.assertEqual(self.store.list(), [])

    def test_group_needs_selected_variant_preview(self):
        self.fake.item = self.fake.group['items'][0]
        group = self.preview()
        self.assertTrue(group['requires_variant_selection'])
        self.assertEqual(len(group['items']), 2)
        self.assertEqual(self.confirm(group).status_code, 422)
        selected = self.preview(URL+'?var=987654321002')
        self.assertFalse(selected['requires_variant_selection'])
        record = self.confirm(selected).json()['tracker']
        self.assertEqual(record['snapshot']['listing_facts']['storage_gb'], 256)
        self.assertEqual(record['ebay_source']['item_id'], 'v1|123456789012|987654321002')

    def test_mismatched_variant_or_item_is_rejected(self):
        for bad in ('v1|999999999999|0', 'bad id'):
            self.fake.item['itemId'] = bad
            response = self.client.post('/ebay/previews', json={'url':URL})
            self.assertEqual(response.status_code, 502)
        self.fake.item = listing()
        self.assertEqual(self.client.post('/ebay/previews', json={'url':URL+'?var=987654321003'}).status_code, 502)

    def test_source_errors_are_sanitized_and_do_not_create_records(self):
        for status, expected in ((401,401),(403,403),(404,404),(410,404),(429,429),(500,502),(400,422)):
            self.fake.status = status
            response = self.client.post('/ebay/previews', json={'url':URL})
            self.assertEqual(response.status_code, expected, response.text)
            self.assertNotIn('MUST_NOT_BE_RETURNED', response.text)
            self.assertNotIn('synthetic-secret', response.text)
            if status == 429: self.assertEqual(response.headers['Retry-After'], '30')
            self.assertEqual(self.store.list(), [])
        self.fake.status = None
        self.fake.error = httpx.ReadTimeout('secret request details')
        response = self.client.post('/ebay/previews', json={'url':URL})
        self.assertEqual(response.status_code, 504)
        self.assertNotIn('secret request', response.text)

    def test_disabled_credentials_do_not_break_manual_workflow(self):
        self.ebay.settings = EbaySettings()
        response = self.client.post('/ebay/previews', json={'url':URL})
        self.assertEqual(response.status_code, 503)
        from test.agent_helpers import payload
        self.assertEqual(self.client.post('/trackers', json=payload()).status_code, 201)
        self.assertEqual(self.client.get('/health').status_code, 200)

    def test_token_is_cached_and_not_disclosed_in_preview(self):
        one = self.preview(); self.preview()
        self.assertEqual(sum(r.url.path.endswith('/token') for r in self.fake.requests), 1)
        self.assertNotIn('synthetic-token', json.dumps(one))
        self.assertNotIn('synthetic-client', repr(self.ebay.settings))

    def test_profile_assessment_uses_typed_facts_but_not_battery_claim_as_proof(self):
        profile = self.client.post('/buyer-profiles', json=profile_body()).json()
        response = self.confirm(self.preview(), buyer_profile_id=profile['profile_id'], buyer_profile_revision=1)
        self.assertEqual(response.status_code, 201, response.text)
        record = response.json()['tracker']; result = {f['field']:f for f in record['analysis']['findings']}
        for field in ('model','storage_gb','asking_price_plus_shipping'):
            self.assertEqual(result[field]['requirement_status'], 'MET')
        for field in ('battery_capacity_pct','carrier_lock','visible_crack'):
            self.assertEqual(result[field]['requirement_status'], 'UNKNOWN')
        self.assertEqual(record['buyer_profile']['profile']['revision'], 1)

    def test_images_use_existing_ocr_and_explicit_association_rules(self):
        preview = self.preview()
        record = self.confirm(preview, images=[{'image_index':0,'view':'battery_settings'}]).json()['tracker']
        self.assertEqual(record['observations'][0]['value'], 92.0)
        self.assertEqual(record['analysis']['findings'][0]['requirement_status'], 'UNKNOWN')
        path = '/trackers/' + record['tracker_id']; request = record['requests'][-1]
        sent = self.client.post(path+'/sent', json={'event_id':'send','expected_revision':1,
            'request_id':request['request_id'],'mode':'manual','confirmation':True}).json()
        reply = self.client.post(path+'/reply', json={'event_id':'reply','expected_revision':sent['revision'],
            'request_id':request['request_id'],'message':'That screenshot shows the offered unit.',
            'associated_image_ids':[record['images'][0]['image_id']]}).json()
        self.assertEqual(reply['analysis']['findings'][0]['requirement_status'], 'MET')
        self.assertEqual(reply['last_change']['before'][0]['requirement_status'], 'UNKNOWN')
        self.assertEqual(reply['last_change']['after'][0]['requirement_status'], 'MET')
        self.assertEqual(reply['snapshot_sha256'], record['snapshot_sha256'])

    def test_invalid_image_does_not_commit_partial_tracker(self):
        self.fake.image_data = b'invalid image bytes'
        response = self.confirm(self.preview(), images=[{'image_index':0}])
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.store.list(), [])

    def test_expired_preview_needs_refetch(self):
        preview = self.preview()
        stored = self.store.ebay_preview(preview['preview_id'])
        stored['fetched_at'] = (datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
        with self.store.connect() as db:
            db.execute('UPDATE ebay_previews SET payload=? WHERE id=?', (json.dumps(stored), preview['preview_id']))
        self.assertEqual(self.confirm(preview).status_code, 422)
        self.assertEqual(self.store.list(), [])

    def test_ended_and_out_of_stock_listings_cannot_be_added(self):
        for changes in ({'itemEndDate':'2020-01-01T00:00:00Z'},
                        {'estimatedAvailabilities':[{'estimatedAvailabilityStatus':'OUT_OF_STOCK'}]}):
            self.fake.item = {**listing(), **changes}
            preview = self.preview()
            self.assertTrue(preview['items'][0]['unavailable_reason'])
            self.assertEqual(self.confirm(preview).status_code, 422)
            self.assertEqual(self.store.list(), [])

    def test_concurrent_imports_commit_only_one_tracker(self):
        preview = self.preview()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.confirm(preview), range(4)))
        self.assertEqual(sorted(r.status_code for r in results), [200,200,200,201])
        self.assertEqual(len({r.json()['tracker']['tracker_id'] for r in results}), 1)
        self.assertEqual(len(self.store.list()), 1)

    def test_import_transaction_rolls_back_history_if_link_fails(self):
        preview = self.preview()
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_import BEFORE INSERT ON ebay_imports BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.confirm(preview)
        with self.store.connect() as db:
            for table in ('trackers','revisions','ebay_imports'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
