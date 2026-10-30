import copy
import json
import unittest

from inspectbeforebuy_api.purchase_pipeline import case_id
from inspectbeforebuy_api.research_sources import FixtureSources, source_card
from test import test_investigator as fixtures

ScriptModel, check, payload, proposal, reviewed = fixtures.ScriptModel, fixtures.check, fixtures.payload, fixtures.proposal, fixtures.reviewed


class UnifiedPurchaseTests(unittest.TestCase):
    def test_readonly_echo_repair_is_lossless_and_rejects_forged_status(self):
        from contracts.investigation import InvestigationDecision
        from inspectbeforebuy_api.investigation_reconciliation import parse_received
        from inspectbeforebuy_api.investigator import assess
        self.create()
        record = self.current()
        self.engine.apply(record, InvestigationDecision.model_validate(proposal(checks=[check()])))
        assess(record)
        row = next(iter(record['checks'].values()))
        received = proposal(checks=[copy.deepcopy(row)])
        original = copy.deepcopy(received)
        parsed, repairs = parse_received(received, record)
        self.assertEqual(received, original)
        self.assertEqual(len(repairs), 3)
        self.assertEqual(parsed.checks[0].attribute, row['attribute'])
        received['checks'][0]['requirement_status'] = 'UNKNOWN'
        with self.assertRaises(ValueError):
            parse_received(received, record)

    def test_external_handoff_waits_without_an_empty_extra_model_turn(self):
        self.create()
        self.engine.model = ScriptModel([proposal(checks=[check()], actions=[{'tool': 'prepare_seller_question',
            'params': {'check_attributes': ['recording_minutes'], 'question': 'Could you send the actual unit recording test?'}}], disposition='CONTINUE')])
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'WAITING')
        self.assertEqual(len(self.engine.model.calls), 1)
        self.assertFalse(self.engine.run_once())

    def test_media_boundary_distinguishes_requested_raw_from_negated_alternative(self):
        from inspectbeforebuy_api.investigator import unsupported_photo_request
        self.assertTrue(unsupported_photo_request('Could you send an original ARW file?'))
        for text in ['Send a JPEG rather than ARW.', 'Please do not send an ARW file; send a JPEG screenshot.', 'A screenshot, not RAW files.']:
            self.assertFalse(unsupported_photo_request(text))

    def test_unsupported_raw_request_returns_feedback_and_accepts_supported_repair(self):
        data = payload()
        data['evidence'] = []
        self.create(data)
        def repaired(messages):
            state = json.loads(messages[-1]['content'])
            self.assertIn('RAW', state['review_feedback']['action_errors'][0]['reason'])
            return proposal(actions=[{'tool': 'prepare_seller_question', 'params': {
                'check_attributes': ['recording_minutes'], 'question': 'Could you send a screenshot of the actual unit recording test?'}}], disposition='WAIT')
        self.engine.model = ScriptModel([proposal(checks=[check()], actions=[{'tool': 'prepare_seller_question', 'params': {
            'check_attributes': ['recording_minutes'], 'question': 'Could you send an original ARW file?'}}], disposition='CONTINUE'), repaired])
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'WAITING')
        self.assertEqual(len(self.current()['pending_tasks']), 1)
        self.assertIn('screenshot', self.current()['pending_tasks'][0]['text'])

    def test_expanded_question_supersedes_covered_pending_draft(self):
        self.create()
        self.engine.model = ScriptModel([
            proposal(checks=[check()], actions=[{'tool': 'prepare_seller_question', 'params': {
                'check_attributes': ['recording_minutes'], 'question': 'Could you confirm recording time?'}},
                {'tool': 'search_knowledge', 'params': {'query': 'camera sensor inspection'}}], disposition='CONTINUE'),
            proposal(checks=[check('sensor_condition', None)], actions=[{'tool': 'prepare_seller_question', 'params': {
                'check_attributes': ['recording_minutes', 'sensor_condition'],
                'question': 'Could you confirm recording time and send a sensor test image?'}}], disposition='WAIT')])
        self.engine.run_once()
        self.assertEqual(len(self.current()['pending_tasks']), 1)
        self.assertEqual(len(self.current()['task_history']), 1)
        self.assertEqual(len(self.current()['pending_tasks'][0]['check_ids']), 2)

    def test_replanned_message_replaces_draft_and_cannot_replay_obsolete_cached_text(self):
        data = payload()
        data['evidence'] = []
        self.create(data)
        def question(text, disposition, initial=False):
            actions = [{'tool': 'prepare_seller_question', 'params': {'check_attributes': ['recording_minutes'], 'question': text}}]
            if disposition == 'CONTINUE':
                actions.append({'tool': 'search_knowledge', 'params': {'query': 'camera recording methods'}})
            return proposal(checks=[check()] if initial else [], actions=actions, disposition=disposition)
        self.engine.model = ScriptModel([
            question('Could you send the recording screen?', 'CONTINUE', True),
            question('Could you send the actual unit recording test?', 'CONTINUE'),
            question('Could you send the recording screen?', 'WAIT')])
        self.engine.run_once()
        current = self.current()
        self.assertEqual(current['status'], 'WAITING')
        self.assertEqual(len(current['pending_tasks']), 1)
        self.assertIn('recording screen', current['pending_tasks'][0]['text'])
        self.assertEqual(len(current['task_history']), 2)
        self.assertTrue(all(t['status'] == 'STALE' for t in current['task_history']))

    def test_invalid_action_feedback_returns_to_next_planner_without_losing_valid_draft(self):
        data = payload()
        data['evidence'] = []
        self.create(data)
        def repair(messages):
            state = json.loads(messages[-1]['content'])
            self.assertTrue(state['review_feedback']['action_errors'])
            self.assertEqual(len(state['pending_tasks']), 1)
            return proposal(disposition='WAIT')
        self.engine.model = ScriptModel([proposal(checks=[check()], actions=[
            {'tool': 'prepare_seller_question', 'params': {'check_attributes': ['recording_minutes'],
                'question': 'Could you confirm the recording time of this unit?'}},
            {'tool': 'request_human_check', 'params': {'check_ids': [], 'question': 'Check everything',
                'choices': ['Will check', 'Skip']}}], disposition='CONTINUE'), repair])
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'WAITING')
        self.assertEqual(len(self.current()['pending_tasks']), 1)
        self.assertFalse(self.current()['action_feedback'])

    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def test_review_omission_returns_to_planner_and_persists_across_rounds(self):
        data = payload()
        self.create(data)
        def repair(messages):
            state = json.loads(messages[-1]['content'])
            self.assertIn('weather sealing', state['review_feedback']['reason'])
            return proposal(checks=[check('weather_sealing', None)], actions=[{
                'tool': 'prepare_seller_question', 'params': {'check_attributes': ['weather_sealing'],
                    'question': 'Has this body had water damage or repairs?'}}], disposition='WAIT')
        self.engine.model = ScriptModel([proposal(checks=[check()]),
            reviewed(coverage_complete=False, reason='Investigate weather sealing before recommending.'), repair])
        self.engine.run_once()
        current = self.current()
        self.assertEqual(current['status'], 'WAITING')
        self.assertEqual(len(self.engine.model.calls), 3)
        self.assertEqual({c['attribute'] for c in current['checks'].values()}, {'recording_minutes', 'weather_sealing'})
        self.assertEqual(len(current['pending_tasks']), 1)
        self.assertFalse(current['result']['coverage_reviewed'])
        self.assertEqual(len(current['review_history']), 1)
        trace = self.engine.repo.trace(current['case_id'])
        self.assertTrue(any(c['tool'] == 'review_returned_to_planner' for c in trace['calls']))
        self.assertFalse(self.engine.run_once())

    def test_repeated_rejection_stops_at_three_without_resetting_feedback(self):
        self.create()
        self.engine.model = ScriptModel([proposal(checks=[check()]), reviewed(coverage_complete=False), proposal()])
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'NEEDS_CONTINUATION')
        self.assertFalse(self.current()['result_fresh'])
        self.assertIn('review_feedback', self.current())
        self.assertEqual(len(self.engine.model.calls), 3)
        self.engine.model = ScriptModel([reviewed()])
        self.engine.repo.resume(self.record['case_id'], 1, 'continue-review')
        self.engine.run_once()
        self.assertEqual(len(self.engine.repo.trace(self.record['case_id'])['model_requests']), 4)
        self.assertEqual(self.current()['status'], 'COMPLETE')

    def test_source_risk_becomes_new_check_then_unsent_question_in_each_category(self):
        for category, attribute, line in [('phone', 'repair_history', 'Replacement parts need inspection.'),
                ('camera', 'sensor_condition', 'Inspect the sensor for scratches.'),
                ('computer', 'installed_memory', 'Check the installed memory modules.')]:
            data = payload()
            data['product'].update(category=category, model='generic-' + category)
            data['intent']['requirements'] = []
            data['evidence'] = []
            self.create(data, category)
            self.engine.sources = FixtureSources([{'url': 'https://example.test/' + category, 'text': line, 'category': category}])
            def first(messages):
                return proposal(actions=[{'tool': 'search_knowledge', 'params': {'query': category + ' used inspection'}}], disposition='CONTINUE')
            def after_source(messages):
                state = json.loads(messages[-1]['content'])
                source = next(iter(state['sources'].values()))
                self.assertIn(line, source['text'])
                row = {**check(attribute, None), 'origin': 'source', 'source_ids': [source['source_id']]}
                return proposal(checks=[row], actions=[{'tool': 'prepare_seller_question', 'params': {
                    'check_attributes': [attribute], 'question': 'Could you provide evidence of the actual item condition?'}}], disposition='WAIT')
            self.engine.model = ScriptModel([first, after_source])
            self.engine.run_once()
            current = self.current()
            self.assertEqual(current['last_error'], None)
            self.assertEqual(next(iter(current['checks'].values()))['attribute'], attribute)
            self.assertEqual(len(current['pending_tasks']), 1)
            self.assertTrue(current['pending_tasks'][0]['requires_explicit_send_approval'])
            self.assertNotEqual(current['result']['suitability'], 'SUITABLE')

    def test_unknown_or_ambiguous_action_binding_does_not_invent_a_check(self):
        self.create()
        self.engine.model = ScriptModel([proposal(checks=[check()], actions=[{
            'tool': 'prepare_seller_question', 'params': {'check_attributes': ['nonexistent'],
                'question': 'Could you check this item?'}}], disposition='WAIT')])
        self.engine.run_once()
        self.assertEqual(self.current()['pending_tasks'], [])
        self.assertEqual(len(self.current()['checks']), 1)

    def test_initial_retrieval_uses_one_common_policy_before_first_model_decision(self):
        data = payload()
        data.update(initial_retrieval=True, evidence=[])
        self.engine.sources = FixtureSources([{'url': 'https://example.test/manual', 'text': 'Inspect the body for water damage.'}])
        self.create(data)
        def decision(messages):
            state = json.loads(messages[-1]['content'])
            self.assertTrue(state['web_retrieval'])
            self.assertTrue(state['sources'])
            return proposal(disposition='WAIT')
        self.engine.model = ScriptModel([decision])
        self.engine.run_once()
        self.assertTrue(self.current()['initial_retrieval_done'])
        self.assertEqual(self.current()['counters'], {'search_requests': 1, 'read_requests': 1})
        calls = list(self.engine.sources.calls)
        self.assertFalse(self.engine.run_once())
        self.assertEqual(calls, self.engine.sources.calls)

    def test_goal_controller_does_not_stop_search_before_results_reach_planner(self):
        data = payload()
        data['evidence'] = [{'evidence_id': 'seller', 'attribute': 'seller_reply', 'value': None,
            'kind': 'seller_statement', 'text': 'All our units record for at least 10 minutes.', 'subject': 'unit-a'}]
        self.create(data)
        self.engine.sources = FixtureSources([{'url': 'https://example.test/camera', 'category': 'camera',
            'text': 'Check overheating before a long recording.'}])
        def after_search(messages):
            state = json.loads(messages[-1]['content'])
            self.assertTrue(state['sources'])
            return proposal(checks=[check('thermal_stability', None)], disposition='WAIT')
        self.engine.model = ScriptModel([proposal(checks=[check()], actions=[{'tool': 'search_knowledge',
            'params': {'query': 'camera recording limits'}}], disposition='CONTINUE'), after_search])
        self.engine.run_once()
        self.assertEqual(len(self.engine.model.calls), 2)
        self.assertIn('thermal_stability', {c['attribute'] for c in self.current()['checks'].values()})

    def test_public_community_body_reaches_planner_without_becoming_unit_fact(self):
        class PublicSources(FixtureSources):
            def search_community(self, query, category=''):
                return {'candidates': [{'url': self.rows[0]['url'], 'evidence_scope': 'community_anecdote'}]}
        self.engine.sources = PublicSources([{'url': 'https://forum.test/topic', 'text': 'Inspect the sensor for scratches.'}])
        data = payload()
        data.update(evidence=[])
        data['intent']['requirements'] = []
        self.create(data)
        def investigate(messages):
            state = json.loads(messages[-1]['content'])
            source = next(iter(state['sources'].values()))
            self.assertEqual(source['evidence_scope'], 'community_anecdote')
            return proposal(checks=[{**check('sensor_condition', None), 'origin': 'source', 'source_ids': [source['source_id']]}],
                actions=[{'tool': 'prepare_seller_question', 'params': {'check_attributes': ['sensor_condition'],
                    'question': 'Could you share an image showing the sensor condition?'}}], disposition='WAIT')
        self.engine.model = ScriptModel([
            proposal(actions=[{'tool': 'search_community', 'params': {'query': 'camera owners'}}], disposition='CONTINUE'),
            proposal(actions=[{'tool': 'read_source', 'params': {'url': 'https://forum.test/topic'}}], disposition='CONTINUE'), investigate])
        self.engine.run_once()
        self.assertEqual(len(self.engine.model.calls), 3)
        self.assertEqual(len(self.current()['pending_tasks']), 1)
        self.assertFalse(self.current()['assertions'])

    def test_merged_evidence_subcheck_keeps_original_question_bound(self):
        data = payload()
        data['intent']['use'] = 'I need an actual unit photo before purchase.'
        self.create(data)
        evidence_check = {**check('unit_photo', None), 'importance': 'required', 'origin': 'buyer',
            'buyer_quote': data['intent']['use']}
        text = 'Could you send a photo of the actual unit?'
        self.engine.model = ScriptModel([proposal(checks=[check(), evidence_check], actions=[{
            'tool': 'prepare_seller_question', 'params': {'check_attributes': ['recording_minutes', 'unit_photo'],
                'question': text}}], disposition='WAIT')])
        self.engine.run_once()
        current = self.current()
        self.assertEqual(len(current['checks']), 1)
        self.assertEqual(len(current['pending_tasks']), 1)
        self.assertIn(text, current['pending_tasks'][0]['text'])
        self.assertEqual(len(current['pending_tasks'][0]['check_ids']), 1)

    def legacy(self):
        result = self.client.post('/trackers', json={'listing_id': 'saved-phone', 'seller': 'simulated-seller',
            'title': 'Apple iPhone 13 128GB', 'description': 'All units have at least 80% battery health.',
            'variant': '128GB / unlocked', 'is_simulated': True, 'use_llm': False,
            'goals': {'minimum_battery': 90.0, 'no_cracks': True}})
        self.assertEqual(result.status_code, 201)
        return result.json()

    def test_existing_phone_migrates_idempotently_without_losing_history_or_send_permission(self):
        old = self.legacy()
        original = copy.deepcopy(self.app.state.store.get(old['tracker_id']))
        path = '/purchases/from-tracker'
        first = self.client.post(path, json={'tracker_id': old['tracker_id']})
        self.assertEqual(first.status_code, 202, first.text)
        case = first.json()
        again = self.client.post(path, json={'tracker_id': old['tracker_id']}).json()
        self.assertEqual(case, again)
        self.assertEqual(case['case_id'], case_id(old['tracker_id']))
        self.assertEqual(case['engine_version'], 'investigator-v1')
        self.assertEqual(self.app.state.store.get(old['tracker_id']), original)
        self.assertEqual(case['product']['attributes']['selected_variant'], old['variant'])
        self.assertEqual({r['attribute'] for r in case['intent']['requirements']}, {'battery_health_pct', 'visible_crack'})
        self.assertEqual(case['pending_tasks'], [])
        self.assertFalse(self.app.state.purchase_agent.investigation_messages.status(case['case_id'])['production_enabled'])
        self.assertIsNone(self.app.state.agent_repository.claim('legacy-must-not-run'))

    def test_new_reply_to_migrated_phone_queues_same_generic_investigator(self):
        old = self.legacy()
        pipeline = self.app.state.purchase_agent.pipeline
        current = pipeline.from_tracker(old['tracker_id'])
        self.engine.run_once()
        def reply(record):
            record['replies'].append({'reply_id': 'new-reply', 'message': 'We can select a unit above 90%.'})
            return record
        self.app.state.store.update(old['tracker_id'], 'incoming-reply', old['revision'], {'action': 'test_incoming_reply'}, reply)
        pipeline.sync_existing()
        now = self.engine.repo.get(current['case_id'])
        self.assertEqual(now['status'], 'QUEUED')
        self.assertFalse(now['result_fresh'])
        self.assertEqual(now['evidence'][-1]['text'], 'We can select a unit above 90%.')
        self.assertIsNone(self.app.state.agent_repository.claim('legacy-must-not-run'))
        revision = now['revision']
        pipeline.sync_existing()
        self.assertEqual(self.engine.repo.get(current['case_id'])['revision'], revision)

    def test_same_public_entry_accepts_phone_camera_and_computer(self):
        for category in ['phone', 'camera', 'computer']:
            data = payload()
            data['product'].update(category=category, model=category + '-model')
            response = self.client.post('/investigations', json={**data, 'event_id': 'public-' + category})
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()['engine_version'], 'investigator-v1')
            self.assertTrue(response.json()['initial_retrieval'])
