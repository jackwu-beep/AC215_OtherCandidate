from dataclasses import replace
import json
import re
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.goal_conditions import parse_explicit
from inspectbeforebuy_api.goal_input import analyze
from inspectbeforebuy_api.investigation_questions import seller_question_message
from inspectbeforebuy_api.investigator import Question
from inspectbeforebuy_api.seller_message import polish_seller_message, validate_seller_message
from inspectbeforebuy_api.messaging import EbayMessageClient, MessageError
from inspectbeforebuy_api.staging import StagingModel
from test import test_goal_question_limit as fixtures


class VerboseQuestions(StagingModel):
    def complete(self, messages):
        response = super().complete(messages)
        state = json.loads(messages[-1]['content'])
        if state.get('model_role') != 'planner':
            return response
        question = ('Please confirm battery health at least 90% and carrier unlocked for the exact unit you will ship. '
            'Please send its current Battery Health screenshot. ')
        question += ('Please clarify the remaining details. ' * 8)[:299 - len(question)]
        data = {**response.data, 'disposition': 'WAIT', 'actions': [{'tool': 'prepare_seller_question',
            'params': {'check_attributes': [r['attribute'] for r in state['intent']['requirements']], 'question': question}}]}
        return replace(response, data=data)


class CapacityRecoveryTests(unittest.TestCase):
    def test_shorthand_capacity_is_explicit_and_preserves_comparison(self):
        for text, operator, value in [('iPhone 15 Pro 512g', 'eq', 512), ('iPhone 15 Pro 512G. Battery health 90% plus', 'eq', 512),
                ('iPhone 15 Pro 512 GB', 'eq', 512), ('iPhone 15 Pro at least 512g', 'gte', 512),
                ('iPhone 15 Pro 512G+', 'gte', 512), ('MacBook 1t SSD', 'eq', 1024), ('iPhone 15 Pro 1TB', 'eq', 1024)]:
            with self.subTest(text=text):
                row = next(r for r in parse_explicit(text) if r['attribute'] == 'storage_gb')
                self.assertEqual((row['operator'], row['target']), (operator, value))

    def test_network_generation_and_weight_are_not_storage(self):
        for text in ('Samsung Galaxy S25 5G', 'iPhone with 5G, carrier unlocked', 'a camera weighing 512g', 'a phone weight 512g'):
            self.assertFalse(any(r['attribute'] == 'storage_gb' for r in parse_explicit(text)), text)

    def test_real_instruction_preview_includes_storage_without_adding_a_budget(self):
        draft = analyze({'request': 'iPhone 15 Pro 512g. Battery health 90% plus, carrier unlocked', 'category': 'phone'})
        self.assertTrue(draft['ready'], draft['clarifications'])
        rows = {r['attribute']: r for r in draft['requirements']}
        self.assertEqual((rows['storage_gb']['operator'], rows['storage_gb']['target']), ('eq', 512))
        self.assertEqual((rows['battery_health_pct']['operator'], rows['battery_health_pct']['target']), ('gte', 90))
        self.assertNotIn('total_price_usd', rows)


class MessageRecoveryTests(unittest.TestCase):
    def test_polite_wrapper_overflow_recovers_without_truncating_conditions(self):
        checks = [{'check_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90},
            {'check_id': 'unlock', 'attribute': 'carrier_unlocked', 'operator': 'eq', 'target': True}]
        question = 'Please confirm battery health at least 90% and carrier unlocked, and send a current Battery Health screenshot. '
        question += ('Please describe the exact offered unit. ' * 8)[:299 - len(question)]
        Question(check_ids=['battery', 'unlock'], question=question)
        with self.assertRaisesRegex(ValueError, 'seller_message_text_limit'):
            polish_seller_message(question, item_name='iPhone 15 Pro', limit=300)
        text, recovery = seller_question_message({'purchase_goal_id': 'goal', 'product': {'model': 'iPhone 15 Pro'}}, checks, question, {})
        self.assertLessEqual(len(text), 300)
        for value in ('at least 90%', 'unlocked for use with any carrier', 'Battery Health', "exact unit you'd ship"):
            self.assertIn(value, text)
        self.assertEqual(recovery['method'], 'natural_language_rewrite')

    def test_added_battery_requirement_cannot_abort_a_valid_question(self):
        checks = [{'check_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90},
            {'check_id': 'unlock', 'attribute': 'carrier_unlocked', 'operator': 'eq', 'target': False}]
        question = 'Could you please confirm the carrier status of the exact offered phone? ' + 'More background about this listing. ' * 5
        text, recovery = seller_question_message({'purchase_goal_id': 'goal', 'product': {}}, checks, question, {})
        self.assertLessEqual(len(text), 300)
        self.assertIn('locked to a carrier', text)
        self.assertIn('at least 90%', text)
        self.assertGreater(recovery['attempts'], 0)

    def test_internal_names_and_bullet_drafts_become_plain_seller_prose(self):
        checks = [{'check_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90},
            {'check_id':'unlock','attribute':'carrier_unlocked','operator':'eq','target':True}]
        record = {'purchase_goal_id':'goal','product':{'model':'iPhone 15 Pro'}}
        for question in ('- Confirm battery_health_pct >= 90\n- Confirm carrier_unlocked = True',
                'Please confirm Battery Health PCT and carrier_unlocked.',
                "Please confirm for the exact unit you'd ship: battery health ≥ 90% (Battery Health screenshot), carrier unlocked. Current screenshots or records would help.",
                'For the exact unit: Does the offered unit meet battery_health_pct? Does the offered unit meet carrier_unlocked?'):
            text, recovery = seller_question_message(record,checks,question,{})
            validate_seller_message(text,limit=300)
            self.assertNotRegex(text,r'\b\w+_\w+\b|(?i:pct)|(?m:^\s*[-*•]\s)|[≥≤]')
            self.assertIn('at least 90%',text)
            self.assertIn('unlocked for use with any carrier',text)
            self.assertNotIn('True',text)
            self.assertTrue(recovery)

    def test_regular_multiline_questions_do_not_gain_list_markers(self):
        message = polish_seller_message('1. Is the phone unlocked?\n- Could you send its Battery Health screenshot?')
        self.assertNotIn('\n',message)
        self.assertNotIn('- ',message)
        self.assertIn('Is the phone unlocked?',message)
        self.assertIn('Could you send its Battery Health screenshot?',message)

    def test_natural_rewrite_preserves_battery_comparisons_and_ranges(self):
        record = {'purchase_goal_id':'goal','product':{'model':'iPhone 15 Pro'}}
        for operator,target,expected in [('eq',90,'exactly 90%'),('gt',90,'more than 90%'),
                ('lt',95,'less than 95%'),('lte',95,'at most 95%'),('between',[90,95],'between 90% and 95%')]:
            with self.subTest(operator=operator):
                checks = [{'check_id':'battery','attribute':'battery_health_pct','operator':operator,'target':target}]
                text, _ = seller_question_message(record,checks,'Please confirm battery_health_pct.',{})
                self.assertIn(expected,text)
                self.assertIn('Battery Health',text)
                self.assertLessEqual(len(text),300)

    def test_actual_sending_boundary_rejects_variable_names_and_draft_lists(self):
        client = EbayMessageClient(lambda:'not-used')
        with patch.object(client,'request') as request:
            for text in ('Check battery_health_pct and carrier_unlocked.','Battery Health PCT >= 90',
                    'Please confirm battery health ≥ 90% and carrier unlocked = True.',
                    "Hi, Please confirm for the exact unit you'd ship: carrier unlocked. Thanks.",
                    '- Is the phone unlocked?\n- Send a screenshot.'):
                with self.assertRaises(MessageError):
                    client.send({'listing_id':'123456789012','seller':'seller'},{'text':text},'test')
            request.assert_not_called()


class QuestionRecoveryFlowTests(unittest.TestCase):
    setUp = fixtures.QuestionPolicyFlowTests.setUp
    build = fixtures.QuestionPolicyFlowTests.build
    tearDown = fixtures.QuestionPolicyFlowTests.tearDown
    run_goal = fixtures.QuestionPolicyFlowTests.run_goal
    drain = fixtures.QuestionPolicyFlowTests.drain
    records = fixtures.QuestionPolicyFlowTests.records
    engine = fixtures.QuestionPolicyFlowTests.engine
    rerun = fixtures.QuestionPolicyFlowTests.rerun
    drafts = staticmethod(fixtures.QuestionPolicyFlowTests.drafts)
    def test_verbose_model_question_completes_without_an_extra_model_request(self):
        self.build(VerboseQuestions())
        goal = self.run_goal(3)
        for record in self.records(goal):
            self.assertEqual((record['status'], record['last_error']), ('WAITING', None))
            tasks = self.drafts(record)
            self.assertTrue(tasks)
            self.assertTrue(all(len(t['text']) <= 300 for t in tasks))
            self.assertTrue(all(not re.search(r'\b\w+_\w+\b|(?m:^\s*[-*•]\s)',t['text']) for t in tasks))
            self.assertTrue(any(t.get('text_recovery') for t in tasks))
            self.assertEqual(len(self.service.cases.trace(record['case_id'])['model_requests']), 1)

    def test_goal_response_batches_summaries_and_rejects_other_owners(self):
        goal = self.run_goal(3)
        response = self.service.view('alice', goal)
        for candidate in response['candidates']:
            summary = candidate['investigation_summary']
            record = self.service.detail('alice', goal, candidate['candidate_id'])['investigation']
            self.assertEqual(summary['revision'], record['revision'])
            self.assertEqual(summary['product']['subject'], record['product']['subject'])
            self.assertEqual([t['check_ids'] for t in summary['pending_tasks']], [t['check_ids'] for t in record['pending_tasks']])
            self.assertNotIn('sources', summary)
        with self.assertRaises(KeyError):
            self.service.view('bob', goal)

    def test_old_length_failure_recovers_saved_checks_without_calling_the_model_again(self):
        self.build(VerboseQuestions())
        with patch('inspectbeforebuy_api.investigator.seller_question_message', side_effect=ValueError('seller_message_text_limit')):
            goal = self.run_goal(3)
        candidate = self.repo.candidates('alice', goal)[0]
        before = self.service.cases.get(candidate['case_id'])
        self.assertEqual(before['last_error'], 'seller_message_text_limit')
        count = len(self.repo.requests('alice', goal))
        after = self.rerun(goal, candidate, 'recover-old-question')
        self.assertEqual((after['status'], after['last_error']), ('WAITING', None))
        self.assertEqual(after['decision_origin'], 'controller_question_recovery')
        self.assertEqual(len(self.repo.requests('alice', goal)), count)
        self.assertTrue(self.drafts(after))
        self.assertTrue(all(len(t['text']) <= 300 for t in self.drafts(after)))

    def test_existing_variable_name_draft_is_rebuilt_without_an_extra_model_call(self):
        goal = self.run_goal(3)
        candidate = self.repo.candidates('alice',goal)[0]
        record = self.service.cases.get(candidate['case_id'])
        record['pending_tasks'][0]['text'] = '- Confirm battery_health_pct >= 90\n- Confirm carrier_unlocked = True'
        with self.repo.store.connect() as db:
            db.execute('UPDATE research_cases SET payload=? WHERE id=?',(json.dumps(record),record['case_id']))
        detail = self.service.detail('alice',goal,candidate['candidate_id'])
        self.assertFalse(detail['investigation']['pending_tasks'][0]['message_ready'])
        before = len(self.repo.requests('alice',goal))
        self.service.action('alice',goal,{'event_id':'rebuild-draft','expected_revision':self.repo.get('alice',goal)['revision'],
            'action':'continue_candidate','candidate_id':candidate['candidate_id']})
        self.drain()
        after = self.service.cases.get(record['case_id'])
        self.assertEqual(after['last_error'],None)
        self.assertEqual(len(self.repo.requests('alice',goal)),before)
        self.assertTrue(self.drafts(after))
        for task in self.drafts(after):
            validate_seller_message(task['text'],limit=300)
        self.assertTrue(any(t.get('reason')=='seller_message_format_recovered' for t in after['task_history']))

    def test_recovery_does_not_replay_an_old_cached_draft(self):
        legacy = "Hi, Please confirm for the exact unit you'd ship: battery health ≥ 90%, carrier unlocked. Thanks."
        with patch('inspectbeforebuy_api.investigator.QUESTION_POLICY_VERSION','grounded-seller-questions-v1'), \
                patch('inspectbeforebuy_api.investigator.seller_question_message',return_value=(legacy,None)):
            goal = self.run_goal(3)
        candidate = self.repo.candidates('alice',goal)[0]
        before = len(self.repo.requests('alice',goal))
        self.assertEqual(self.drafts(self.service.cases.get(candidate['case_id']))[0]['text'],legacy)
        after = self.rerun(goal,candidate,'recover-cached-draft')
        self.assertEqual(after['last_error'],None)
        self.assertEqual(len(self.repo.requests('alice',goal)),before)
        self.assertTrue(self.drafts(after))
        for task in self.drafts(after):
            self.assertNotEqual(task['text'],legacy)
            self.assertIn('at least 90%',task['text'])
            self.assertIn('unlocked for use with any carrier',task['text'])
            validate_seller_message(task['text'],limit=300)

    def test_initial_candidate_limit_is_distinct_from_a_failed_investigation(self):
        from inspectbeforebuy_api.goal_progress import progress
        identity = self.run_goal(3)
        goal = self.repo.get('alice',identity)
        goal['last_error'] = 'goal_investigation_budget_exhausted'
        shown = progress(self.repo,goal,self.repo.candidates('alice',identity))
        self.assertEqual(shown['stage'],'INVESTIGATION_LIMIT')
        self.assertFalse(shown['busy'])
        self.assertNotIn('paused',shown['message'])
