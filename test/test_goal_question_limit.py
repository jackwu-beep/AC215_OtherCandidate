"""G01 regression: more unresolved buyer requirements than one seller question may bind.

Fixture only: no model spend, no seller messages. The planner fixture returns WAIT without actions so the controller
fallback has to produce every seller question itself."""
from dataclasses import replace
import tempfile
import unittest

from contracts.investigation import PlannerDecision
from inspectbeforebuy_api.goal_messages import GoalMessages
from inspectbeforebuy_api.investigation_questions import (PENDING_TASK_LIMIT, QUESTION_CHECK_LIMIT, ROUND_ACTION_LIMIT,
    CONTROLLER_QUESTION_ORIGIN, batch_missing_questions)
from inspectbeforebuy_api.investigator import Question
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_goal_messages import FakeAccount, FakeMessages
from test.test_purchase_goal_worker import GoalFixture, MarketFixture

BASE = [('battery_health_pct', 'gte', 90), ('storage_gb', 'gte', 256), ('carrier_unlocked', 'eq', True), ('activation_lock_disabled', 'eq', True)]


class NoQuestionModel(StagingModel):
    """Planner fixture that reports every requirement check but never proposes a seller question."""

    def complete(self, messages):
        response = super().complete(messages)
        return replace(response, data={**response.data, 'actions': []})


class HumanCheckModel(NoQuestionModel):
    """Planner fixture that, once checks exist, also asks the buyer to inspect two custom conditions in person."""

    def complete(self, messages):
        import json
        response = super().complete(messages)
        state = json.loads(messages[-1]['content'])
        if state.get('model_role') != 'planner':
            return response
        wanted = [c['check_id'] for c in state.get('checks', {}).values() if c['attribute'] in ('custom_check_09', 'custom_check_10')]
        actions = [{'tool': 'request_human_check', 'params': {'check_ids': [check], 'choices': ['meets', 'does_not_meet'],
            'question': 'Could you inspect this condition on the unit in person?'}} for check in wanted]
        return replace(response, data={**response.data, 'actions': actions, 'disposition': 'WAIT'})


def requirements(count):
    rows = [{'requirement_id': a, 'attribute': a, 'operator': op, 'target': value, 'evidence_kind': 'observation'} for a, op, value in BASE[:count]]
    for index in range(len(rows), count):
        name = 'custom_check_%02d' % index
        rows.append({'requirement_id': name, 'attribute': name, 'operator': 'eq', 'target': True, 'evidence_kind': 'observation'})
    return rows


class BatchHelperTests(unittest.TestCase):
    def test_limits_match_the_planner_contracts(self):
        self.assertEqual(Question.model_json_schema()['properties']['check_ids']['maxItems'], QUESTION_CHECK_LIMIT)
        self.assertEqual(PlannerDecision.model_json_schema()['properties']['actions']['maxItems'], ROUND_ACTION_LIMIT)

    def test_batches_follow_question_round_and_pending_limits(self):
        findings = [{'check_id': 'c%02d' % i, 'attribute': 'check_%02d' % i, 'operator': 'eq', 'target': True} for i in range(20)]
        for count, expected_questions, expected_deferred in ((1, 1, 0), (3, 1, 0), (4, 2, 0), (9, 3, 0), (20, 3, 11)):
            actions, deferred, reasons = batch_missing_questions(findings[:count], pending_tasks=[], planned_actions=[])
            self.assertEqual(len(actions), expected_questions, count)
            self.assertEqual(len(deferred), expected_deferred, count)
            self.assertTrue(all(len(a['params']['check_ids']) <= QUESTION_CHECK_LIMIT for a in actions))
            asked = [i for a in actions for i in a['params']['check_ids']]
            self.assertEqual(asked + [f['check_id'] for f in deferred], [f['check_id'] for f in findings[:count]])
            self.assertEqual(reasons, ['pending_task_limit', 'round_action_limit'] if expected_deferred else [])
        actions, deferred, reasons = batch_missing_questions(findings[:4], pending_tasks=[{}] * PENDING_TASK_LIMIT, planned_actions=[])
        self.assertEqual((actions, len(deferred), reasons), ([], 4, ['pending_task_limit']))
        actions, deferred, reasons = batch_missing_questions(findings[:4], pending_tasks=[{}] * (PENDING_TASK_LIMIT - 1), planned_actions=[{}] * (ROUND_ACTION_LIMIT - 1))
        self.assertEqual(len(actions), 1)
        self.assertEqual(sorted(reasons), ['pending_task_limit', 'round_action_limit'])
        self.assertIn('≥ 90', batch_missing_questions([{'check_id': 'b', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90}],
            pending_tasks=[], planned_actions=[])[0][0]['params']['question'])


class QuestionLimitFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.build(NoQuestionModel())

    def build(self, planner):
        self.worker = GoalWorker(Store(self.temp.name), goal_model=GoalFixture(), planner_model=planner,
            reviewer_model=StagingModel(), market=MarketFixture(), sources=FixtureSources([]))
        self.repo = self.worker.repo
        self.service = GoalService(self.worker)

    def tearDown(self):
        self.temp.cleanup()

    def run_goal(self, count, owner='alice'):
        goal = self.repo.create(owner, {'event_id': 'gaps-' + str(count), 'request': 'A phone with explicitly verified conditions',
            'category': 'phone', 'requirements': requirements(count), 'is_simulated': True})
        self.drain()
        return goal['goal_id']

    def drain(self):
        for _ in range(300):
            if not self.worker.run_once():
                return
        raise RuntimeError('worker_did_not_become_idle')

    def records(self, goal, owner='alice'):
        return [self.service.cases.get(c['case_id']) for c in self.repo.candidates(owner, goal)]

    def check_ids(self, record):
        order = [r['requirement_id'] for r in record['intent']['requirements']]
        return [next(c['check_id'] for c in record['checks'].values() if c['requirement_id'] == requirement) for requirement in order]

    @staticmethod
    def drafts(record):
        return [t for t in record['pending_tasks'] if t['kind'] == 'seller_contact' and t['status'] == 'PENDING']

    @staticmethod
    def note(record):
        return next((n for n in record['decision_reconciliation'] if n['kind'].startswith('missing_evidence_question')), None)

    def engine(self, goal, owner='alice'):
        return self.worker.engine({'goal_id': goal, 'owner_id': owner, 'requirements_revision': self.repo.get(owner, goal)['requirements_revision']})

    def rerun(self, goal, candidate, event, owner='alice'):
        """Queue one more investigation round for the same case without any input change, as a continuation would."""
        def apply(db, current):
            self.repo.enqueue(db, current, 'INVESTIGATE', ['rerun', event], candidate_id=candidate['candidate_id'], payload={'resume_case': True})
        self.repo.mutate(owner, goal, event, self.repo.get(owner, goal)['revision'], {'rerun': event}, apply)
        self.drain()
        return self.service.cases.get(candidate['case_id'])

    def test_every_gap_count_yields_bounded_drafts_without_schema_errors(self):
        for count in (1, 3, 4, 9, 20):
            with self.subTest(gaps=count):
                goal = self.run_goal(count, owner='owner-' + str(count))
                records = self.records(goal, owner='owner-' + str(count))
                self.assertEqual(len(records), 2)
                for record in records:
                    ids = self.check_ids(record)
                    self.assertEqual((record['status'], record['last_error']), ('WAITING', None))
                    drafts = self.drafts(record)
                    self.assertEqual(len(drafts), 1)
                    asked = min(count, QUESTION_CHECK_LIMIT * ROUND_ACTION_LIMIT)
                    self.assertEqual(drafts[0]['check_ids'], ids[:asked])
                    self.assertTrue(drafts[0]['requires_explicit_send_approval'])
                    if count > QUESTION_CHECK_LIMIT:
                        self.assertEqual(drafts[0]['origin'], CONTROLLER_QUESTION_ORIGIN)
                        self.assertTrue(all(len(t['check_ids']) <= QUESTION_CHECK_LIMIT for t in record['task_history'] if t['status'] == 'STALE'))
                    self.assertIn('battery health', drafts[0]['text'].lower())
                    self.assertIn('90', drafts[0]['text'])
                    if count >= 2:
                        self.assertIn('≥ 256', drafts[0]['text'])
                    note = self.note(record)
                    self.assertEqual(note['kind'], 'missing_evidence_question_added')
                    self.assertEqual((note['check_ids'], note['asked_check_ids'], note['deferred_check_ids']), (ids, ids[:asked], ids[asked:]))
                    self.assertEqual(note['deferred_reasons'], ['pending_task_limit', 'round_action_limit'] if count > asked else [])
                    findings = {f['requirement_id']: f['requirement_status'] for f in record['result']['findings'] if f.get('requirement_id')}
                    self.assertEqual(sorted(findings), sorted(r['requirement_id'] for r in requirements(count)))
                    self.assertTrue(all(status == 'UNKNOWN' for status in findings.values()))
                    self.assertNotEqual(record['result']['suitability'], 'SUITABLE')

    def test_later_rounds_extend_the_same_unsent_draft_until_every_gap_is_asked(self):
        goal = self.run_goal(20)
        candidate = self.repo.candidates('alice', goal)[0]
        record = self.service.cases.get(candidate['case_id'])
        ids = self.check_ids(record)
        self.assertEqual(self.drafts(record)[0]['check_ids'], ids[:9])
        second = self.rerun(goal, candidate, 'round-2')
        self.assertEqual((second['status'], second['last_error']), ('WAITING', None))
        self.assertEqual([t['check_ids'] for t in self.drafts(second)], [ids[:15]])
        self.assertEqual(self.note(second)['deferred_check_ids'], ids[15:])
        self.assertEqual(self.note(second)['deferred_reasons'], ['pending_task_limit'])
        third = self.rerun(goal, candidate, 'round-3')
        self.assertEqual([t['check_ids'] for t in self.drafts(third)], [ids])
        self.assertEqual(self.note(third)['deferred_check_ids'], [])
        self.assertLessEqual(len(self.drafts(third)[0]['text']), 2000)
        self.assertTrue(all('custom check %02d = True' % index in self.drafts(third)[0]['text'] for index in range(4, 20)))
        fourth = self.rerun(goal, candidate, 'round-4')
        self.assertEqual((fourth['status'], fourth['last_error']), ('WAITING', None))
        self.assertEqual(self.drafts(fourth), self.drafts(third))
        self.assertIsNone(self.note(fourth))
        self.assertEqual(len([t for t in fourth['pending_tasks'] if t['status'] == 'PENDING']), 1)

    def test_pending_task_limit_defers_the_remaining_gaps_without_an_error(self):
        self.build(HumanCheckModel())
        goal = self.run_goal(20)
        candidate = self.repo.candidates('alice', goal)[0]
        record = self.service.cases.get(candidate['case_id'])
        ids = self.check_ids(record)
        self.assertEqual((record['status'], record['last_error']), ('WAITING', None))
        self.assertEqual(sorted(t['kind'] for t in record['pending_tasks']), ['human_check', 'human_check', 'seller_contact'])
        self.assertEqual([t['check_ids'] for t in self.drafts(record)], [ids[:3]])
        self.assertEqual(self.note(record)['deferred_reasons'], ['round_action_limit'])
        self.assertEqual(self.note(record)['deferred_check_ids'], ids[3:9] + ids[11:])
        second = self.rerun(goal, candidate, 'round-2')
        self.assertEqual((second['status'], second['last_error']), ('WAITING', None))
        self.assertEqual(len(second['pending_tasks']), PENDING_TASK_LIMIT)
        self.assertEqual([t['check_ids'] for t in self.drafts(second)], [ids[:3]])
        note = self.note(second)
        self.assertEqual(note['kind'], 'missing_evidence_question_deferred')
        self.assertEqual(note['deferred_check_ids'], ids[3:9] + ids[11:])
        self.assertEqual(note['deferred_reasons'], ['pending_task_limit'])
        findings = {f['requirement_id']: f['requirement_status'] for f in second['result']['findings'] if f.get('requirement_id')}
        self.assertEqual(len(findings), 20)

    def test_supported_storage_is_not_asked_again_while_other_gaps_are(self):
        goal = self.run_goal(4)
        candidate = self.repo.candidates('alice', goal)[0]
        before = self.service.cases.get(candidate['case_id'])
        self.service.evidence('alice', goal, candidate['candidate_id'], {'event_id': 'storage',
            'expected_revision': self.repo.get('alice', goal)['revision'], 'evidence': [
                {'evidence_id': 'storage-observation', 'attribute': 'storage_gb', 'value': 256,
                    'text': 'The offered phone settings screen shows 256 GB capacity.', 'kind': 'observation',
                    'subject': before['product']['subject'], 'time': 'current', 'certainty': 'asserted'}]})
        self.drain()
        record = self.service.cases.get(candidate['case_id'])
        ids = self.check_ids(record)
        self.assertEqual((record['status'], record['last_error']), ('WAITING', None))
        drafts = self.drafts(record)
        self.assertEqual([t['check_ids'] for t in drafts], [[ids[0], ids[2], ids[3]]])
        self.assertNotIn('storage', drafts[0]['text'].lower())
        self.assertNotIn('256', drafts[0]['text'])
        self.assertEqual(self.note(record)['check_ids'], [ids[0], ids[2], ids[3]])
        storage = next(f for f in record['result']['findings'] if f.get('requirement_id') == 'storage_gb')
        self.assertEqual((storage['requirement_status'], storage['evidence_status']), ('MET', 'SUPPORTED'))

    def test_sent_batch_is_not_asked_again_after_unrelated_evidence(self):
        goal = self.run_goal(4)
        candidate = self.repo.candidates('alice', goal)[0]
        record = self.service.cases.get(candidate['case_id'])
        draft = self.drafts(record)[0]
        provider = FakeMessages()
        messages = GoalMessages(self.service, accounts=FakeAccount(), client_factory=lambda owner: provider)
        messages.send('alice', goal, candidate['candidate_id'], {'event_id': 'approve', 'expected_revision': self.repo.get('alice', goal)['revision'],
            'task_id': draft['task_id'], 'text': draft['text'], 'confirmed': True})
        self.assertEqual(len(provider.sends), 1)
        self.assertEqual([m['status'] for m in messages.list('alice', goal, candidate['candidate_id'])['outgoing']], ['SENT'])
        self.service.evidence('alice', goal, candidate['candidate_id'], {'event_id': 'cosmetics',
            'expected_revision': self.repo.get('alice', goal)['revision'], 'evidence': [
                {'evidence_id': 'scratch-note', 'attribute': 'cosmetic_scratches', 'value': 'light',
                    'text': 'Light scratches visible on the back glass of the offered phone.', 'kind': 'observation',
                    'subject': record['product']['subject'], 'time': 'current', 'certainty': 'asserted'}]})
        self.drain()
        after = self.service.cases.get(candidate['case_id'])
        self.assertEqual((after['status'], after['last_error']), ('WAITING', None))
        self.assertEqual(self.drafts(after), [])
        self.assertIsNone(self.note(after))
        self.assertEqual(len(provider.sends), 1)
        self.assertTrue(any(t['task_id'] == draft['task_id'] and t['status'] == 'HISTORICAL' for t in after['task_history']))
        engine = self.engine(goal)
        handler = engine.handlers({})['prepare_seller_question']
        self.assertEqual(handler(after, {'check_ids': draft['check_ids'][:1], 'question': 'Could you confirm battery health of the unit?'})['reason'],
            'already_awaiting_same_evidence')

    def test_declined_evidence_path_is_left_out_of_the_batch(self):
        goal = self.run_goal(4)
        candidate = self.repo.candidates('alice', goal)[0]
        engine = self.engine(goal)
        record = engine.repo.get(candidate['case_id'])
        ids = self.check_ids(record)
        engine.repo.evidence(candidate['case_id'], record['revision'], 'declined', [], context={'declined_attributes': ['carrier_unlocked']})
        after = self.rerun(goal, candidate, 'after-decline')
        self.assertEqual((after['status'], after['last_error']), ('WAITING', None))
        self.assertEqual(after['context']['declined_attributes'], ['carrier_unlocked'])
        self.assertEqual([t['check_ids'] for t in self.drafts(after)], [[ids[0], ids[1], ids[3]]])
        self.assertNotIn('carrier', self.drafts(after)[0]['text'].lower())
        self.assertEqual(self.note(after)['check_ids'], [ids[0], ids[1], ids[3]])


if __name__ == '__main__':
    unittest.main()
