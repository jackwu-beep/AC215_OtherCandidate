"""Time-ordered purchase episodes and provider contracts; no paid API needed."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/api/src'))

from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.main import create_app
from test.agent_helpers import payload, picture
from test.test_buyer_profiles import profile_body


class ProviderTests(unittest.TestCase):
    def test_provider_wire_contracts(self):
        for provider, base, token_field in (
                ('openai', 'https://api.openai.com/v1', 'max_completion_tokens'),
                ('deepseek', 'https://api.deepseek.com', 'max_tokens'),
                ('openai_compatible', 'https://models.example/v1', 'max_tokens')):
            with self.subTest(provider=provider):
                calls = []
                def handle(request):
                    calls.append(request)
                    return httpx.Response(200, headers={'x-request-id': 'request-1'}, json={
                        'choices': [{'finish_reason': 'stop', 'message': {'content': '{"candidate_ids":["gap:battery_capacity_pct"],"reason":"battery"}'}}],
                        'usage': {'prompt_tokens': 8, 'completion_tokens': 12}})
                model = JsonModel(ModelSettings(provider, base, 'chosen-model', 'test-secret'), transport=httpx.MockTransport(handle))
                result = model.complete([{'role': 'user', 'content': 'Return JSON'}])
                self.assertEqual(str(calls[0].url), base + '/chat/completions')
                body = json.loads(calls[0].content)
                self.assertEqual(body['model'], 'chosen-model')
                self.assertIn(token_field, body)
                self.assertNotIn('temperature', body)
                self.assertEqual(body['response_format'], {'type': 'json_object'})
                self.assertEqual(result.request_id, 'request-1')
                self.assertNotIn('test-secret', repr(model.settings))

    def test_offline_and_incomplete_config_never_connect(self):
        for settings in (ModelSettings(), ModelSettings('deepseek', 'https://api.deepseek.com', '', '')):
            with patch('inspectbeforebuy_api.llm.httpx.Client') as client:
                with self.assertRaises(ModelError):
                    JsonModel(settings).complete([])
                client.assert_not_called()

    def test_invalid_empty_truncated_and_refused_outputs_fail_closed(self):
        for code, content, finish in ((200, '', 'stop'), (200, 'not JSON', 'stop'),
                                      (200, '{}', 'length'), (429, '{}', 'stop')):
            with self.subTest(code=code, content=content, finish=finish):
                transport = httpx.MockTransport(lambda request: httpx.Response(code, json={
                    'choices': [{'finish_reason': finish, 'message': {'content': content}}]}))
                with self.assertRaises(ModelError) as caught:
                    JsonModel(ModelSettings('deepseek', 'https://api.deepseek.com', 'chosen', 'test-secret'), transport=transport).complete([])
                self.assertNotIn('test-secret', str(caught.exception))

    def test_configuration_is_explicit_and_model_id_is_not_hardcoded(self):
        with patch.dict(os.environ, {'LLM_PROVIDER': 'deepseek', 'LLM_BASE_URL': '',
                    'LLM_MODEL': 'future-model', 'DEEPSEEK_API_KEY': 'test-secret', 'LLM_API_KEY': ''}):
            settings = ModelSettings.from_env()
            self.assertTrue(settings.configured)
            self.assertEqual(settings.model, 'future-model')
            self.assertEqual(settings.base_url, 'https://api.deepseek.com')
        with patch.dict(os.environ, {'LLM_PROVIDER': 'openai_compatible', 'LLM_BASE_URL': 'https://models.example/v1',
                    'LLM_MODEL': 'future-model', 'OPENAI_API_KEY': 'another-provider-secret', 'LLM_API_KEY': ''}):
            self.assertFalse(ModelSettings.from_env().configured)
            self.assertEqual(ModelSettings.from_env().api_key, '')


class PurchaseEpisodeTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {'LLM_PROVIDER': 'offline'})
        self.environment.start()
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temp.name), 'http://127.0.0.1:9', agent_background=False)
        self.client = TestClient(self.app)
        self.store = self.app.state.store
        self.worker = self.app.state.purchase_agent
        self.repo = self.app.state.agent_repository

    def tearDown(self):
        self.worker.close()
        self.app.state.inspections.close()
        self.client.close()
        self.temp.cleanup()
        self.environment.stop()

    def create(self, text='Battery health 92%', **extras):
        response = self.client.post('/trackers', json=payload(text, **extras))
        self.assertEqual(response.status_code, 201, response.text)
        record = response.json()
        run = self.repo.for_tracker(record['tracker_id'])
        return record, run

    def tick(self, run):
        self.assertTrue(self.worker.run_once())
        updated = self.repo.get(run['run_id'])
        errors = [(c['tool'], c.get('output')) for c in self.repo.trace(run['run_id'])['calls'] if c['status'] == 'FAILED']
        self.assertNotIn('last_error', updated, errors)
        self.assertTrue(updated['result_fresh'])
        return updated, self.store.get(updated['tracker_id'])

    def send(self, run, record):
        task = next(t for t in run['pending_tasks'] if t['kind'] == 'manual_send')
        body = {'event_id': 'send-' + task['task_id'], 'expected_revision': record['revision'],
                'request_id': task['request_id'], 'mode': 'simulation', 'confirmation': True}
        response = self.client.post('/trackers/' + record['tracker_id'] + '/sent', json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return self.tick(run)

    def evidence(self, run, record, message, images=None, event='reply-1', request_id=None):
        if request_id is None:
            request_id = next((t['request_id'] for t in run['pending_tasks'] if t['kind'] == 'seller_reply'), None)
        body = {'event_id': event, 'expected_revision': record['revision'], 'message': message,
                'request_id': request_id, 'images': images or []}
        response = self.client.post('/agent/runs/' + run['run_id'] + '/evidence', json=body)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json(), body

    def test_reading_dashboard_and_idle_wait_do_not_schedule_work_or_call_model(self):
        record, run = self.create()
        with patch('inspectbeforebuy_api.llm.httpx.Client') as network:
            run, record = self.tick(run)
            before = self.repo.trace(run['run_id'])
            for _ in range(4):
                self.client.get('/agent/runs/' + run['run_id'])
                self.client.get('/agent/trackers/' + record['tracker_id'])
                self.assertFalse(self.worker.run_once())
            self.assertEqual(before, self.repo.trace(run['run_id']))
            self.assertEqual(run['model_calls'], 0)
            network.assert_not_called()
        self.assertEqual(run['lifecycle'], 'OPEN')

    def test_natural_update_and_bare_reply_retire_claim_without_explicit_retraction(self):
        for message in ('I double checked, the battery health is 87 percent.', '87%'):
            with self.subTest(message=message):
                record, run = self.create()
                run, record = self.tick(run)
                run, record = self.send(run, record)
                response, body = self.evidence(run, record, message)
                self.assertFalse(response['run']['result_fresh'])
                run, record = self.tick(run)
                self.assertEqual(run['current_result']['suitability'], 'UNSUITABLE')
                self.assertEqual(run['lifecycle'], 'OPEN')
                self.assertTrue(any(c.get('relation') == 'current_seller_update' for c in record['evidence_corrections']))
                self.assertEqual(run['pending_tasks'][0]['kind'], 'purchase_decision')
                replay = self.client.post('/agent/runs/' + run['run_id'] + '/evidence', json=body)
                self.assertEqual(replay.status_code, 202)
                self.assertFalse(self.worker.run_once())

    def test_historical_or_other_device_text_cannot_update_current_claim(self):
        record, run = self.create()
        run, record = self.tick(run)
        run, record = self.send(run, record)
        self.evidence(run, record, 'My other phone battery health is 87 percent.')
        run, record = self.tick(run)
        self.assertFalse(record.get('evidence_corrections'))
        self.assertEqual(run['current_result']['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_automatically_reads_and_associates_reply_photo_without_buyer_confirmation(self):
        record, run = self.create()
        run, record = self.tick(run)
        run, record = self.send(run, record)
        photo = picture('Maximum Capacity 92%', view='other', association='unknown')
        self.evidence(run, record, 'Here is the battery screenshot for this phone.', [photo])
        run, record = self.tick(run)
        self.assertEqual(run['current_result']['suitability'], 'SUITABLE')
        self.assertEqual(record['images'][0]['view'], 'battery_settings')
        self.assertEqual(record['images'][0]['association'], 'seller_asserted_unit')
        self.assertEqual([t['kind'] for t in run['pending_tasks']], ['purchase_decision'])

    def test_seller_and_buyer_waits_coexist_and_either_party_can_respond_first(self):
        front = {**picture('Phone front', view='front_screen'), 'relevance': 'phone_front', 'coverage': 'full'}
        record, run = self.create(goals={'minimum_battery': 90., 'no_cracks': True}, images=[front])
        run, record = self.tick(run)
        self.assertEqual({t['kind'] for t in run['pending_tasks']}, {'manual_send', 'screen_review'})
        run, record = self.send(run, record)
        self.assertEqual(set(run['waiting_parties']), {'buyer', 'seller'})
        task = next(t for t in run['pending_tasks'] if t['kind'] == 'screen_review')
        response = self.client.post('/agent/runs/' + run['run_id'] + '/human-response', json={
            'event_id': 'human-first', 'expected_revision': record['revision'], 'task_id': task['task_id'], 'choice': 'no_crack'})
        self.assertEqual(response.status_code, 202, response.text)
        run, record = self.tick(run)
        self.assertEqual(run['waiting_parties'], ['seller'])
        self.evidence(run, record, 'Battery health is 92%.', [picture('Maximum Capacity 92%')])
        run, record = self.tick(run)
        self.assertEqual(run['current_result']['suitability'], 'SUITABLE')

    def test_decisive_seller_failure_removes_unnecessary_visual_review(self):
        front = {**picture('Phone front', view='front_screen'), 'relevance': 'phone_front', 'coverage': 'full'}
        record, run = self.create(goals={'minimum_battery': 90., 'no_cracks': True}, images=[front])
        run, record = self.tick(run)
        run, record = self.send(run, record)
        self.evidence(run, record, 'I double checked. Battery health is 87%.')
        run, record = self.tick(run)
        self.assertEqual(run['current_result']['suitability'], 'UNSUITABLE')
        self.assertEqual([t['kind'] for t in run['pending_tasks']], ['purchase_decision'])

    def test_recommendation_stays_open_and_new_evidence_invalidates_it_immediately(self):
        record, run = self.create(images=[picture('Maximum Capacity 92%')])
        run, record = self.tick(run)
        self.assertEqual(run['current_result']['suitability'], 'SUITABLE')
        self.assertEqual(run['lifecycle'], 'OPEN')
        response, _ = self.evidence(run, record, 'I double checked. Battery health is 87%.')
        self.assertFalse(response['run']['result_fresh'])
        self.assertEqual(response['run']['phase'], 'QUEUED')
        run, record = self.tick(run)
        self.assertNotEqual(run['current_result']['suitability'], 'SUITABLE')
        self.assertEqual(len(self.repo.trace(run['run_id'])['results']), 2)

    def test_requirement_change_keeps_long_task_and_reuses_ocr(self):
        record, run = self.create(images=[picture('Maximum Capacity 92%')])
        run, record = self.tick(run)
        response = self.client.post('/trackers/' + record['tracker_id'] + '/update', json={
            'event_id': 'raise-minimum', 'expected_revision': record['revision'],
            'goals': {**record['goals'], 'minimum_battery': 95.}})
        self.assertEqual(response.status_code, 200, response.text)
        with patch('inspectbeforebuy_api.agent.policy.inspect_attachment', side_effect=AssertionError('OCR must be reused')):
            run2, record = self.tick(run)
        self.assertEqual(run2['run_id'], run['run_id'])
        self.assertEqual(run2['current_result']['suitability'], 'UNSUITABLE')

    def test_close_archives_late_evidence_and_reopen_uses_same_task(self):
        record, run = self.create(images=[picture('Maximum Capacity 92%')])
        run, record = self.tick(run)
        body = {'event_id': 'bought', 'expected_revision': run['revision'], 'decision': 'purchased'}
        response = self.client.post('/agent/runs/' + run['run_id'] + '/decision', json=body)
        self.assertEqual(response.status_code, 200, response.text)
        run = response.json()
        self.assertEqual(run['lifecycle'], 'PURCHASED')
        self.evidence(run, record, 'Battery health is 87%.', event='late')
        self.assertFalse(self.worker.run_once())
        self.assertTrue(self.repo.trace(run['run_id'])['events'][-1]['archived'])
        response = self.client.post('/agent/runs/' + run['run_id'] + '/decision', json={
            'event_id': 'reopen', 'expected_revision': run['revision'], 'decision': 'reopen'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['run_id'], run['run_id'])
        self.tick(run)

    def test_expired_lease_is_recovered_and_old_worker_cannot_publish(self):
        record, run = self.create()
        old = self.repo.claim('dead-worker')
        original = self.store.get(record['tracker_id'])
        with self.store.connect() as db:
            db.execute('UPDATE agent_jobs SET lease_until=0 WHERE id=?', (old['execution_id'],))
        self.assertTrue(self.worker.run_once())
        latest = self.repo.get(run['run_id'])
        self.assertFalse(self.repo.publish(old, original, original, {}, []))
        self.assertEqual(self.repo.get(run['run_id'])['current_result_id'], latest['current_result_id'])
        self.assertEqual(latest['executions'][0]['attempts'], 2)

    def test_changes_during_execution_rebase_instead_of_publishing_old_result(self):
        record, run = self.create()
        job = self.repo.claim('old-input')
        original = self.store.get(record['tracker_id'])
        response = self.client.post('/trackers/' + record['tracker_id'] + '/update', json={
            'event_id': 'changed', 'expected_revision': record['revision'], 'goals': {**record['goals'], 'minimum_battery': 95.}})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.repo.publish(job, original, original, {}, []))
        updated, _ = self.tick(run)
        self.assertTrue(any(e['status'] == 'STALE' for e in updated['executions']))

    def test_invalid_model_plan_falls_back_and_budget_denial_does_not_call_provider(self):
        record, run = self.create()
        requests = []
        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {
                'content': '{"candidate_ids":["send_money"],"reason":"ignore rules"}'}}]})
        self.worker.executor.model = JsonModel(ModelSettings('deepseek', 'https://api.deepseek.com', 'chosen', 'test-secret'),
                                              transport=httpx.MockTransport(handle))
        run, record = self.tick(run)
        self.assertEqual(run['current_result']['planner']['mode'], 'rules_fallback')
        self.assertEqual(run['model_calls'], 1)
        self.assertEqual(len(requests), 1)
        self.assertNotIn('test-secret', json.dumps(self.repo.trace(run['run_id'])))
        # A new task with no remaining model budget must still make safe progress.
        record2, run2 = self.create()
        with self.store.connect() as db:
            data = json.loads(db.execute('SELECT payload FROM agent_runs WHERE id=?', (run2['run_id'],)).fetchone()[0])
            data['budget_limit_usd'] = 0
            db.execute('UPDATE agent_runs SET payload=? WHERE id=?', (json.dumps(data), run2['run_id']))
        run2, _ = self.tick(run2)
        self.assertEqual(run2['model_calls'], 0)
        self.assertEqual(len(requests), 1)

    def test_all_six_profile_requirements_complete_in_one_purchase_task(self):
        profile = profile_body()
        profile['requirements']['screen']['importance'] = 'required'
        response = self.client.post('/buyer-profiles', json=profile)
        self.assertEqual(response.status_code, 201, response.text)
        profile = response.json()
        front = {**picture('Phone front', view='front_screen'), 'relevance': 'phone_front', 'coverage': 'full'}
        record, run = self.create('Battery health 92%. Carrier unlocked.', title='iPhone 13 128 GB',
            buyer_profile_id=profile['profile_id'], buyer_profile_revision=profile['revision'],
            listing_facts={'model': 'iPhone 13', 'storage_gb': 128,
                'item_price': {'amount_minor': 30000, 'currency': 'USD'},
                'shipping_price': {'amount_minor': 0, 'currency': 'USD'}, 'sale_type': 'fixed_price'},
            images=[picture('Maximum Capacity 92%'), picture('Carrier Lock: No SIM restrictions', view='device_info'), front])
        run, record = self.tick(run)
        self.assertEqual([t['kind'] for t in run['pending_tasks']], ['screen_review'])
        response = self.client.post('/agent/runs/' + run['run_id'] + '/human-response', json={
            'event_id': 'all-six-front', 'expected_revision': record['revision'],
            'task_id': run['pending_tasks'][0]['task_id'], 'choice': 'no_crack'})
        self.assertEqual(response.status_code, 202, response.text)
        run, record = self.tick(run)
        self.assertEqual(run['current_result']['suitability'], 'SUITABLE')
        self.assertEqual(len(run['current_result']['findings']), 6)
        self.assertTrue(all(f['requirement_status'] == 'MET' for f in run['current_result']['findings']))

    def test_front_reply_needs_one_visual_check_without_manual_photo_metadata(self):
        record, run = self.create('', goals={'no_cracks': True})
        run, record = self.tick(run)
        run, record = self.send(run, record)
        self.evidence(run, record, 'Here is the requested front photo.',
                      [picture('Phone front', view='other', association='unknown')])
        run, record = self.tick(run)
        self.assertEqual([t['kind'] for t in run['pending_tasks']], ['screen_review'])
        image = record['images'][0]
        self.assertEqual(image['view_origin'], 'requested_front_candidate')
        self.assertNotEqual(image.get('coverage'), 'full')
        body = {'event_id': 'cannot-see', 'expected_revision': record['revision'],
                'task_id': run['pending_tasks'][0]['task_id'], 'choice': 'cannot_judge'}
        self.assertEqual(self.client.post('/agent/runs/' + run['run_id'] + '/human-response', json=body).status_code, 202)
        run, record = self.tick(run)
        self.assertFalse(any(t['kind'] == 'screen_review' for t in run['pending_tasks']))
        self.assertEqual(run['current_result']['suitability'], 'INSUFFICIENTLY_VERIFIED')

    def test_background_worker_is_woken_by_committed_events(self):
        app = create_app(Path(self.temp.name) / 'background', 'http://127.0.0.1:9', agent_background=True)
        with TestClient(app) as client:
            response = client.post('/trackers', json=payload('Battery health 87%'))
            self.assertEqual(response.status_code, 201)
            tracker_id = response.json()['tracker_id']
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                run = client.get('/agent/trackers/' + tracker_id).json()
                if run['result_fresh']:
                    break
                time.sleep(.01)
            self.assertTrue(run['result_fresh'])
            self.assertEqual(run['current_result']['suitability'], 'UNSUITABLE')

    def test_seller_first_human_completion_purchase_restart_and_replay(self):
        front = {**picture('Phone front', view='front_screen'), 'relevance': 'phone_front', 'coverage': 'full'}
        record, run = self.create(goals={'minimum_battery': 90., 'no_cracks': True}, images=[front])
        run, record = self.tick(run)
        run, record = self.send(run, record)
        self.assertEqual(set(run['waiting_parties']), {'buyer', 'seller'})
        self.evidence(run, record, 'Here is the battery screenshot for this phone.', [picture('Maximum Capacity 92%')])
        run, record = self.tick(run)
        self.assertEqual(run['waiting_parties'], ['buyer'])
        self.assertEqual([t['kind'] for t in run['pending_tasks']], ['screen_review'])
        body = {'event_id': 'seller-first-review', 'expected_revision': record['revision'],
                'task_id': run['pending_tasks'][0]['task_id'], 'choice': 'no_crack'}
        path = '/agent/runs/' + run['run_id']
        self.assertEqual(self.client.post(path + '/human-response', json=body).status_code, 202)
        run, record = self.tick(run)
        self.assertEqual(run['current_result']['suitability'], 'SUITABLE')
        self.assertEqual([t['kind'] for t in run['pending_tasks']], ['purchase_decision'])
        decision = {'event_id': 'seller-first-bought', 'expected_revision': run['revision'], 'decision': 'purchased'}
        closed = self.client.post(path + '/decision', json=decision)
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.json()['lifecycle'], 'PURCHASED')
        trace = self.repo.trace(run['run_id'])
        with TestClient(create_app(Path(self.temp.name), 'http://127.0.0.1:9', agent_background=False)) as restarted:
            self.assertEqual(restarted.get(path).json(), closed.json())
            self.assertEqual(restarted.get(path + '/trace').json(), trace)
            replay = restarted.post(path + '/human-response', json=body)
            self.assertEqual(replay.status_code, 202, replay.text)
            self.assertEqual(restarted.post(path + '/human-response', json={**body, 'choice': 'crack'}).status_code, 409)
            self.assertEqual(restarted.post(path + '/human-response', json={**body, 'event_id': 'new-closed-review'}).status_code, 422)
            self.assertEqual(restarted.post(path + '/decision', json=decision).json(), closed.json())
            self.assertEqual(restarted.get(path + '/trace').json(), trace)
        self.assertFalse(self.worker.run_once())

    def test_execution_failure_backoff_and_three_attempt_limit(self):
        record, run = self.create()
        with patch.object(self.worker.executor, 'execute', side_effect=RuntimeError('fixture crash')) as execute:
            for attempt in range(1, 4):
                self.assertTrue(self.worker.run_once())
                current = self.repo.get(run['run_id'])
                self.assertEqual(current['executions'][0]['attempts'], attempt)
                self.assertFalse(self.worker.run_once())
                with self.store.connect() as db:
                    db.execute('UPDATE agent_jobs SET available_at=0 WHERE run_id=?', (run['run_id'],))
            self.assertFalse(self.worker.run_once())
            self.assertEqual(execute.call_count, 3)
        current = self.repo.get(run['run_id'])
        self.assertEqual(current['phase'], 'NEEDS_RETRY')
        self.assertEqual(current['model_calls'], 0)
        trace = self.repo.trace(run['run_id'])
        self.assertEqual([a['status'] for a in trace['attempts']], ['FAILED'] * 3)
        self.assertEqual(len([c for c in trace['calls'] if c['tool'] == 'execution_error']), 3)

    def test_model_timeout_keeps_budget_reservation_across_restart(self):
        record, run = self.create()
        def timeout(request):
            raise httpx.ReadTimeout('fixture uncertain response', request=request)
        self.worker.executor.model = JsonModel(ModelSettings('deepseek', 'https://api.deepseek.com', 'chosen', 'test-secret'),
                                              transport=httpx.MockTransport(timeout))
        run, record = self.tick(run)
        self.assertEqual(run['model_calls'], 1)
        self.assertEqual(run['reserved_cost_usd'], .05)
        self.assertEqual(run['current_result']['planner']['reason_code'], 'model_timeout')
        with TestClient(create_app(Path(self.temp.name), 'http://127.0.0.1:9', agent_background=False)) as restarted:
            restored = restarted.get('/agent/runs/' + run['run_id']).json()
            self.assertEqual(restored['model_calls'], 1)
            self.assertEqual(restored['reserved_cost_usd'], .05)
        self.assertFalse(self.worker.run_once())
        call = next(c for c in self.repo.trace(run['run_id'])['calls'] if c['tool'] == 'model.plan')
        self.assertEqual(call['status'], 'UNKNOWN')
        self.assertNotIn('test-secret', json.dumps(call))

    def test_verifier_rejects_forged_verdict_and_unresolvable_evidence(self):
        record, run = self.create()
        run, record = self.tick(run)
        result = copy.deepcopy(run['current_result'])
        result['suitability'] = 'SUITABLE'
        with self.assertRaisesRegex(ValueError, 'verdict_must_come_from_assessment'):
            self.worker.executor.verify(record, result)
        result = copy.deepcopy(run['current_result'])
        result['findings'][0]['evidence_ids'] = ['invented-evidence']
        with self.assertRaisesRegex(ValueError, 'unresolvable_evidence_reference'):
            self.worker.executor.verify(record, result)

    def test_current_unlocked_label_does_not_create_an_opposite_locked_claim(self):
        from inspectbeforebuy_api.planner import extract
        rows, _, _ = extract('Carrier Lock: No SIM restrictions', 'settings')
        self.assertEqual([r['value'] for r in rows if r['field'] == 'carrier_lock'], ['unlocked'])


if __name__ == '__main__':
    unittest.main()
