import copy
import json
import unittest

from inspectbeforebuy_api.goal_working_memory import GoalWorkspace
from inspectbeforebuy_api.investigation_questions import archive_questions, question_signature
from test import test_goal_input as input_fixtures
from test import test_goal_messages as fixtures


class GoalQuestionMemoryTests(unittest.TestCase):
    setUp = input_fixtures.InputServiceTests.setUp
    tearDown = input_fixtures.InputServiceTests.tearDown
    prepare = fixtures.GoalMessageTests.prepare

    def record(self, goal, candidate):
        return self.service.detail('alice', goal, candidate)['investigation']

    def ask(self, record):
        check = next(c['check_id'] for c in record['checks'].values() if c['attribute'] == 'battery_health_pct')
        engine = self.service.worker.engine({'goal_id': record['purchase_goal_id'], 'owner_id': 'alice'})
        return engine.handlers({})['prepare_seller_question'](record,
            {'check_ids': [check], 'question': 'Can you show the Battery Health screen of this offered phone?'})

    def test_sent_question_survives_unrelated_evidence_update_and_worker_replacement(self):
        goal, candidate, approval = self.prepare()
        self.messages.send('alice', goal, candidate, approval)
        before = self.record(goal, candidate)
        self.service.evidence('alice', goal, candidate, {'event_id': 'storage',
            'expected_revision': self.repo.get('alice', goal)['revision'], 'evidence': [
                {'evidence_id': 'storage-observation', 'attribute': 'storage_gb', 'value': 128,
                    'text': 'The same offered phone shows storage capacity 128 GB.', 'kind': 'observation',
                    'subject': before['product']['subject'], 'time': 'current', 'certainty': 'asserted'}]})
        for _ in range(100):
            if not self.service.worker.run_once():
                break
        after = self.record(goal, candidate)
        self.assertTrue(any(t['task_id'] == approval['task_id'] for t in after['task_history']))
        result = self.ask(after)
        self.assertFalse(result['available'])
        self.assertEqual(result['reason'], 'already_awaiting_same_evidence')
        self.assertEqual(len(self.provider.sends), 1)
        memory = GoalWorkspace(self.repo).read('alice', goal)
        row = next(c for c in memory['candidates'] if c['candidate_id'] == candidate)
        self.assertTrue(row['awaiting_reply'])
        self.assertEqual(row['communications'][0]['status'], 'SENT')
        self.assertFalse(any(t['status'] == 'PENDING' and t['text'] != approval['text'] for t in after['pending_tasks']))

    def test_unknown_send_is_remembered_and_new_question_does_not_authorize_retry(self):
        goal, candidate, approval = self.prepare()
        self.provider.fail = True
        with self.assertRaises(ValueError):
            self.messages.send('alice', goal, candidate, approval)
        result = self.ask(self.record(goal, candidate))
        self.assertFalse(result['available'])
        self.assertEqual(result['reason'], 'prior_send_outcome_unknown')
        memory = GoalWorkspace(self.repo).read('alice', goal)
        row = next(c for c in memory['candidates'] if c['candidate_id'] == candidate)
        self.assertTrue(row['unknown_send'])
        self.assertTrue(any(s == {'candidate_id': candidate, 'action': 'reconcile_unknown_send'} for s in memory['next_steps']))
        self.assertEqual(len(self.provider.sends), 1)

    def test_archived_awaiting_question_blocks_unchanged_rephrase_but_not_new_criterion(self):
        goal, candidate, _ = self.prepare()
        record = self.record(goal, candidate)
        task = next(t for t in record['pending_tasks'] if t['kind'] == 'seller_contact')
        task['status'] = 'AWAITING_REPLY'
        archive_questions(record)
        record['pending_tasks'] = []
        self.assertEqual(self.ask(record)['reason'], 'already_awaiting_same_evidence')
        changed = copy.deepcopy(record)
        for c in changed['checks'].values():
            if c['attribute'] == 'battery_health_pct':
                c.update(operator='gte', target=95)
        for r in changed['intent']['requirements']:
            if r['attribute'] == 'battery_health_pct':
                r['target'] = 95
        self.assertEqual(self.ask(changed)['status'], 'PENDING')

    def test_actual_reply_ends_wait_without_erasing_the_original_delivery(self):
        goal, candidate, approval = self.prepare()
        sent = self.messages.send('alice', goal, candidate, approval)['outgoing'][0]
        with self.repo.store.connect() as db:
            db.execute('INSERT INTO purchase_goal_inbox VALUES(?,?,?,?,?)', ('reply', 'alice', goal, 'APPLIED',
                json.dumps({'candidate_id': candidate, 'outbox_id': sent['id'], 'reply': {'messageBody': 'Evidence available now'}})))
        memory = GoalWorkspace(self.repo).read('alice', goal)
        row = next(c for c in memory['candidates'] if c['candidate_id'] == candidate)
        self.assertFalse(row['awaiting_reply'])
        self.assertTrue(row['communications'][0]['replied'])

    def test_changed_unit_or_relevant_evidence_changes_question_scope(self):
        goal, candidate, _ = self.prepare()
        record = self.record(goal, candidate)
        task = next(t for t in record['pending_tasks'] if t['kind'] == 'seller_contact')
        one = question_signature(record, task['kind'], task['check_ids'])
        other = copy.deepcopy(record)
        other['product']['subject'] = 'different-unit'
        self.assertNotEqual(one, question_signature(other, task['kind'], task['check_ids']))
        unrelated = copy.deepcopy(record)
        unrelated['context']['declined_attributes'] = ['storage_gb']
        self.assertEqual(one, question_signature(unrelated, task['kind'], task['check_ids']))
        record['evidence'].append({'evidence_id': 'battery-answer', 'attribute': 'battery_health_pct', 'value': 93,
            'text': 'The offered phone shows Maximum Capacity 93%.', 'kind': 'observation',
            'subject': record['product']['subject'], 'time': 'current', 'certainty': 'asserted'})
        self.assertNotEqual(one, question_signature(record, task['kind'], task['check_ids']))

    def test_new_supported_answer_ends_the_wait_and_cannot_be_asked_again(self):
        goal, candidate, approval = self.prepare()
        self.messages.send('alice', goal, candidate, approval)
        record = self.record(goal, candidate)
        self.service.evidence('alice', goal, candidate, {'event_id': 'battery-answer',
            'expected_revision': self.repo.get('alice', goal)['revision'], 'evidence': [
                {'evidence_id': 'battery-observed', 'attribute': 'battery_health_pct', 'value': 93,
                    'text': 'The same offered phone shows Battery Health 93%.', 'kind': 'observation',
                    'subject': record['product']['subject'], 'time': 'current', 'certainty': 'asserted'}]})
        for _ in range(100):
            if not self.service.worker.run_once():
                break
        updated = self.record(goal, candidate)
        self.assertEqual(self.ask(updated)['reason'], 'requested_fact_already_supported')
        memory = GoalWorkspace(self.repo).read('alice', goal)
        row = next(c for c in memory['candidates'] if c['candidate_id'] == candidate)
        self.assertFalse(row['awaiting_reply'])
        self.assertEqual(row['state'], 'RECOMMENDABLE')
        self.assertIn({'candidate_id': candidate, 'action': 'compare_reviewed_option'}, memory['next_steps'])
