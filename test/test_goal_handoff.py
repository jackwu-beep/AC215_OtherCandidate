import copy
import json
import os
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.goal_handoff import GoalHandoffs, listing_target
from test import test_purchase_goal_api as api_fixtures


class GoalHandoffTests(unittest.TestCase):
    def setUp(self):
        self.base = api_fixtures.GoalAPITests()
        self.base.setUp()
        self.goal = self.base.create()
        self.base.drain()
        self.owner = self.goal['owner_id']
        self.identity = self.goal['goal_id']
        self.candidate = self.base.service.view(self.owner, self.identity)['candidates'][0]
        with self.base.store.connect() as db:
            current = self.base.worker.repo.candidate(self.owner, self.identity, self.candidate['candidate_id'])
            current.update(source_mode='captured_marketplace', url='https://www.ebay.com/itm/123456789010')
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(current), current['candidate_id']))
        self.service = GoalHandoffs(self.base.service)
        self.path = '/v1/goals/' + self.identity + '/candidates/' + self.candidate['candidate_id'] + '/handoff'

    def tearDown(self):
        self.base.tearDown()

    def test_preparation_head_and_prefetch_are_not_clicks_or_purchases(self):
        before = self.base.service.view(self.owner, self.identity)
        response = self.base.client.post(self.path)
        self.assertEqual(response.status_code, 200, response.text)
        handoff = response.json()
        history = self.service.history(self.owner, self.identity)
        self.assertEqual(history['opened_links'], 0)
        self.assertEqual(history['events'][0]['kind'], 'LINK_PREPARED')
        self.assertEqual(self.base.client.head(handoff['redirect_path'], follow_redirects=False).status_code, 302)
        self.assertEqual(self.base.client.get(handoff['redirect_path'], headers={'Sec-Purpose':'prefetch'}, follow_redirects=False).status_code, 204)
        self.assertEqual(self.service.history(self.owner, self.identity)['opened_links'], 0)
        after = self.base.service.view(self.owner, self.identity)
        self.assertEqual(before['lifecycle'], after['lifecycle'])
        self.assertEqual(before['model_requests_used'], after['model_requests_used'])
        self.assertNotIn('token', json.dumps(history))

    def test_click_redirects_to_exact_variant_and_freezes_evidence_context(self):
        handoff = self.base.client.post(self.path).json()
        response = self.base.client.get(handoff['redirect_path'], headers={'Sec-Fetch-Mode':'navigate','Sec-Fetch-User':'?1'}, follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['location'], 'https://www.ebay.com/itm/123456789010')
        self.assertEqual(response.headers['referrer-policy'], 'no-referrer')
        receipt = self.service.receipt(self.owner, self.identity, handoff['handoff_id'])
        self.assertEqual(receipt['context']['listing_facts']['item_price']['amount_minor'], 16000)
        self.assertEqual(receipt['context']['purchase_outcome'], 'UNKNOWN')
        self.assertTrue(receipt['context']['is_simulated'])
        self.assertTrue(receipt['context']['recommended_at_preparation'])
        self.assertEqual(receipt['context']['case_id'], self.candidate['case_id'])
        self.assertEqual(self.service.history(self.owner, self.identity)['events'][0]['kind'], 'OUTBOUND_CLICK')
        self.assertEqual(self.base.service.view(self.owner, self.identity)['lifecycle'], 'OPEN')
        self.base.client.get(handoff['redirect_path'], follow_redirects=False)
        history = self.service.history(self.owner, self.identity)
        self.assertEqual(history['opened_links'], 1)
        self.assertEqual(history['redirect_requests'], 2)
        self.assertEqual(history['events'][0]['kind'], 'OUTBOUND_REPEAT')
        memory = self.base.client.get('/v1/goals/' + self.identity + '/working-memory').json()
        self.assertEqual(memory['marketplace_activity']['purchase_outcome'], 'UNKNOWN')

    def test_owner_goal_and_receipt_isolation(self):
        handoff = self.base.client.post(self.path).json()
        for path in [self.path, '/v1/goals/' + self.identity + '/navigation', '/v1/goals/' + self.identity + '/handoffs/' + handoff['handoff_id']]:
            method = 'POST' if path == self.path else 'GET'
            response = self.base.client.request(method, path, headers={'Authorization':'Bearer '+'b'*40})
            self.assertEqual(response.status_code, 404)
        other = self.base.create('other')
        response = self.base.client.get('/v1/goals/' + other['goal_id'] + '/handoffs/' + handoff['handoff_id'])
        self.assertEqual(response.status_code, 404)

    def test_expired_tampered_and_changed_target_do_not_redirect(self):
        handoff = self.service.prepare(self.owner, self.identity, self.candidate['candidate_id'])
        token = handoff['redirect_path'].split('token=')[1]
        self.assertEqual(self.service.open(token+'x')[0], 404)
        expired = GoalHandoffs(self.base.service, clock=lambda: handoff['expires_at']+1)
        self.assertEqual(expired.open(token)[0], 410)
        with self.base.store.connect() as db:
            candidate = self.base.worker.repo.candidate(self.owner, self.identity, self.candidate['candidate_id'])
            candidate['url'] = 'https://evil.example/itm/123456789010'
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
        self.assertEqual(self.service.open(token)[0], 409)

    def test_receipt_stays_immutable_when_listing_price_changes(self):
        handoff = self.service.prepare(self.owner, self.identity, self.candidate['candidate_id'])
        before = self.service.receipt(self.owner, self.identity, handoff['handoff_id'])['context']
        with self.base.store.connect() as db:
            candidate = self.base.worker.repo.candidate(self.owner, self.identity, self.candidate['candidate_id'])
            candidate['version'] += 1
            candidate['snapshot']['item']['listing_facts']['item_price']['amount_minor'] = 19000
            db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), candidate['candidate_id']))
        self.service.open(handoff['redirect_path'].split('token=')[1])
        self.assertEqual(self.service.receipt(self.owner, self.identity, handoff['handoff_id'])['context'], before)
        self.assertTrue(self.service.history(self.owner, self.identity)['events'][0]['decision_changed_since_preparation'])

    def test_navigation_history_is_paginated_and_survives_replacement(self):
        for _ in range(3):
            self.service.prepare(self.owner, self.identity, self.candidate['candidate_id'])
        first = self.service.history(self.owner, self.identity, limit=2)
        second = GoalHandoffs(self.base.service).history(self.owner, self.identity, before=first['next_cursor'], limit=2)
        self.assertEqual(len(first['events']), 2)
        self.assertEqual(len(second['events']), 1)
        self.assertFalse({e['event_id'] for e in first['events']} & {e['event_id'] for e in second['events']})

    def test_url_validation_preserves_variant_and_never_invents_a_synthetic_link(self):
        goal={'is_simulated':False}
        candidate={'item_id':'v1|123456789010|987654321012','url':'https://www.ebay.com/itm/123456789010?amdata=tracking'}
        self.assertEqual(listing_target(goal,candidate),'https://www.ebay.com/itm/123456789010?var=987654321012')
        for url in ['https://evil.example/itm/123456789010','https://www.ebay.com@evil.example/itm/123456789010','https://www.ebay.com/itm/999999999999','https://www.ebay.com/itm/123456789010?var=777777777777']:
            self.assertIsNone(listing_target(goal,{**candidate,'url':url}),url)
        self.assertIsNone(listing_target({'is_simulated':True},candidate))
        self.assertIsNone(listing_target(goal,{'item_id':candidate['item_id']}))
        replay={**candidate,'source_mode':'demo_replay'}
        self.assertIsNone(listing_target(goal,replay))
        self.assertIsNone(listing_target({'is_simulated':True},replay))
        self.assertEqual(listing_target({'is_simulated':True,'demo_scenario':'walkthrough'},replay),'https://www.ebay.com/itm/123456789010?var=987654321012')

    def test_display_version_conflict_does_not_prepare_a_mismatched_receipt(self):
        response=self.base.client.post(self.path,json={'requirements_revision':999,'candidate_version':self.candidate['version'],
            'case_revision':self.candidate['case_revision'],'listing_snapshot_sha256':self.candidate['snapshot']['sha256']})
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.service.history(self.owner,self.identity)['prepared_links'],0)

    def test_receipt_matches_the_displayed_versions(self):
        record=self.base.service.detail(self.owner,self.identity,self.candidate['candidate_id'])['investigation']
        response=self.base.client.post(self.path,json={'requirements_revision':self.goal['requirements_revision'],'candidate_version':self.candidate['version'],
            'case_revision':record['revision'],'listing_snapshot_sha256':self.candidate['snapshot']['sha256']})
        self.assertEqual(response.status_code,200,response.text)
        receipt=self.service.receipt(self.owner,self.identity,response.json()['handoff_id'])
        self.assertTrue(receipt['context']['display_binding_verified'])
        self.assertEqual(receipt['context']['case_revision'],record['revision'])
        self.assertEqual(receipt['context']['evidence'],record['evidence'])

    def test_capability_is_not_stored_in_the_audit_database(self):
        handoff=self.service.prepare(self.owner,self.identity,self.candidate['candidate_id'])
        token=handoff['redirect_path'].split('token=')[1]
        with self.base.store.connect() as db:
            payloads=[r[0] for r in db.execute('SELECT payload FROM purchase_goal_handoffs')]
            payloads.extend(r[0] for r in db.execute('SELECT payload FROM purchase_goal_navigation_events'))
        self.assertNotIn(token,' '.join(payloads))


@unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'),'Requires isolated PostgreSQL test database')
class GoalHandoffPostgresTests(GoalHandoffTests):
    def setUp(self):
        from uuid import uuid4
        from inspectbeforebuy_api.tracking_store import Store
        self.schema='handoff_'+uuid4().hex
        with patch.object(api_fixtures,'Store',lambda root:Store(root,database_url=os.environ['IBB_TEST_POSTGRES_URL'],database_schema=self.schema)):
            super().setUp()

    def tearDown(self):
        from contextlib import closing
        import psycopg2
        super().tearDown()
        with closing(psycopg2.connect(os.environ['IBB_TEST_POSTGRES_URL'])) as db:
            db.autocommit=True
            db.cursor().execute('DROP SCHEMA "'+self.schema+'" CASCADE')


class GoalHandoffMigrationTests(unittest.TestCase):
    def test_navigation_and_immutable_receipt_survive_storage_migration(self):
        from contextlib import closing
        import tempfile
        from uuid import uuid4
        from inspectbeforebuy_api.storage_migration import migrate,compare
        from inspectbeforebuy_api.tracking_store import Store
        from inspectbeforebuy_api.purchase_goal_service import GoalService
        from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
        from inspectbeforebuy_api.staging import StagingModel
        from inspectbeforebuy_api.research_sources import FixtureSources
        from test.test_purchase_goal_worker import GoalFixture,MarketFixture
        source=GoalHandoffTests()
        source.setUp()
        schema='handoff_migration_'+uuid4().hex
        url=os.getenv('IBB_TEST_POSTGRES_URL')
        try:
            saved=source.service.prepare(source.owner,source.identity,source.candidate['candidate_id'])
            source.service.open(saved['redirect_path'].split('token=')[1])
            before=source.service.receipt(source.owner,source.identity,saved['handoff_id'])
            with tempfile.TemporaryDirectory() as folder:
                target=Store(folder,database_url=url,database_schema=schema)
                migrate(source.base.store.root,target)
                self.assertTrue(compare(source.base.store.root,target)['matches'])
                worker=GoalWorker(target,goal_model=GoalFixture(),planner_model=StagingModel(),reviewer_model=StagingModel(),market=MarketFixture(),sources=FixtureSources([]))
                restored=GoalHandoffs(GoalService(worker))
                self.assertEqual(restored.receipt(source.owner,source.identity,saved['handoff_id']),before)
                self.assertEqual(restored.history(source.owner,source.identity)['opened_links'],1)
        finally:
            source.tearDown()
            if url:
                import psycopg2
                with closing(psycopg2.connect(url)) as db:
                    db.autocommit=True
                    db.cursor().execute('DROP SCHEMA IF EXISTS "'+schema+'" CASCADE')
