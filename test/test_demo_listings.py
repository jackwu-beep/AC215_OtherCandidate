"""Bundled demo inputs and atomic, confirmed demo removal regressions."""

import base64
import copy
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/api/src'))
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.tracking_store import Store, DemoRemovalForbidden
from test.agent_helpers import payload

ASSETS = ROOT / 'services/app/src/inspectbeforebuy_app/demo_assets'


def sample_payload(sample):
    body = copy.deepcopy(sample['listing'])
    body['listing_id'] = 'test-demo-' + sample['id']
    for image in body['images']:
        image['data_base64'] = base64.b64encode((ASSETS / image.pop('file')).read_bytes()).decode()
    return body


class DemoListingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.directory.name), 'http://127.0.0.1:9', 'http://127.0.0.1:9')
        self.client = TestClient(self.app)
        self.store = self.app.state.store

    def tearDown(self):
        self.client.close()
        self.directory.cleanup()

    def create(self, body=None):
        response = self.client.post('/trackers', json=body or payload())
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def remove(self, record, **changes):
        return self.client.request('DELETE', '/trackers/' + record['tracker_id'], json={
            'expected_revision': record['revision'], 'confirmation': True, **changes})

    def test_all_bundled_inputs_and_battery_results(self):
        catalog = json.loads((ASSETS / 'listings.json').read_text())
        self.assertEqual(len(catalog), 10)
        self.assertEqual(len({s['id'] for s in catalog}), 10)
        expected = {'battery-pass': 'MET', 'battery-fail': 'UNMET', 'battery-unreadable': 'UNKNOWN'}
        for sample in catalog:
            with self.subTest(sample=sample['id']):
                body = sample_payload(sample)
                if sample.get('buyer_requirements'):
                    profile = self.client.post('/buyer-profiles', json={'name': sample['label'],
                        'requirements': sample['buyer_requirements']}).json()
                    body.update(buyer_profile_id=profile['profile_id'], buyer_profile_revision=profile['revision'])
                self.assertIs(body['is_simulated'], True)
                self.assertIs(body['use_llm'], False)
                record = self.create(body)
                self.assertTrue(record['is_simulated'])
                if sample['id'] in expected:
                    finding = next(f for f in record['analysis']['findings'] if f['field'] == 'battery_capacity_pct')
                    self.assertEqual(finding['requirement_status'], expected[sample['id']])
                if sample['id'].startswith('screen-'):
                    finding = next(f for f in record['analysis']['findings'] if f['field'] == 'visible_crack')
                    self.assertEqual(finding['requirement_status'], 'UNKNOWN')
                if sample['id'] == 'profile-battery-discrepancy':
                    finding = record['analysis']['findings'][0]
                    self.assertEqual(finding['requirement_status'], 'MET')
                    self.assertEqual(finding['evidence_status'], 'CONFLICTING')
                    self.assertFalse(record['analysis']['selected'])
                elif sample['id'] == 'profile-battery-disclosure':
                    self.assertEqual(record['status'], 'DECLARED_UNSUITABLE')
                    self.assertTrue(record['analysis']['findings'][0]['declared_failure'])
                elif sample['id'] == 'profile-sealed-identity':
                    self.assertTrue(record['analysis']['selected'])
                    self.assertTrue(all(g['requested_artifact'] is None for g in record['analysis']['selected']))

    def test_seller_reply_branches_use_real_workflow_and_keep_intermediate_findings(self):
        starter = next(s for s in json.loads((ASSETS / 'listings.json').read_text()) if s['id'] == 'battery-workflow')
        examples = json.loads((ASSETS / 'replies.json').read_text())
        self.assertEqual(len(examples), 10)
        self.assertEqual(len({r['id'] for r in examples}), 10)
        expected = {'battery-pass': 'MET', 'battery-fail': 'UNMET', 'battery-and-screen': 'MET'}
        for example in examples:
            with self.subTest(reply=example['id']):
                body = sample_payload(starter)
                body['goals']['no_cracks'] = 'visible_crack' in example['fields']
                body['goals']['minimum_battery'] = 90.0 if 'battery_capacity_pct' in example['fields'] else None
                record = self.create(body)
                initial = copy.deepcopy(record['analysis']['findings'])
                self.assertEqual(record['status'], 'DRAFT_READY')
                request = record['requests'][-1]
                reply = copy.deepcopy(example['reply'])
                for image in reply['images']:
                    image['data_base64'] = base64.b64encode((ASSETS / image.pop('file')).read_bytes()).decode()
                reply.update(event_id='reply', expected_revision=1, request_id=request['request_id'])
                path = '/trackers/' + record['tracker_id']
                self.assertEqual(self.client.post(path + '/reply', json=reply).status_code, 422)
                sent = self.client.post(path + '/sent', json={'event_id': 'sent', 'expected_revision': 1,
                    'request_id': request['request_id'], 'mode': 'simulation', 'confirmation': True})
                self.assertEqual(sent.status_code, 200, sent.text)
                self.assertEqual(sent.json()['status'], 'AWAITING_REPLY')
                reply['expected_revision'] = sent.json()['revision']
                response = self.client.post(path + '/reply', json=reply)
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result['snapshot_sha256'], record['snapshot_sha256'])
                self.assertEqual(result['requests'][0]['status'], 'REPLIED')
                self.assertEqual(result['last_change']['before'], initial)
                self.assertEqual(result['last_change']['after'], result['analysis']['findings'])
                self.assertEqual(result['replies'][0]['message'], example['reply']['message'])
                self.assertEqual(len(self.store.history(record['tracker_id'])), 3)
                findings = {f['field']: f for f in result['analysis']['findings']}
                if 'battery_capacity_pct' in findings:
                    battery = findings['battery_capacity_pct']
                    self.assertEqual(battery['requirement_status'], expected.get(example['id'], 'UNKNOWN'))
                    if example['id'] == 'battery-conflict':
                        self.assertEqual(battery['evidence_status'], 'CONFLICTING')
                        self.assertTrue(battery['material_conflict'])
                    if example['id'] == 'battery-statement':
                        self.assertEqual(battery['declared_value'], 92.0)
                        self.assertIsNone(battery['observed_value'])
                    if example['id'] == 'battery-refused':
                        self.assertFalse(result['analysis']['selected'])
                        self.assertIn('declined', result['analysis']['gaps'][0]['suppression_reason'])
                    if example['id'] == 'battery-fail':
                        self.assertEqual(result['analysis']['decision'], 'DO_NOT_PURCHASE_ON_CURRENT_INFORMATION')
                if 'visible_crack' in findings:
                    self.assertEqual(findings['visible_crack']['requirement_status'], 'UNKNOWN')

    def test_bundled_image_provenance(self):
        sources = json.loads((ASSETS / 'sources.json').read_text())
        self.assertEqual(len(sources['files']), 6)
        for asset in sources['files']:
            self.assertEqual(hashlib.sha256((ASSETS / asset['file']).read_bytes()).hexdigest(), asset['sha256'])

    def test_removal_clears_tracker_history_events_and_survives_restart(self):
        record = self.create()
        tracker_id = record['tracker_id']
        # A real store event creates history and replay bookkeeping.
        record = self.store.update(tracker_id, 'test-event', 1, {'action': 'test'}, lambda r: r)
        self.assertEqual(len(self.store.history(tracker_id)), 2)
        self.assertEqual(self.remove(record).status_code, 200)
        self.assertEqual(self.client.get('/trackers').json(), [])
        for suffix in ('', '/history', '/images/missing'):
            self.assertEqual(self.client.get('/trackers/' + tracker_id + suffix).status_code, 404)
        self.assertEqual(self.remove(record).status_code, 404)
        restarted = Store(self.directory.name)
        with self.assertRaises(KeyError):
            restarted.get(tracker_id)
        with restarted.connect() as db:
            for table in ('trackers', 'revisions', 'events'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE id=?', (tracker_id,)).fetchone()[0], 0)
        fresh = self.create()
        self.assertNotEqual(fresh['tracker_id'], tracker_id)
        self.assertEqual(fresh['revision'], 1)

    def test_confirmation_is_required_and_strict(self):
        record = self.create()
        for value in (False, 'true', 1, None):
            with self.subTest(value=value):
                self.assertEqual(self.remove(record, confirmation=value).status_code, 422)
        response = self.client.request('DELETE', '/trackers/' + record['tracker_id'], json={'expected_revision': 1})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.store.get(record['tracker_id']), record)

    def test_stale_revision_cannot_remove_changed_demo(self):
        record = self.create()
        updated = self.store.update(record['tracker_id'], 'test-event', 1, {'action': 'test'}, lambda r: r)
        self.assertEqual(self.remove(record).status_code, 409)
        self.assertEqual(self.store.get(record['tracker_id']), updated)
        self.assertEqual(len(self.store.history(record['tracker_id'])), 2)

    def test_public_removal_covers_manual_and_internal_demo_guard_remains(self):
        record = self.create(payload(is_simulated=False))
        self.assertEqual(self.remove(record).status_code, 200)
        with self.assertRaises(KeyError):
            self.store.get(record['tracker_id'])
        legacy = self.store.create({'timeline': []})
        with self.assertRaises(DemoRemovalForbidden):
            self.store.remove_demo(legacy['tracker_id'], 1)
        self.assertEqual(len(self.store.list()), 1)

    def test_other_trackers_shared_images_and_profiles_are_retained(self):
        sample = next(s for s in json.loads((ASSETS / 'listings.json').read_text()) if s['id'] == 'battery-pass')
        first = self.create(sample_payload(sample))
        other = self.create(sample_payload(sample))
        profile = self.store.create_buyer_profile('Reusable test profile', {})
        image_id = other['images'][0]['image_id']
        before = self.client.get(f"/trackers/{other['tracker_id']}/images/{image_id}").content
        self.assertEqual(self.remove(first).status_code, 200)
        self.assertEqual(self.store.get(other['tracker_id']), other)
        self.assertEqual(len(self.store.history(other['tracker_id'])), 1)
        self.assertEqual(self.store.get_buyer_profile(profile['profile_id'], 1), profile)
        response = self.client.get(f"/trackers/{other['tracker_id']}/images/{image_id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, before)
        self.assertTrue((self.store.root / 'attachments' / other['images'][0]['sha256']).exists())

    def test_removal_rolls_back_if_any_delete_fails(self):
        record = self.create()
        record = self.store.update(record['tracker_id'], 'test-event', 1, {'action': 'test'}, lambda r: r)
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER prevent_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.remove_demo(record['tracker_id'], record['revision'])
        self.assertEqual(self.store.get(record['tracker_id']), record)
        self.assertEqual(len(self.store.history(record['tracker_id'])), 2)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM events').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
