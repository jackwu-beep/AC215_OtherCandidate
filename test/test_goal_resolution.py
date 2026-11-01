import copy
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from inspectbeforebuy_api.agent.resolution import apply_proposal, scaffold
from inspectbeforebuy_api.evidence import active_rows
from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.semantic_verifier import sha, validate_response
from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
from test.agent_helpers import payload, picture


REAL_REPLY = 'Hello,\n\nAll devices come at a minimum battery health of 80% and above.'


class GoalResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.adapter = PurchaseAgentAdapter(Path(self.temp.name))
        self.case = self.adapter.start_case(payload())
        self.adapter.advance(self.case)
        self.assertNotIn('last_error', self.state()['run'])
        self.send()

    def tearDown(self):
        self.adapter.close()
        self.temp.cleanup()

    def state(self):
        return self.adapter.observe(self.case)

    def send(self):
        state = self.state()
        task = next(t for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send')
        self.adapter.apply_event(self.case, {'kind': 'sent', 'actor': 'simulated_buyer', 'payload': {
            'event_id': 'send-' + task['request_id'], 'expected_revision': state['record']['revision'],
            'request_id': task['request_id'], 'mode': 'simulation', 'confirmation': True}})
        self.adapter.advance(self.case)

    def reply(self, text, event='reply-1', images=None):
        state = self.state()
        task = next((t for t in state['run']['pending_tasks'] if t['kind'] == 'seller_reply'), {})
        envelope = {'kind': 'seller_evidence', 'actor': 'simulated_seller', 'payload': {
            'event_id': event, 'expected_revision': state['record']['revision'], 'request_id': task.get('request_id'),
            'message': text, 'images': images or []}}
        self.adapter.apply_event(self.case, envelope)
        self.adapter.advance(self.case)
        self.assertNotIn('last_error', self.state()['run'])
        return self.state(), envelope

    def test_real_reply_opens_both_paths_without_inventing_selected_unit_value(self):
        state, _ = self.reply(REAL_REPLY)
        result = state['run']['current_result']
        self.assertEqual(result['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertIsNone(result['findings'][0]['declared_value'])
        resolution = result['resolution']
        self.assertFalse(resolution['closure_eligible'])
        self.assertEqual({p['route'] for p in resolution['paths']}, {'inspect_unit', 'select_matching_unit'})
        self.assertEqual(resolution['inventory_hypothesis']['status'], 'HYPOTHESIS')
        self.assertEqual(state['record']['context']['inventory'], 'single')
        task = next(t for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send')
        self.assertIn('90%', task['text'])
        self.assertIn('select and guarantee', task['text'])
        self.assertIn('same option', task['text'])
        self.assertIn('Battery Health', task['text'])
        self.assertTrue(task['text'].startswith('Thanks.'))
        self.assertLess(len(task['text'].split()), 50)
        self.assertEqual(state['run']['model_calls'], 0)
        self.assertEqual(sum(bool(r['sent_at']) for r in state['record']['requests']), 1)

    def test_chinese_inventory_minimum_is_not_exact_measurement_or_failure(self):
        state, _ = self.reply('所有手机电池健康度至少80%以上。')
        self.assertEqual(state['run']['current_result']['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertFalse([c for c in active_rows(state['record']['claims'], state['record']) if c['field'] == 'battery_capacity_pct'])
        self.assertIn('manual_send', [t['kind'] for t in state['run']['pending_tasks']])

    def test_only_explicit_exclusion_of_both_paths_allows_stop_recommendation(self):
        self.reply(REAL_REPLY)
        self.send()
        state, _ = self.reply('We cannot check individual units. We cannot select or guarantee a unit with 90% battery health.', 'reply-2')
        result = state['run']['current_result']
        self.assertTrue(result['resolution']['closure_eligible'])
        self.assertEqual(result['resolution']['state'], 'EXHAUSTED')
        self.assertEqual([t['kind'] for t in state['run']['pending_tasks']], ['purchase_decision'])
        self.assertEqual(state['run']['lifecycle'], 'OPEN')
        self.assertNotEqual(result['suitability'], 'SUITABLE')

    def test_chinese_explicit_exclusions_allow_stop(self):
        self.reply('所有手机电池健康度至少80%以上。')
        state, _ = self.reply('无法检查每台手机。不能保证90%以上的手机。', 'reply-2')
        self.assertTrue(state['run']['current_result']['resolution']['closure_eligible'])

    def test_one_refusal_is_not_closure_or_a_reason_to_repeat_it(self):
        self.reply(REAL_REPLY)
        state, _ = self.reply('We cannot check individual units.', 'reply-2')
        resolution = state['run']['current_result']['resolution']
        self.assertFalse(resolution['closure_eligible'])
        question = next(t['text'] for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send')
        self.assertNotIn('Can you check', question)
        self.assertIn('select and guarantee', question)

    def test_no_answer_and_message_limit_pause_instead_of_pretending_exhaustion(self):
        self.reply(REAL_REPLY)
        self.send()
        state, _ = self.reply('Thanks for your interest.', 'reply-2')
        self.assertFalse(state['run']['current_result']['resolution']['closure_eligible'])
        self.assertEqual([t['kind'] for t in state['run']['pending_tasks']], ['investigation_review'])
        self.assertEqual(state['run']['lifecycle'], 'OPEN')

    def test_refused_screenshot_is_not_requested_again(self):
        self.reply(REAL_REPLY)
        state, _ = self.reply('I cannot provide a battery screenshot.', 'reply-2')
        text = next(t['text'] for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send')
        self.assertNotIn('please attach', text)
        self.assertNotIn('would you mind sharing', text)
        self.assertIn('I still need unit-specific evidence', text)

    def test_new_reading_and_image_reenter_assessment_and_allow_purchase(self):
        self.reply(REAL_REPLY)
        self.send()
        state, _ = self.reply('This phone battery health is 92%.', 'reply-2', [picture('Maximum Capacity 92%')])
        self.assertEqual(state['run']['current_result']['suitability'], 'SUITABLE')
        self.assertEqual([t['kind'] for t in state['run']['pending_tasks']], ['purchase_decision'])

    def test_repeated_event_restart_and_idle_do_not_send_or_call(self):
        before, event = self.reply(REAL_REPLY)
        trace = self.adapter.export_trace(self.case)
        self.adapter.apply_event(self.case, event)
        self.adapter.restart(self.case)
        self.adapter.advance(self.case)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.adapter.export_trace(self.case), trace)
        self.assertEqual(sum(r['status'] == 'DRAFT' for r in before['record']['requests']), 1)

    def test_new_information_can_reopen_explicitly_excluded_path(self):
        self.reply(REAL_REPLY)
        self.reply('We cannot check individual units. We cannot guarantee 90% battery health.', 'reply-2')
        state, _ = self.reply('We can now check individual units.', 'reply-3')
        self.assertFalse(state['run']['current_result']['resolution']['closure_eligible'])
        self.assertIn('manual_send', [t['kind'] for t in state['run']['pending_tasks']])

    def test_model_can_add_grounded_novel_route_but_cannot_close_or_change_target(self):
        state, _ = self.reply(REAL_REPLY)
        record = copy.deepcopy(state['record'])
        proposal = {'schema_version': 'goal-resolution-v2', 'questions': [{'field': 'battery_capacity_pct',
            'question': 'Could you reserve a matching unit until its evidence is available?',
            'source_id': record['replies'][-1]['reply_id'], 'quote': 'All devices', 'route': 'reserve_pending_evidence'}], 'reason': 'Alternative progress path'}
        reviewed = apply_proposal(record, scaffold(record), proposal)
        self.assertIn('battery_capacity_pct:reserve_pending_evidence', [p['path_id'] for p in reviewed['paths']])
        self.assertFalse(reviewed['closure_eligible'])
        self.assertEqual(record['goals']['minimum_battery'], 90)
        proposal['closure_eligible'] = True
        with self.assertRaises(ValueError):
            apply_proposal(record, scaffold(record), proposal)

    def test_mock_model_strategy_and_dag_fit_three_call_round(self):
        calls = []
        def handle(request):
            messages = json.loads(request.content)['messages']
            system = messages[0]['content']
            calls.append(system)
            if 'goal-resolution-v2' in system:
                body = json.loads(messages[1]['content'])
                reply = body['replies'][-1]
                data = {'schema_version': 'goal-resolution-v2', 'questions': [{'field': 'battery_capacity_pct',
                    'question': 'Could you reserve a matching unit until its evidence is available?',
                    'source_id': reply['reply_id'], 'quote': 'All devices', 'route': 'reserve_pending_evidence'}], 'reason': 'Alternative progress path'}
            elif system.startswith('Produce an executable'):
                data = json.loads(system.split('Example: ', 1)[1])
            else:
                data = {'schema_version': 'semantic-verifier-v2', 'source_sha256': sha(REAL_REPLY), 'reason': 'Stock floor; no selected measurement',
                    'facts': [{'field': 'battery_capacity_pct', 'value': 80, 'quote': REAL_REPLY, 'number_quote': '80%',
                        'unit': 'unknown', 'time': 'current', 'certainty': 'asserted', 'support': 'SUPPORTED'}]}
            return httpx.Response(200, headers={'x-request-id': 'mock-resolution-' + str(len(calls))}, json={
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(data)}}],
                'usage': {'prompt_tokens': 1, 'completion_tokens': 1}})
        self.adapter.app.state.purchase_agent.executor.model = JsonModel(
            ModelSettings('deepseek', 'https://fixture.invalid', 'fixture-model', 'fixture-secret'), transport=httpx.MockTransport(handle))
        state, _ = self.reply(REAL_REPLY)
        self.assertEqual(len(calls), 3)
        self.assertEqual(state['run']['current_result']['resolution']['mode'], 'model_proposal')
        self.assertEqual(state['run']['current_result']['planner']['mode'], 'model')
        self.assertIn('reserve_pending_evidence', str(state['run']['current_result']['resolution']['paths']))
        self.assertIsNone(state['run']['current_result']['findings'][0]['declared_value'])
        self.adapter.advance(self.case)
        self.assertEqual(len(calls), 3)
        self.send()
        self.assertEqual(len(calls), 3)
        self.assertEqual([t['kind'] for t in self.state()['run']['pending_tasks']], ['seller_reply'])

    def test_questions_or_historical_denials_cannot_close_paths(self):
        self.reply(REAL_REPLY)
        for index, text in enumerate(('We cannot check individual units? We cannot guarantee 90% battery health?',
                'Last year we cannot check individual units. Previously we cannot guarantee 90% battery health.')):
            state, _ = self.reply(text, 'uncertain-' + str(index))
            self.assertFalse(state['run']['current_result']['resolution']['closure_eligible'])

    def test_model_cannot_turn_inventory_floor_into_an_exact_offered_measurement(self):
        review = {'schema_version': 'semantic-verifier-v2', 'source_sha256': sha(REAL_REPLY), 'reason': 'Incorrect exact reading',
            'facts': [{'field': 'battery_capacity_pct', 'value': 80, 'quote': REAL_REPLY, 'number_quote': '80%',
                'unit': 'offered', 'time': 'current', 'certainty': 'asserted', 'support': 'SUPPORTED'}]}
        with self.assertRaisesRegex(ValueError, 'non_exact_measurement'):
            validate_response(review, {'message': REAL_REPLY})

    def test_failed_current_unit_does_not_rule_out_other_inventory(self):
        self.reply(REAL_REPLY)
        state, _ = self.reply('This phone battery health is 87%.', 'reply-2')
        result = state['run']['current_result']
        self.assertEqual(result['suitability'], 'UNSUITABLE')
        self.assertFalse(result['resolution']['closure_eligible'])
        self.assertEqual(result['resolution']['paths'][0]['status'], 'CURRENT_UNIT_RULED_OUT')
        text = next(t['text'] for t in state['run']['pending_tasks'] if t['kind'] == 'manual_send')
        self.assertIn('select and guarantee', text)
        self.assertNotIn('Can you check', text)


if __name__ == '__main__':
    unittest.main()
