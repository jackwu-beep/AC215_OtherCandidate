"""G01 regression: seller questions cover every buyer requirement that still lacks evidence, and nothing else.

Fixture only: no model spend, no seller messages. The planner fixture returns WAIT without actions so the controller
fallback has to produce the seller question itself; other fixtures propose questions the policy must withhold."""
from dataclasses import replace
import json
import tempfile
import unittest

from inspectbeforebuy_api.goal_messages import GoalMessages
from inspectbeforebuy_api.investigation_questions import (CONTROLLER_QUESTION_ORIGIN, PENDING_TASK_LIMIT, QUESTION_BODY_BUDGET,
    SELLER_MESSAGE_LIMIT, batch_missing_questions, compact_condition, key_check_ids, missing_evidence_question)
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


class CuriousModel(StagingModel):
    """Planner fixture that adds a cosmetic (material) check and asks the seller about it together with the buyer
    requirements; the policy must keep only the buyer requirements that still lack evidence."""

    def complete(self, messages):
        response = super().complete(messages)
        state = json.loads(messages[-1]['content'])
        if state.get('model_role') != 'planner':
            return response
        data = json.loads(json.dumps(response.data))
        data['checks'].append({'attribute': 'cosmetic_scratches', 'question': 'Does the back glass show scratches?',
            'why_material': 'Model curiosity, not a buyer requirement.', 'importance': 'material', 'applicability': 'APPLICABLE',
            'origin': 'model_prior', 'evidence_kind': 'observation'})
        attributes = ['cosmetic_scratches'] + [r['attribute'] for r in state['intent']['requirements']]
        data['actions'] = [{'tool': 'prepare_seller_question', 'params': {'check_attributes': attributes,
            'question': 'Could you confirm the current unit ' + ', '.join(attributes) + ' and send supporting evidence, if available?'}}]
        data['disposition'] = 'WAIT'
        return replace(response, data=data)


def requirements(count):
    rows = [{'requirement_id': a, 'attribute': a, 'operator': op, 'target': value, 'evidence_kind': 'observation'} for a, op, value in BASE[:count]]
    for index in range(len(rows), count):
        name = 'custom_check_%02d' % index
        rows.append({'requirement_id': name, 'attribute': name, 'operator': 'eq', 'target': True, 'evidence_kind': 'observation'})
    return rows


class QuestionPolicyUnitTests(unittest.TestCase):
    def test_question_contract_limits_text_not_bound_checks(self):
        schema = Question.model_json_schema()['properties']
        self.assertNotIn('maxItems', schema['check_ids'])
        self.assertEqual(schema['question']['maxLength'], SELLER_MESSAGE_LIMIT)
        ids = ['check_%02d' % i for i in range(20)]
        self.assertEqual(Question(check_ids=ids, question='Could you confirm these twenty conditions for the unit?').check_ids, ids)

    def test_compact_wording_keeps_thresholds_and_units(self):
        rows = [{'check_id': 'a', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90},
            {'check_id': 'b', 'attribute': 'storage_gb', 'operator': 'gte', 'target': 256},
            {'check_id': 'c', 'attribute': 'carrier_unlocked', 'operator': 'eq', 'target': True},
            {'check_id': 'd', 'attribute': 'activation_lock_disabled', 'operator': 'eq', 'target': True}]
        self.assertEqual([compact_condition(r) for r in rows], ['battery health ≥ 90%', 'storage ≥ 256 GB', 'carrier unlocked', 'activation lock disabled'])
        self.assertEqual(compact_condition({'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200}), 'total price ≤ 200 USD')
        self.assertEqual(compact_condition({'attribute': 'face_id_working', 'operator': 'eq', 'target': False}), 'not face id working')
        text = missing_evidence_question(rows)
        self.assertLessEqual(len(text), QUESTION_BODY_BUDGET)
        self.assertIn('battery health ≥ 90% (Battery Health screenshot)', text)
        self.assertIn('storage ≥ 256 GB', text)
        many = [{'check_id': 'c%02d' % i, 'attribute': 'custom_check_%02d' % i, 'operator': 'eq', 'target': True} for i in range(20)]
        actions, deferred, reasons = batch_missing_questions(many, pending_tasks=[], planned_actions=[])
        self.assertTrue(all(len(a['params']['question']) <= QUESTION_BODY_BUDGET for a in actions))
        self.assertEqual(len(actions), PENDING_TASK_LIMIT)
        self.assertEqual([i for a in actions for i in a['params']['check_ids']] + [f['check_id'] for f in deferred], [f['check_id'] for f in many])
        self.assertIn('message_length_budget', reasons)
        self.assertEqual(batch_missing_questions(rows, pending_tasks=[], planned_actions=[])[1:], ([], []))

    def test_key_checks_are_required_applicable_undeclined_and_unsupported(self):
        record = {'context': {'declined_attributes': ['imei']}, 'checks': {
            'req': {'importance': 'required', 'applicability': 'APPLICABLE', 'attribute': 'battery'},
            'met': {'importance': 'required', 'applicability': 'APPLICABLE', 'attribute': 'storage'},
            'mat': {'importance': 'material', 'applicability': 'APPLICABLE', 'attribute': 'scratches'},
            'na': {'importance': 'required', 'applicability': 'NOT_APPLICABLE', 'attribute': 'lens'},
            'dec': {'importance': 'required', 'applicability': 'APPLICABLE', 'attribute': 'imei'}}}
        findings = {'met': {'requirement_status': 'MET', 'evidence_status': 'SUPPORTED'}, 'req': {'requirement_status': 'UNKNOWN', 'evidence_status': 'NONE'}}
        self.assertEqual(key_check_ids(record, findings, ['req', 'met', 'mat', 'na', 'dec', 'missing']), ['req'])


class QuestionPolicyFlowTests(unittest.TestCase):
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
    def note(record, prefix='missing_evidence_question'):
        return next((n for n in record['decision_reconciliation'] if n['kind'].startswith(prefix)), None)

    def engine(self, goal, owner='alice'):
        return self.worker.engine({'goal_id': goal, 'owner_id': owner, 'requirements_revision': self.repo.get(owner, goal)['requirements_revision']})

    def rerun(self, goal, candidate, event, owner='alice'):
        """Queue one more investigation round for the same case without any input change, as a continuation would."""
        def apply(db, current):
            self.repo.enqueue(db, current, 'INVESTIGATE', ['rerun', event], candidate_id=candidate['candidate_id'], payload={'resume_case': True})
        self.repo.mutate(owner, goal, event, self.repo.get(owner, goal)['revision'], {'rerun': event}, apply)
        self.drain()
        return self.service.cases.get(candidate['case_id'])

    def test_drafts_cover_open_requirements_within_the_message_limit(self):
        for count in (1, 3, 4, 9, 20):
            with self.subTest(gaps=count):
                goal = self.run_goal(count, owner='owner-' + str(count))
                records = self.records(goal, owner='owner-' + str(count))
                self.assertEqual(len(records), 2)
                for record in records:
                    ids = self.check_ids(record)
                    self.assertEqual((record['status'], record['last_error']), ('WAITING', None))
                    drafts = self.drafts(record)
                    note = self.note(record)
                    asked = [i for t in drafts for i in t['check_ids']]
                    self.assertEqual(asked, ids[:len(asked)])
                    self.assertEqual((note['kind'], note['check_ids'], note['asked_check_ids'], note['deferred_check_ids']),
                        ('missing_evidence_question_added', ids, asked, ids[len(asked):]))
                    self.assertLessEqual(len(drafts), PENDING_TASK_LIMIT)
                    for draft in drafts:
                        self.assertLessEqual(len(draft['text']), SELLER_MESSAGE_LIMIT)
                        self.assertTrue(draft['requires_explicit_send_approval'])
                        self.assertEqual(draft['origin'], CONTROLLER_QUESTION_ORIGIN)
                    self.assertIn('battery health at least 90%', drafts[0]['text'])
                    if count >= 2:
                        self.assertIn('at least 256 GB of total storage', drafts[0]['text'])
                    if count <= 4:
                        self.assertEqual([t['check_ids'] for t in drafts], [ids])
                        self.assertGreaterEqual(len(drafts[0]['text']), 100)
                        self.assertEqual(note['deferred_reasons'], [])
                    else:
                        self.assertIn('message_length_budget', note['deferred_reasons'])
                    findings = {f['requirement_id']: f['requirement_status'] for f in record['result']['findings'] if f.get('requirement_id')}
                    self.assertEqual(sorted(findings), sorted(r['requirement_id'] for r in requirements(count)))
                    self.assertTrue(all(status == 'UNKNOWN' for status in findings.values()))
                    self.assertNotEqual(record['result']['suitability'], 'SUITABLE')

    def test_repeated_rounds_do_not_duplicate_drafts_and_keep_deferred_gaps_recorded(self):
        goal = self.run_goal(20)
        candidate = self.repo.candidates('alice', goal)[0]
        first = self.service.cases.get(candidate['case_id'])
        ids = self.check_ids(first)
        self.assertEqual(len(self.drafts(first)), PENDING_TASK_LIMIT)
        deferred = self.note(first)['deferred_check_ids']
        self.assertTrue(deferred)
        second = self.rerun(goal, candidate, 'round-2')
        self.assertEqual((second['status'], second['last_error']), ('WAITING', None))
        self.assertEqual(self.drafts(second), self.drafts(first))
        note = self.note(second)
        self.assertEqual((note['kind'], note['check_ids'], note['deferred_check_ids']), ('missing_evidence_question_deferred', deferred, deferred))
        self.assertEqual(note['deferred_reasons'], ['pending_task_limit'])
        self.assertEqual([i for t in self.drafts(second) for i in t['check_ids']] + deferred, ids)

    def test_model_question_is_trimmed_to_buyer_requirements_without_evidence(self):
        self.build(CuriousModel())
        goal = self.run_goal(2)
        for record in self.records(goal):
            ids = self.check_ids(record)
            cosmetic = next(c['check_id'] for c in record['checks'].values() if c['attribute'] == 'cosmetic_scratches')
            self.assertEqual((record['status'], record['last_error']), ('WAITING', None))
            drafts = self.drafts(record)
            self.assertEqual([t['check_ids'] for t in drafts], [ids])
            self.assertNotIn(cosmetic, drafts[0]['check_ids'])
            self.assertNotIn('scratch', drafts[0]['text'].lower())
            withheld = self.note(record, 'seller_question_withheld')
            self.assertEqual(withheld['kept_check_ids'], ids)
            self.assertIn(cosmetic, withheld['original_action']['params']['check_ids'])
            self.assertIsNone(self.note(record))

    def test_no_seller_question_when_every_requirement_is_supported(self):
        self.build(CuriousModel())
        goal = self.run_goal(1)
        candidate = self.repo.candidates('alice', goal)[0]
        before = self.service.cases.get(candidate['case_id'])
        self.assertEqual(len(self.drafts(before)), 1)
        self.service.evidence('alice', goal, candidate['candidate_id'], {'event_id': 'battery',
            'expected_revision': self.repo.get('alice', goal)['revision'], 'evidence': [
                {'evidence_id': 'battery-observation', 'attribute': 'battery_health_pct', 'value': 93,
                    'text': 'Battery Health screen of the offered phone shows Maximum Capacity 93%.', 'kind': 'observation',
                    'subject': before['product']['subject'], 'time': 'current', 'certainty': 'asserted'}]})
        self.drain()
        after = self.service.cases.get(candidate['case_id'])
        self.assertIsNone(after['last_error'])
        self.assertEqual(self.drafts(after), [])
        self.assertIsNone(self.note(after))
        withheld = self.note(after, 'seller_question_withheld')
        self.assertEqual(withheld,self.note(before,'seller_question_withheld'))
        self.assertTrue(after.get('evidence_review_transition'))
        self.assertEqual(after['result']['suitability'],'SUITABLE')
        self.assertTrue(after['result']['coverage_reviewed'])
        battery = next(f for f in after['result']['findings'] if f.get('requirement_id') == 'battery_health_pct')
        self.assertEqual((battery['requirement_status'], battery['evidence_status']), ('MET', 'SUPPORTED'))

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

    def test_sent_question_is_not_asked_again_after_unrelated_evidence(self):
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
        handler = self.engine(goal).handlers({})['prepare_seller_question']
        self.assertEqual(handler(after, {'check_ids': draft['check_ids'][:1], 'question': 'Could you confirm battery health of the unit?'})['reason'],
            'already_awaiting_same_evidence')

    def test_declined_evidence_path_is_left_out(self):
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
