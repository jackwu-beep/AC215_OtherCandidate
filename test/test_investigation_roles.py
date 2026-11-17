from dataclasses import replace
import json
import os
import unittest
from unittest.mock import patch

from contracts.investigation import PlannerDecision, ReviewerDecision
from inspectbeforebuy_api.agent.tools import digest
from inspectbeforebuy_api.investigation_reconciliation import adapt_legacy, parse_plan, parse_review
from inspectbeforebuy_api.investigator import LEGACY_PROMPT_VERSION
from inspectbeforebuy_api.llm import ModelError, ModelSettings
from test import test_investigator as fixtures

proposal, reviewed, check, ScriptModel = fixtures.proposal, fixtures.reviewed, fixtures.check, fixtures.ScriptModel


class RoleContractTests(unittest.TestCase):
    def test_flat_question_parameters_are_nested_without_changing_or_mutating_values(self):
        original = proposal(actions=[{'tool': 'prepare_seller_question', 'check_ids': ['check'], 'question': 'Please send the current screenshot.'}])
        before = json.dumps(original, sort_keys=True)
        parsed, repairs = parse_plan(original)
        self.assertEqual(parsed.actions[0].params, {'check_ids': ['check'], 'question': 'Please send the current screenshot.'})
        self.assertEqual(json.dumps(original, sort_keys=True), before)
        self.assertEqual(repairs[0]['origin'], 'unambiguous_parameter_nesting')
        for change in ({'params': {'question': 'Different question.'}}, {'execute': True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_plan(proposal(actions=[{**original['actions'][0], **change}]))

    def test_review_can_reference_existing_assumption_and_reuse_issue_reasons(self):
        original={'schema_version':'investigation-review-v1','decision':'REVISE','issues':[
            {'kind':'assumption','assumption_id':'unit_binding','reason':'The offered-unit binding is unresolved.','required_fix':'Keep the condition unknown pending confirmation.'}]}
        record={'checks':{},'sources':{},'evidence':[],'assumptions':{'unit_binding':{'resolved':False}}}
        result,repairs=parse_review(original,record)
        self.assertEqual(result.decision,'REVISE')
        self.assertEqual(result.issues[0].assumption_id,'unit_binding')
        self.assertEqual(result.reason,original['issues'][0]['reason'])
        self.assertNotIn('reason',original)
        self.assertEqual(repairs[0]['origin'],'existing_issue_explanations')
        with self.assertRaisesRegex(ValueError,'review_unknown_assumption'):
            parse_review(original,{**record,'assumptions':{}})
        with self.assertRaises(ValueError):
            parse_review({**original,'decision':'APPROVE','issues':[]},record)

    def test_roles_have_disjoint_envelopes(self):
        PlannerDecision.model_validate(proposal())
        ReviewerDecision.model_validate(reviewed())
        for model, value in [(PlannerDecision, reviewed()), (ReviewerDecision, proposal()),
                (PlannerDecision, {**proposal(), 'review': None})]:
            with self.subTest(model=model.__name__), self.assertRaises(ValueError):
                model.model_validate(value)

    def test_reviewer_rejects_every_planner_field_even_when_empty(self):
        for key, value in [('checks', []), ('assertions', []), ('assumptions', []), ('actions', []),
                ('disposition', 'WAIT'), ('disposition', 'CONTINUE'), ('disposition', 'FINISH'), ('review', None)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                ReviewerDecision.model_validate({**reviewed(), key: value})

    def test_review_decision_and_issues_must_agree(self):
        for value in [reviewed(decision='REVISE'), reviewed(coverage_complete=False, decision='APPROVE'),
                reviewed(decision='WAIT'), {**reviewed(), 'issues': 'none'}]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                ReviewerDecision.model_validate(value)

    def test_live_planner_parser_does_not_accept_legacy_envelope(self):
        old = {**proposal(), 'schema_version': 'investigation-decision-v1', 'review': None}
        with self.assertRaises(ValueError):
            parse_plan(old)

    def test_legacy_adapter_checks_role_constraints(self):
        record = {'sources': {}, 'checks': {}, 'evidence': []}
        old = {**proposal(), 'schema_version': 'investigation-decision-v1', 'review': None}
        plan, _ = adapt_legacy(old, record)
        self.assertIsInstance(plan, PlannerDecision)
        audit = {'coverage_complete': True, 'reasonable_actions': True, 'unsupported_claims': [],
            'unresolved_conflicts': [], 'unverified_assumptions': [], 'reason': 'Old audit.'}
        value, _ = adapt_legacy({**old, 'review': audit}, record, review=True)
        self.assertEqual(value.decision, 'APPROVE')
        for disposition in ('WAIT', 'CONTINUE'):
            with self.subTest(disposition=disposition), self.assertRaises(ValueError):
                adapt_legacy({**old, 'review': audit, 'disposition': disposition}, record, review=True)
        with self.assertRaises(ValueError):
            adapt_legacy({**old, 'review': audit}, record)


class RoleConfigurationTests(unittest.TestCase):
    def settings(self, env, role):
        with patch.dict(os.environ, {'IBB_ENV_FILE': '/dev/null', **env}, clear=True):
            return ModelSettings.from_env(role)

    def test_role_overrides_are_independent(self):
        env = {'LLM_PROVIDER': 'openai_compatible', 'LLM_BASE_URL': 'https://model.invalid',
            'LLM_API_KEY': 'private', 'LLM_MODEL': 'shared', 'LLM_PLANNER_MODEL': 'planning',
            'LLM_REVIEWER_MODEL': 'checking', 'LLM_REVIEWER_TIMEOUT_SECONDS': '60',
            'LLM_REVIEWER_MAX_OUTPUT_TOKENS': '2000'}
        planner, reviewer = self.settings(env, 'planner'), self.settings(env, 'reviewer')
        self.assertEqual((planner.model, reviewer.model), ('planning', 'checking'))
        self.assertEqual((planner.timeout, reviewer.timeout), (30, 60))
        self.assertEqual(reviewer.max_output_tokens, 2000)
        self.assertNotIn('api_key', reviewer.execution_config())
        self.assertNotIn('private', json.dumps(reviewer.execution_config()))

    def test_global_offline_disables_both_roles(self):
        env = {'LLM_PROVIDER': 'offline', 'LLM_REVIEWER_PROVIDER': 'openai',
            'LLM_REVIEWER_API_KEY': 'private', 'LLM_REVIEWER_MODEL': 'checking'}
        for role in ('planner', 'reviewer'):
            self.assertEqual(self.settings(env, role).provider, 'offline')

    def test_provider_switch_does_not_inherit_another_provider_secret_or_endpoint(self):
        env = {'LLM_PROVIDER': 'deepseek', 'LLM_BASE_URL': 'https://old.invalid',
            'LLM_API_KEY': 'old-secret', 'LLM_MODEL': 'old-model', 'LLM_REVIEWER_PROVIDER': 'openai',
            'LLM_REVIEWER_MODEL': 'checking', 'OPENAI_API_KEY': 'new-secret'}
        reviewer = self.settings(env, 'reviewer')
        self.assertEqual(reviewer.base_url, 'https://api.openai.com/v1')
        self.assertEqual(reviewer.api_key, 'new-secret')

    def test_role_defaults_match_shared_configuration(self):
        env = {'LLM_PROVIDER': 'openai', 'OPENAI_API_KEY': 'key', 'LLM_MODEL': 'shared'}
        self.assertEqual(self.settings(env, 'planner'), self.settings(env, 'reviewer'))


class RoleExecutionTests(unittest.TestCase):
    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def expire(self):
        with self.app.state.store.connect() as db:
            db.execute('UPDATE research_jobs SET lease_until=0')

    def test_explicit_resume_revalidates_known_flat_response_without_a_new_model_call(self):
        data = fixtures.payload()
        data['evidence'] = []
        original = proposal(checks=[check()], actions=[{'tool': 'prepare_seller_question',
            'check_attributes': ['recording_minutes'], 'question': 'Please send a current recording test for this unit.'}], disposition='WAIT')
        self.engine.model = ScriptModel([original])
        self.create(data)
        with patch('inspectbeforebuy_api.investigation_reconciliation.parse_plan', side_effect=lambda value, record=None: (PlannerDecision.model_validate(value), [])):
            self.engine.run_once()
        failed = self.current()
        self.assertEqual(failed['status'], 'NEEDS_REVIEW')
        self.engine.model = ScriptModel([])
        self.engine.repo.resume(failed['case_id'], failed['revision'], 'revalidate')
        self.engine.run_once()
        self.assertEqual(self.engine.model.calls, [])
        self.assertEqual(self.current()['status'], 'WAITING')
        trace = self.engine.repo.trace(failed['case_id'])
        self.assertEqual(len(trace['model_requests']), 1)
        self.assertEqual(trace['model_requests'][0]['output']['data'], original)
        self.assertTrue(any(c['tool'] == 'received_response_revalidated' for c in trace['calls']))

    def test_separate_models_receive_separate_instructions_and_contracts(self):
        planner = ScriptModel([proposal(checks=[check()])])
        reviewer = ScriptModel([reviewed()])
        self.engine.planner_model, self.engine._reviewer_model = planner, reviewer
        self.create()
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual((len(planner.calls), len(reviewer.calls)), (1, 1))
        self.assertIn('Available tools and strict parameter schemas', planner.calls[0][0]['content'])
        self.assertNotIn('Available tools', reviewer.calls[0][0]['content'])
        self.assertNotIn('Choose tools dynamically', reviewer.calls[0][0]['content'])
        self.assertNotIn('investigation-plan-v1', reviewer.calls[0][0]['content'])
        state = json.loads(reviewer.calls[0][-1]['content'])
        self.assertEqual(state['model_role'], 'reviewer')
        self.assertTrue(state['last_effective_decision'])
        self.assertTrue(state['executed_actions'])
        for key in ('decision_reconciliation', 'action_feedback', 'reconciliation_blockers', 'review_history'):
            self.assertIn(key, state)
        requests = self.engine.repo.trace(self.record['case_id'])['model_requests']
        self.assertEqual([r['config']['role'] for r in requests], ['planner', 'reviewer'])
        self.assertEqual(self.current()['result']['review_snapshot_id'], requests[1]['config']['snapshot_id'])

    def test_illegal_reviewer_actions_and_dispositions_cannot_publish(self):
        for extra in [{'actions': [{'tool': 'search_web', 'params': {'query': 'camera'}}]},
                {'actions': []}, {'disposition': 'WAIT'}, {'disposition': 'CONTINUE'}]:
            with self.subTest(extra=extra):
                self.engine.model = ScriptModel([proposal(checks=[check()]), {**reviewed(), **extra}])
                self.create(event=json.dumps(extra))
                self.engine.run_once()
                state = self.current()
                self.assertEqual(state['status'], 'NEEDS_REVIEW')
                self.assertFalse(state['result_fresh'])
                self.assertFalse(any(c['tool'] == 'search_web' for c in self.engine.repo.trace(state['case_id'])['calls']))

    def test_planner_cannot_emit_a_review(self):
        self.engine.model = ScriptModel([{**proposal(checks=[check()]), 'review': reviewed()}])
        self.create()
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'NEEDS_REVIEW')
        self.assertEqual(self.current()['checks'], {})
        self.assertEqual(len(self.engine.model.calls), 1)

    def test_review_approval_does_not_turn_a_failed_check_into_suitability(self):
        data = fixtures.payload()
        data['intent']['requirements'] = []
        data['evidence'][0].update(attribute='working', value=False, text='The actual unit does not function.')
        row = {**check('working', None), 'expected_boolean': True}
        self.engine.model = ScriptModel([proposal(checks=[row]), reviewed()])
        self.create(data)
        self.engine.run_once()
        result = self.current()['result']
        self.assertTrue(result['coverage_reviewed'])
        self.assertEqual(result['suitability'], 'UNSUITABLE')

    def test_final_review_revision_stops_without_another_model_attempt(self):
        self.engine.model=ScriptModel([proposal(checks=[check()]),reviewed(issues=[{'kind':'coverage','attribute':'weather_sealing',
            'reason':'One inquiry is missing.','required_fix':'Investigate water exposure.'}])])
        self.record=self.engine.repo.create(fixtures.payload(),'bounded-review',limits={'model_requests':2,'search_requests':1,'read_requests':1,'turns':4})
        self.engine.run_once()
        record=self.current()
        self.assertEqual(record['status'],'NEEDS_REVIEW')
        self.assertEqual(record['last_error'],'review_requires_revision')
        self.assertEqual(record['result']['review']['decision'],'REVISE')
        self.assertFalse(record['result_fresh'])
        self.assertEqual(len(self.engine.model.calls),2)
        self.assertEqual(len(self.engine.repo.trace(record['case_id'])['model_requests']),2)

    def test_review_approval_cannot_resolve_missing_evidence(self):
        data = fixtures.payload()
        data['intent']['requirements'] = []
        data['evidence'] = []
        self.engine.model = ScriptModel([proposal(checks=[check('working', None)]), reviewed()])
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertFalse(self.client.get('/investigations/' + self.record['case_id']).json()['result']['suitability'] == 'SUITABLE')

    def test_issue_references_must_exist_but_new_coverage_attribute_is_allowed(self):
        self.create()
        record = self.current()
        for key in ('check_ids', 'source_ids'):
            issue = {'kind': 'evidence', key: ['invented'], 'reason': 'Missing proof.', 'required_fix': 'Obtain proof.'}
            with self.subTest(key=key), self.assertRaises(ValueError):
                parse_review(reviewed(issues=[issue]), record)
        value, _ = parse_review(reviewed(issues=[{'kind': 'coverage', 'attribute': 'weather_sealing',
            'reason': 'Missing inquiry.', 'required_fix': 'Investigate water exposure.'}]), record)
        self.assertEqual(value.decision, 'REVISE')

    def test_new_evidence_during_review_invalidates_the_late_response(self):
        def late(messages):
            self.engine.repo.evidence(self.record['case_id'], 1, 'new-input', [])
            return reviewed()
        self.engine.model = ScriptModel([proposal(checks=[check()]), late])
        self.create()
        self.engine.run_once()
        self.assertFalse(self.current()['result_fresh'])
        requests = self.engine.repo.trace(self.record['case_id'])['model_requests']
        self.assertEqual(requests[-1]['status'], 'LATE_RESULT')

    def test_in_memory_state_change_after_review_is_rejected(self):
        original = self.engine.review
        def changed(job, record):
            value = original(job, record)
            record['context']['declined_attributes'].append('changed-after-review')
            return value
        self.engine.model = ScriptModel([proposal(checks=[check()]), reviewed()])
        self.create()
        with patch.object(self.engine, 'review', side_effect=changed):
            self.engine.run_once()
        self.assertEqual(self.current()['last_error'], 'review_snapshot_changed')
        self.assertFalse(self.current()['result_fresh'])

    def test_saved_review_is_reused_after_crash_and_model_configuration_change(self):
        planner, reviewer = ScriptModel([proposal(checks=[check()])]), ScriptModel([reviewed()])
        self.engine.planner_model, self.engine._reviewer_model = planner, reviewer
        original = self.engine.review
        def crash(job, record):
            original(job, record)
            raise SystemExit('after saved review')
        self.create()
        with patch.object(self.engine, 'review', side_effect=crash), self.assertRaises(SystemExit):
            self.engine.run_once()
        self.expire()
        replacement = ScriptModel([])
        replacement.settings = replace(replacement.settings, model='changed-review-model')
        self.engine._reviewer_model = replacement
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual(len(reviewer.calls), 1)
        self.assertEqual(replacement.calls, [])
        self.assertEqual(len(self.engine.repo.trace(self.record['case_id'])['model_requests']), 2)

    def test_unknown_review_is_not_reissued_on_resume(self):
        def timeout(messages):
            raise ModelError('model_timeout')
        self.engine.model = ScriptModel([proposal(checks=[check()]), timeout])
        self.create()
        self.engine.run_once()
        self.engine.repo.resume(self.record['case_id'], 1, 'resume-unknown')
        self.engine.run_once()
        self.assertEqual(len(self.engine.model.calls), 2)
        self.assertFalse(self.current()['result_fresh'])
        self.assertEqual(len(self.engine.repo.trace(self.record['case_id'])['model_requests']), 2)

    def test_legacy_saved_plan_is_adapted_without_another_planner_call(self):
        self.create()
        job = self.engine.repo.claim('old-worker')
        record = self.current()
        key = digest(['research-prompt-v6', record['input_fingerprint'], 0, False])
        old = {**proposal(checks=[check()]), 'schema_version': 'investigation-decision-v1', 'review': None}
        self.engine.repo.reserve(job, key, self.engine.messages(record), self.engine.model.settings.public())
        self.engine.repo.receipt(job, key, 'REJECTED', {'data': old})
        self.expire()
        self.engine.model = ScriptModel([reviewed()])
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual(len(self.engine.model.calls), 1)
        trace = self.engine.repo.trace(self.record['case_id'])
        self.assertEqual(trace['model_requests'][0]['output']['data'], old)
        self.assertEqual(trace['model_requests'][0]['status'], 'REJECTED')
        self.assertEqual(len(trace['model_requests']), 2)

    def test_unknown_older_protocol_request_blocks_upgrade_dispatch(self):
        self.create()
        job = self.engine.repo.claim('old-worker')
        record = self.current()
        key = digest(['research-prompt-v6', record['input_fingerprint'], 0, False])
        self.engine.repo.reserve(job, key, [], {})
        self.expire()
        self.engine.model = ScriptModel([])
        self.engine.run_once()
        self.assertEqual(self.engine.model.calls, [])
        self.assertFalse(self.current()['result_fresh'])
        self.assertEqual(len(self.engine.repo.trace(record['case_id'])['model_requests']), 1)

    def test_unknown_alias_is_not_hidden_by_an_older_known_response(self):
        self.create()
        job = self.engine.repo.claim('old-worker')
        record = self.current()
        old = {**proposal(checks=[check()]), 'schema_version': 'investigation-decision-v1', 'review': None}
        for version in (6, 9):
            key = digest(['research-prompt-v' + str(version), record['input_fingerprint'], 0, False])
            self.engine.repo.reserve(job, key, self.engine.messages(record), {})
            if version == 6:
                self.engine.repo.receipt(job, key, 'SUCCEEDED', {'data': old})
        self.expire()
        self.engine.model = ScriptModel([])
        self.engine.run_once()
        self.assertEqual(self.engine.model.calls, [])
        self.assertEqual(self.current()['checks'], {})
        self.assertFalse(self.current()['result_fresh'])
        self.assertEqual(len(self.engine.repo.trace(record['case_id'])['model_requests']), 2)

    def test_legacy_saved_review_is_adapted_without_a_model_call(self):
        self.create()
        job = self.engine.repo.claim('old-review-worker')
        record = self.current()
        self.engine.apply_received_decision(job, record, PlannerDecision.model_validate(proposal(checks=[check()])))
        record.update(turn=1, review_pending=True)
        self.engine.repo.save(job, record)
        key = digest([LEGACY_PROMPT_VERSION, record['input_fingerprint'], 1, True])
        old = {**proposal(), 'schema_version': 'investigation-decision-v1', 'review': {
            'coverage_complete': True, 'reasonable_actions': True, 'unsupported_claims': [],
            'unresolved_conflicts': [], 'unverified_assumptions': [], 'reason': 'Old audit.'}}
        self.engine.repo.reserve(job, key, self.engine.review_messages(record), self.engine.model.settings.public())
        self.engine.repo.receipt(job, key, 'SUCCEEDED', {'data': old})
        self.expire()
        self.engine.model = ScriptModel([])
        self.engine.run_once()
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual(self.engine.model.calls, [])
        self.assertEqual(len(self.engine.repo.trace(record['case_id'])['model_requests']), 1)

    def test_revision_is_repaired_and_reviewed_across_worker_rounds(self):
        data = fixtures.payload()
        data['evidence'].append({**data['evidence'][0], 'evidence_id': 'weather', 'attribute': 'weather_sealing',
            'value': True, 'text': 'The actual unit passed the weather seal inspection.'})
        issue = {'kind': 'coverage', 'attribute': 'weather_sealing', 'reason': 'Check weather sealing.',
            'required_fix': 'Assess the supplied weather seal inspection.'}
        self.engine.model = ScriptModel([proposal(checks=[check()]), reviewed(issues=[issue]),
            proposal(checks=[{**check('weather_sealing', None), 'expected_boolean': True}]), reviewed()])
        self.create(data)
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'NEEDS_CONTINUATION')
        self.assertEqual(self.current()['review_feedback']['issues'][0]['attribute'], 'weather_sealing')
        self.engine.repo.resume(self.record['case_id'], 1, 'finish-review')
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'COMPLETE')
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual([row['accepted'] for row in self.current()['review_history']], [False, True])
        self.assertEqual(len(self.engine.model.calls), 4)

    def test_history_is_bounded_and_truncation_is_visible(self):
        self.create()
        job = self.engine.repo.claim('history')
        for n in range(28):
            self.engine.repo.audit(job, 'search_web', {'query': str(n)}, {'text': 'x' * 5000}, 'SUCCEEDED')
        record = self.current()
        record['review_history'] = [{'turn': n} for n in range(7)]
        state = json.loads(self.engine.review_messages(record)[-1]['content'])
        self.assertEqual(len(state['executed_actions']), 24)
        self.assertEqual(len(state['review_history']), 4)
        self.assertTrue(state['history_limits']['truncated'])
        self.assertTrue(state['executed_actions'][0]['output']['truncated'])
        self.assertEqual(state['history_limits']['actions_total'], 28)
        self.assertEqual(state['evidence'], record['evidence'])

    def test_oversized_review_packet_stops_before_model_call(self):
        self.create()
        record = self.current()
        record['sources']['large'] = {'text': 'x' * 512000}
        with self.assertRaisesRegex(ValueError, 'review_packet_too_large'):
            self.engine.review_messages(record)
        self.assertEqual(self.engine.model.calls, [])

    def test_unavailable_reviewer_never_publishes_or_uses_planner_for_review(self):
        self.engine.model = ScriptModel([proposal(checks=[check()])])
        self.engine._reviewer_model = ScriptModel([])
        self.engine._reviewer_model.settings = ModelSettings()
        self.create()
        self.engine.run_once()
        self.assertEqual(self.current()['status'], 'MODEL_UNAVAILABLE')
        self.assertFalse(self.current()['result_fresh'])
        self.assertEqual(len(self.engine.model.calls), 1)
        self.assertEqual(self.engine.reviewer_model.calls, [])

    def test_last_request_is_reserved_for_review(self):
        self.engine.model = ScriptModel([proposal(checks=[check()], actions=[{
            'tool': 'inspect_evidence', 'params': {'evidence_ids': ['e1']}}], disposition='CONTINUE'), reviewed()])
        self.record = self.engine.repo.create(fixtures.payload(), 'small-budget', limits={
            'model_requests': 2, 'search_requests': 1, 'read_requests': 1, 'turns': 4})
        self.engine.run_once()
        self.assertEqual(len(self.engine.model.calls), 2)
        self.assertEqual(self.current()['status'], 'COMPLETE')
        self.assertTrue(self.current()['result_fresh'])
        self.assertEqual(self.current()['result']['suitability'], 'SUITABLE')
        self.assertEqual([r['config']['role'] for r in self.engine.repo.trace(self.record['case_id'])['model_requests']], ['planner', 'reviewer'])

    def test_api_reports_both_models_and_contracts(self):
        value = self.client.get('/investigations/capabilities').json()
        self.assertEqual(set(value['models']), {'planner', 'reviewer'})
        self.assertEqual(value['response_contracts']['reviewer'], 'investigation-review-v1')
