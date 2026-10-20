"""Confirmed profile removal preserves pinned tracker requirements and history."""
import copy
import sqlite3
import tempfile
import unittest
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/api/src')]

from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.tracking_store import Store
from test.agent_helpers import payload
from test.test_buyer_profiles import profile_body


class ProfileRemovalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.directory.name), 'http://127.0.0.1:9', 'http://127.0.0.1:9')
        self.client = TestClient(self.app)
        self.store = self.app.state.store

    def tearDown(self):
        self.app.state.inspections.close()
        self.client.close()
        self.directory.cleanup()

    def profile(self, name='Removal test'):
        result = self.client.post('/buyer-profiles', json=profile_body(name))
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def remove(self, profile, **changes):
        return self.client.request('DELETE', '/buyer-profiles/'+profile['profile_id'], json={
            'expected_revision': profile['revision'], 'confirmation': True, **changes})

    def revised(self, profile):
        result = self.client.put('/buyer-profiles/'+profile['profile_id'], json={
            'event_id': 'change', 'expected_revision': profile['revision'], 'name': profile['name'],
            'requirements': {'battery': {'importance': 'required', 'target': 95}}})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_removes_profile_revisions_events_and_survives_restart(self):
        profile = self.revised(self.profile())
        self.assertEqual(self.remove(profile).json(), {'profile_id':profile['profile_id'],'removed':True})
        self.assertEqual(self.client.get('/buyer-profiles').json(), [])
        for suffix in ('', '/history', '/revisions/1', '/revisions/2'):
            self.assertEqual(self.client.get('/buyer-profiles/'+profile['profile_id']+suffix).status_code, 404)
        restarted = Store(self.directory.name)
        with self.assertRaises(KeyError): restarted.get_buyer_profile(profile['profile_id'])
        with restarted.connect() as db:
            for table in ('buyer_profiles','buyer_profile_revisions','buyer_profile_events'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE id=?',(profile['profile_id'],)).fetchone()[0],0)
        self.assertEqual(self.remove(profile).status_code,404)
        self.assertNotEqual(self.profile()['profile_id'],profile['profile_id'])

    def test_requires_strict_confirmation_and_revision(self):
        profile = self.profile()
        for confirmation in (False, None, 'true', 1):
            with self.subTest(confirmation=confirmation):
                self.assertEqual(self.remove(profile, confirmation=confirmation).status_code,422)
        for revision in (0, True, '1'):
            self.assertEqual(self.remove(profile, expected_revision=revision).status_code,422)
        for field in ('confirmation','expected_revision'):
            body={'confirmation':True,'expected_revision':1};body.pop(field)
            self.assertEqual(self.client.request('DELETE','/buyer-profiles/'+profile['profile_id'],json=body).status_code,422)
        self.assertEqual(self.store.get_buyer_profile(profile['profile_id']),profile)

    def test_stale_revision_does_not_remove_new_requirements(self):
        original = self.profile();current = self.revised(original)
        self.assertEqual(self.remove(original).status_code,409)
        self.assertEqual(self.store.get_buyer_profile(original['profile_id']),current)
        self.assertEqual(len(self.store.buyer_profile_history(original['profile_id'])),2)

    def test_linked_trackers_and_history_keep_pinned_snapshot_and_can_reassess(self):
        original = self.profile()
        body = payload('Battery health 92%')
        body.update(buyer_profile_id=original['profile_id'], buyer_profile_revision=1)
        response = self.client.post('/trackers',json=body);self.assertEqual(response.status_code,201,response.text)
        tracker = response.json();history = copy.deepcopy(self.store.history(tracker['tracker_id']))
        other = self.profile('Keep this profile')
        latest = self.revised(original)
        self.assertEqual(self.remove(latest).status_code,200)
        self.assertEqual(self.store.get(tracker['tracker_id']),tracker)
        self.assertEqual(self.store.history(tracker['tracker_id']),history)
        self.assertEqual(self.store.get_buyer_profile(other['profile_id']),other)
        # Reassessment uses the embedded revision, never a lookup of the removed profile.
        update = self.client.post('/trackers/'+tracker['tracker_id']+'/update',json={
            'event_id':'reassess','expected_revision':tracker['revision'],'status':'active'})
        self.assertEqual(update.status_code,200,update.text)
        updated = update.json()
        self.assertEqual(updated['buyer_profile'],tracker['buyer_profile'])
        self.assertEqual(updated['analysis']['findings'],tracker['analysis']['findings'])
        self.assertEqual(updated['buyer_profile']['profile']['requirements']['battery']['target'],90)
        self.assertEqual(self.client.post('/trackers',json=body).status_code,404)
        self.assertEqual(self.client.post('/trackers/'+tracker['tracker_id']+'/buyer-profile',json={
            'event_id':'relink','expected_revision':updated['revision'],'profile_id':original['profile_id'],'profile_revision':1}).status_code,404)
        self.assertEqual(self.client.post('/trackers/'+tracker['tracker_id']+'/buyer-profile',json={
            'event_id':'detach','expected_revision':updated['revision'],'profile_id':None,'profile_revision':None}).status_code,200)

    def test_transaction_rolls_back_all_deletes_on_failure(self):
        profile = self.revised(self.profile())
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER refuse_profile_delete BEFORE DELETE ON buyer_profiles BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.remove_buyer_profile(profile['profile_id'],profile['revision'])
        self.assertEqual(self.store.get_buyer_profile(profile['profile_id']),profile)
        self.assertEqual(len(self.store.buyer_profile_history(profile['profile_id'])),2)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM buyer_profile_events').fetchone()[0],1)

    def test_concurrent_removal_is_safe_and_capability_is_advertised(self):
        profile = self.profile()
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _:self.remove(profile).status_code, range(2)))
        self.assertEqual(sorted(statuses),[200,404])
        self.assertTrue(self.client.get('/capabilities').json()['buyer_profile_removal'])


if __name__=='__main__': unittest.main()
