"""G01 regression: seller questions cover every buyer requirement that still lacks evidence, and nothing else.

Fixture only: no model spend, no seller messages. The planner fixture returns WAIT without actions so the controller
fallback has to produce the seller question itself; other fixtures propose questions the policy must withhold."""
from dataclasses import replace
import json
import tempfile
import unittest

from inspectbeforebuy_api.goal_messages import GoalMessages
from inspectbeforebuy_api.investigation_questions import CONTROLLER_QUESTION_ORIGIN, key_check_ids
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
    def test_question_contract_no_longer_limits_bound_checks(self):
        schema = Question.model_json_schema()['properties']['check_ids']
        self.assertNotIn('maxItems', schema)
        ids = ['check_%02d' % i for i in range(20)]
        self.assertEqual(Question(check_ids=ids, question='Could you confirm these twenty conditions for the unit?').check_ids, ids)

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

    def test_one_draft_covers_every_open_requirement_for_any_gap_count(self):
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
                    self.assertEqual(drafts[0]['check_ids'], ids)
                    self.assertTrue(drafts[0]['requires_explicit_send_approval'])
                    self.assertEqual(drafts[0]['origin'], CONTROLLER_QUESTION_ORIGIN)
                    self.assertIn('90', drafts[0]['text'])
                    if count >= 2:
                        self.assertIn('≥ 256', drafts[0]['text'])
                    note = self.note(record)
                    self.assertEqual((note['kind'], note['check_ids'], note['asked_check_ids']), ('missing_evidence_question_added', ids, ids))
                    findings = {f['requirement_id']: f['requirement_status'] for f in record['result']['findings'] if f.get('requirement_id')}
                    self.assertEqual(sorted(findings), sorted(r['requirement_id'] for r in requirements(count)))
                    self.assertTrue(all(status == 'UNKNOWN' for status in findings.values()))
                    self.assertNotEqual(record['result']['suitability'], 'SUITABLE')

    def test_repeated_rounds_keep_the_single_draft_without_duplicates(self):
        goal = self.run_goal(20)
        candidate = self.repo.candidates('alice', goal)[0]
        first = self.service.cases.get(candidate['case_id'])
        ids = self.check_ids(first)
        second = self.rerun(goal, candidate, 'round-2')
        self.assertEqual((second['status'], second['last_error']), ('WAITING', None))
        self.assertEqual(self.drafts(second), self.drafts(first))
        self.assertEqual([t['check_ids'] for t in self.drafts(second)], [ids])
        self.assertIsNone(self.note(second))
        self.assertEqual(len([t for t in second['pending_tasks'] if t['status'] == 'PENDING']), 1)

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
        self.assertEqual(withheld['kept_check_ids'], [])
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
