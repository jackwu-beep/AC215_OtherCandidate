from datetime import datetime, timezone
import json
import base64
from io import BytesIO
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from inspectbeforebuy_api.goals_app import create_goal_app
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


class GoalAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.market = MarketFixture()
        self.factory = lambda: GoalWorker(self.store, goal_model=GoalFixture(), planner_model=StagingModel(),
            reviewer_model=StagingModel(), market=self.market, sources=FixtureSources([]))
        with patch.dict(os.environ, {'IBB_GOAL_AUTH_MODE': 'token', 'IBB_GOAL_USER_TOKENS': json.dumps({'alice': 'a' * 40, 'bob': 'b' * 40})}):
            self.app = create_goal_app(self.store, worker_factory=self.factory)
        self.client = TestClient(self.app)
        self.client.headers['Authorization'] = 'Bearer ' + 'a' * 40
        self.worker, self.service = self.app.state.goal_worker, self.app.state.goal_service

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def create(self, event='one', **values):
        response = self.client.post('/v1/goals', json={'event_id': event, 'request': 'A phone at most USD 200 before tax',
            'budget_scope': 'before_tax', 'is_simulated': True, 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd',
                'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'}], **values})
        response.raise_for_status()
        return response.json()

    def drain(self):
        for _ in range(80):
            if not self.worker.run_once():
                return
        self.fail('worker did not idle')

    def test_authentication_is_mandatory_and_legacy_routes_absent(self):
        self.assertEqual(self.client.get('/v1/goals', headers={'Authorization': 'Bearer invalid'}).status_code, 401)
        self.assertEqual(self.client.get('/trackers').status_code, 404)
        self.assertEqual(self.client.get('/investigations').status_code, 404)
        self.assertEqual(self.client.post('/v1/goals', json={'event_id': 'one', 'request': 'A phone', 'owner_id': 'bob'}).status_code, 422)

    def test_optional_budget_preview_commit_and_later_budget_control(self):
        preview=self.client.post('/v1/input/preview',json={'request':'sony a7c2','category':'camera','decision_days':10})
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertTrue(preview.json()['ready'])
        self.assertEqual(preview.json()['requirements'],[])
        created=self.client.post('/v1/input/commit',json={'draft_id':preview.json()['draft_id'],'event_id':'no-budget-camera'}).json()
        goal=self.client.get('/v1/goals/'+created['goal_id']).json()
        self.assertFalse(any(r['attribute']=='total_price_usd' for r in goal['requirements']))
        for event,amount,clear in [('set',1500.0,False),('remove',None,True)]:
            draft=self.client.post('/v1/input/preview',json={'request':'Update my purchase budget.','selected_goal_id':goal['goal_id'],'budget_usd':amount,'clear_budget':clear})
            self.assertEqual(draft.status_code,200,draft.text)
            self.assertTrue(draft.json()['ready'],draft.text)
            applied=self.client.post('/v1/input/commit',json={'draft_id':draft.json()['draft_id'],'event_id':event})
            self.assertEqual(applied.status_code,200,applied.text)
        bad=self.client.post('/v1/input/preview',json={'request':'A camera','decision_days':3,'budget_usd':-1})
        self.assertEqual(bad.status_code,422)

    def test_other_owner_cannot_read_edit_trace_or_attach_evidence(self):
        goal = self.create()
        self.drain()
        identity = goal['goal_id']
        a = self.client.get('/v1/goals/' + identity).json()
        candidate = a['candidates'][0]['candidate_id']
        self.client.headers['Authorization'] = 'Bearer ' + 'b' * 40
        self.assertEqual(self.client.get('/v1/goals').json(), [])
        for route in ['/v1/goals/' + identity, '/v1/goals/' + identity + '/trace', '/v1/goals/' + identity + '/candidates/' + candidate]:
            self.assertEqual(self.client.get(route).status_code, 404)
        self.assertEqual(self.client.put('/v1/goals/' + identity, json={'event_id': 'edit', 'expected_revision': a['revision'],
            'request': 'A different phone', 'requirements': []}).status_code, 404)
        self.assertEqual(self.client.post('/v1/goals/' + identity + '/actions', json={'event_id': 'cancel', 'expected_revision': a['revision'], 'action': 'cancel'}).status_code, 404)

    def test_get_and_watchdog_are_zero_model_calls(self):
        goal = self.create()
        self.drain()
        identity = goal['goal_id']
        before = len(self.client.get('/v1/goals/' + identity + '/trace').json()['requests'])
        for _ in range(3):
            self.client.get('/v1/goals/' + identity)
            self.service.tick()
        self.assertEqual(len(self.client.get('/v1/goals/' + identity + '/trace').json()['requests']), before)

    def test_adverse_evidence_immediately_revokes_purchase_and_reassesses(self):
        goal = self.create()
        self.drain()
        identity = goal['goal_id']
        ready = self.client.get('/v1/goals/' + identity).json()
        candidate = next(c for c in ready['candidates'] if c['candidate_id'] == ready['recommendations'][0])
        response = self.client.post('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/evidence', json={
            'event_id': 'price-correction', 'expected_revision': ready['revision'], 'evidence': [{'evidence_id': 'price-followup',
                'attribute': 'total_price_usd', 'value': 250, 'kind': 'seller_statement', 'text': 'The offered price is USD 250 including shipping before tax.',
                'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}]})
        self.assertEqual(response.status_code, 200)
        revoked = response.json()
        self.assertNotIn(candidate['candidate_id'], revoked['recommendations'])
        purchase = self.client.post('/v1/goals/' + identity + '/actions', json={'event_id': 'buy', 'expected_revision': revoked['revision'],
            'action': 'purchased', 'candidate_id': candidate['candidate_id']})
        self.assertEqual(purchase.status_code, 422)
        self.drain()
        updated = self.client.get('/v1/goals/' + identity).json()
        self.assertNotIn(candidate['candidate_id'], updated['recommendations'])
        detail = self.client.get('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id']).json()
        self.assertEqual(detail['investigation']['result']['suitability'], 'UNSUITABLE')

    def test_closed_goal_does_not_run_or_inherit_new_preferences(self):
        goal = self.create()
        response = self.client.post('/v1/goals/' + goal['goal_id'] + '/actions', json={
            'event_id': 'cancel', 'expected_revision': goal['revision'], 'action': 'cancel'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.worker.run_once())
        self.assertEqual(response.json()['lifecycle'], 'CANCELLED')

    def test_expired_goal_stops_before_model_execution(self):
        goal = self.create(deadline_at='2020-01-01T00:00:00+00:00')
        self.service.tick()
        self.assertFalse(self.worker.run_once())
        current = self.client.get('/v1/goals/' + goal['goal_id']).json()
        self.assertEqual(current['lifecycle'], 'EXPIRED')
        self.assertEqual(current['model_requests_used'], 0)

    def test_forget_preference_does_not_retroactively_change_goal(self):
        value = {'event_id': 'pref', 'expected_revision': 0, 'category': 'phone', 'text': 'Prefer small phones'}
        self.assertEqual(self.client.put('/v1/preferences', json=value).status_code, 200)
        goal = self.create(category='phone')
        self.drain()
        self.client.put('/v1/preferences', json={**value, 'event_id': 'forget', 'expected_revision': 1, 'text': ''})
        current = self.client.get('/v1/goals/' + goal['goal_id']).json()
        self.assertEqual(current['preference_snapshot'][0]['text'], 'Prefer small phones')
        self.client.headers['Authorization'] = 'Bearer ' + 'b' * 40
        self.assertEqual(self.client.get('/v1/preferences').json(), [])

    def test_stale_market_snapshot_cannot_be_purchased(self):
        goal = self.create()
        self.drain()
        ready = self.client.get('/v1/goals/' + goal['goal_id']).json()
        with patch('inspectbeforebuy_api.purchase_goal_worker.time.time', return_value=time.time() + 7200):
            current = self.client.get('/v1/goals/' + goal['goal_id']).json()
            self.assertEqual(current['recommendations'], [])
            self.assertEqual(self.client.post('/v1/goals/' + goal['goal_id'] + '/actions', json={
                'event_id': 'buy', 'expected_revision': current['revision'], 'action': 'purchased', 'candidate_id': ready['recommendations'][0]}).status_code, 422)

    def test_three_goal_limit_does_not_block_idempotent_replay(self):
        for n in range(3):
            self.create(str(n))
        self.create('0')
        self.assertEqual(self.client.post('/v1/goals', json={'event_id': 'four', 'request': 'Another camera'}).status_code, 429)

    def test_unchanged_refresh_reuses_verdict_without_new_model_request(self):
        goal = self.create()
        self.drain()
        identity = goal['goal_id']
        ready = self.client.get('/v1/goals/' + identity).json()
        candidate = ready['recommendations'][0]
        response = self.client.post('/v1/goals/' + identity + '/actions', json={
            'event_id': 'refresh', 'expected_revision': ready['revision'], 'action': 'refresh_candidate', 'candidate_id': candidate})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(candidate, response.json()['recommendations'])
        self.drain()
        refreshed = self.client.get('/v1/goals/' + identity).json()
        self.assertIn(candidate, refreshed['recommendations'])
        self.assertEqual(refreshed['model_requests_used'], ready['model_requests_used'])

    def test_pause_resume_requeues_completed_candidates_without_model_redispatch(self):
        goal = self.create()
        self.drain()
        identity = goal['goal_id']
        ready = self.client.get('/v1/goals/' + identity).json()
        for action in ('pause', 'resume'):
            current = self.client.get('/v1/goals/' + identity).json()
            response = self.client.post('/v1/goals/' + identity + '/actions', json={
                'event_id': action, 'expected_revision': current['revision'], 'action': action})
            self.assertEqual(response.status_code, 200)
        self.drain()
        resumed = self.client.get('/v1/goals/' + identity).json()
        self.assertEqual(resumed['recommendations'], ready['recommendations'])
        self.assertEqual(resumed['model_requests_used'], ready['model_requests_used'])

    def test_watchdog_refreshes_stale_reviewed_candidate_and_deduplicates(self):
        goal = self.create()
        self.drain()
        identity = goal['goal_id']
        with self.store.connect() as db:
            for row in db.execute('SELECT id,payload FROM purchase_goal_candidates').fetchall():
                candidate = json.loads(row[1])
                candidate['snapshot']['fetched_at'] = datetime.fromtimestamp(time.time() - 7200, timezone.utc).isoformat()
                db.execute('UPDATE purchase_goal_candidates SET payload=? WHERE id=?', (json.dumps(candidate), row[0]))
        self.service.tick()
        self.service.tick()
        with self.store.connect() as db:
            count = db.execute("SELECT COUNT(*) FROM purchase_goal_jobs WHERE kind='DETAIL' AND status='QUEUED'").fetchone()[0]
        self.assertEqual(count, 2)
        self.drain()
        current = self.client.get('/v1/goals/' + identity).json()
        self.assertEqual(len(current['recommendations']), 2)
        self.assertEqual(current['model_requests_used'], 5)

    def test_adverse_evidence_arriving_during_review_fences_old_verdict(self):
        goal = self.create()
        original = self.worker.reviewer_model.complete
        sent = []
        def review(messages):
            if not sent:
                ready = self.client.get('/v1/goals/' + goal['goal_id']).json()
                candidate = next(c for c in ready['candidates'] if c.get('case_id') and c['status'] == 'NEEDS_CONTINUATION')
                response = self.client.post('/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate['candidate_id'] + '/evidence', json={
                    'event_id': 'during-review', 'expected_revision': ready['revision'], 'evidence': [{'evidence_id': 'late-price',
                        'attribute': 'total_price_usd', 'value': 250, 'kind': 'seller_statement', 'text': 'The price is USD 250 including shipping before tax.',
                        'subject': candidate['item_id'], 'time': 'current', 'certainty': 'asserted'}]})
                self.assertEqual(response.status_code, 200)
                sent.append(candidate['candidate_id'])
            return original(messages)
        self.worker.reviewer_model.complete = review
        self.drain()
        self.assertEqual(len(sent), 1)
        final = self.client.get('/v1/goals/' + goal['goal_id']).json()
        self.assertNotIn(sent[0], final['recommendations'])
        detail = self.client.get('/v1/goals/' + goal['goal_id'] + '/candidates/' + sent[0]).json()
        self.assertEqual(detail['investigation']['result']['suitability'], 'UNSUITABLE')

    def test_screen_prediction_preserves_original_and_does_not_fabricate_observation(self):
        from PIL import Image
        goal = self.create()
        self.drain()
        ready = self.client.get('/v1/goals/' + goal['goal_id']).json()
        candidate = ready['candidates'][0]['candidate_id']
        path = '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate
        image = BytesIO()
        Image.new('RGB', (12, 12), 'white').save(image, format='PNG')
        with patch('inspectbeforebuy_api.goals_app.httpx.Client') as factory:
            from inspectbeforebuy_api.vision_evidence import EXPECTED_MODEL
            import hashlib
            def prediction(url, **values):
                return httpx.Response(200,json={**EXPECTED_MODEL,'image_id':values['json']['image_id'],
                    'image_sha256':hashlib.sha256(image.getvalue()).hexdigest(),'scope':'image','finding':'abstain','reason':'unsupported image',
                    'model_score':None,'score_type':None,'probabilities':None,'independent_device_verification':False},request=httpx.Request('POST',url))
            factory.return_value.__enter__.return_value.post.side_effect = prediction
            response = self.client.post(path + '/inspect-photo', json={'data_base64': base64.b64encode(image.getvalue()).decode()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['evidence_scope'], 'provisional_image_signal')
        sha = response.json()['artifact_sha256']
        self.assertEqual(self.client.get(path + '/photos/' + sha).content, image.getvalue())
        self.assertEqual(self.client.get('/v1/goals/' + goal['goal_id']).json()['recommendations'], ready['recommendations'])
        self.client.headers['Authorization'] = 'Bearer ' + 'b' * 40
        self.assertEqual(self.client.get(path + '/photos/' + sha).status_code, 404)

    def test_checkout_total_requires_owner_exact_amount_and_explicit_scope(self):
        goal = self.create(budget_scope='all_in', requirements=[{'requirement_id': 'price', 'attribute': 'total_price_usd',
            'operator': 'lte', 'target': 200, 'evidence_kind': 'buyer_confirmation'}])
        self.drain()
        ready = self.client.get('/v1/goals/' + goal['goal_id']).json()
        candidate = ready['candidates'][0]['candidate_id']
        route = '/v1/goals/' + goal['goal_id'] + '/candidates/' + candidate + '/checkout-total'
        payload = {'event_id': 'checkout', 'expected_revision': ready['revision'], 'total_minor': 17300,
            'includes_item_shipping_and_tax': True}
        self.assertEqual(self.client.post(route, json={**payload, 'includes_item_shipping_and_tax': False}).status_code, 422)
        self.client.headers['Authorization'] = 'Bearer ' + 'b' * 40
        self.assertEqual(self.client.post(route, json=payload).status_code, 404)
        self.client.headers['Authorization'] = 'Bearer ' + 'a' * 40
        self.assertEqual(self.client.post(route, json=payload).status_code, 200)
        self.drain()
        final = self.client.get('/v1/goals/' + goal['goal_id']).json()
        self.assertIn(candidate, final['recommendations'])
        self.assertEqual(self.client.post(route, json=payload).status_code, 200)
        self.drain()
        self.assertEqual(self.client.get('/v1/goals/' + goal['goal_id']).json()['model_requests_used'], final['model_requests_used'])

    def test_value_priorities_are_owner_scoped_json_safe_and_do_not_create_hard_constraints(self):
        goal = self.create()
        self.drain()
        ready = self.client.get('/v1/goals/' + goal['goal_id']).json()
        route = '/v1/goals/' + goal['goal_id'] + '/value-priorities'
        payload = {'event_id': 'value', 'expected_revision': ready['revision'], 'confirmed': True,
            'priorities': [{'attribute': 'storage_gb', 'direction': 'higher'}]}
        self.client.headers['Authorization'] = 'Bearer ' + 'b' * 40
        self.assertEqual(self.client.put(route, json=payload).status_code, 404)
        self.client.headers['Authorization'] = 'Bearer ' + 'a' * 40
        self.assertEqual(self.client.put(route, json={**payload, 'confirmed': False}).status_code, 422)
        response = self.client.put(route, json=payload)
        self.assertEqual(response.status_code, 200)
        self.drain()
        final = self.client.get('/v1/goals/' + goal['goal_id']).json()
        self.assertEqual(final['requirements'], ready['requirements'])
        self.assertEqual(final['model_requests_used'], ready['model_requests_used'])
        self.assertTrue(all(r['unknown'] for c in final['candidates'] for r in c.get('value_comparison', [])))

    def test_optional_comparison_observation_can_rank_without_becoming_a_hard_requirement(self):
        goal = self.create()
        self.drain()
        identity = goal['goal_id']
        ready = self.client.get('/v1/goals/' + identity).json()
        response = self.client.put('/v1/goals/' + identity + '/value-priorities', json={'event_id': 'storage-priority',
            'expected_revision': ready['revision'], 'priorities': [{'attribute': 'storage_gb', 'direction': 'higher'}], 'confirmed': True})
        self.assertEqual(response.status_code, 200)
        self.drain()
        candidates = ready['candidates']
        for n, candidate in enumerate(candidates):
            current = self.client.get('/v1/goals/' + identity).json()
            response = self.client.post('/v1/goals/' + identity + '/candidates/' + candidate['candidate_id'] + '/observations', json={
                'event_id': 'optional-storage-' + str(n), 'expected_revision': current['revision'],
                'text': 'Storage ' + str(128 if n == 0 else 256) + ' GB', 'kind': 'observation'})
            self.assertEqual(response.status_code, 200)
            self.drain()
        final = self.client.get('/v1/goals/' + identity).json()
        self.assertEqual(final['recommendations'][0], candidates[1]['candidate_id'])
        self.assertEqual(final['requirements'], ready['requirements'])
        selected = next(c for c in final['candidates'] if c['candidate_id'] == final['recommendations'][0])
        self.assertEqual(selected['value_comparison'][0]['value'], 256)
        self.assertEqual(selected['value_comparison'][0]['scope'], 'provided_unit_observation')
