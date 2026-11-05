import copy
import json
import tempfile
import unittest

from inspectbeforebuy_api.goal_planner import validate_plan
from inspectbeforebuy_api.llm import Completion
from inspectbeforebuy_api.purchase_goal_service import GoalService
from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.staging import StagingModel
from inspectbeforebuy_api.tracking_store import Store
from test.test_purchase_goal_worker import GoalFixture, MarketFixture


class RevisionReviewer(StagingModel):
    def __init__(self):
        self.calls = 0

    def complete(self, packet):
        self.calls += 1
        if self.calls == 1:
            return Completion({'schema_version': 'investigation-review-v1', 'decision': 'REVISE',
                'issues': [{'kind': 'coverage', 'reason': 'Explain current support before completion', 'required_fix': 'Explain the current facts'}],
                'reason': 'One bounded revision'}, 'fixture', 'revision-fixture')
        return super().complete(packet)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.worker = GoalWorker(Store(self.temp.name), goal_model=GoalFixture(), planner_model=StagingModel(),
            reviewer_model=RevisionReviewer(), market=MarketFixture((160,)), sources=FixtureSources([]))
        self.service, self.repo = GoalService(self.worker), self.worker.repo

    def tearDown(self):
        self.temp.cleanup()

    def drain(self):
        for _ in range(100):
            if not self.worker.run_once():
                return
        self.fail('worker did not idle')

    def blocked(self):
        goal = self.repo.create('alice', {'event_id': 'one', 'request': 'A phone at most USD 200 before tax', 'budget_scope': 'before_tax',
            'limits': {'investigations': 1, 'model_requests': 4}})
        self.drain()
        current = self.service.view('alice', goal['goal_id'])
        self.assertEqual(current['candidates'][0]['status'], 'NEEDS_REVIEW')
        return current

    def test_explicit_expansion_and_continue_preserve_case_and_admission(self):
        current = self.blocked()
        goal_id, candidate = current['goal_id'], current['candidates'][0]
        self.repo.expand('alice', goal_id, 'expand', current['revision'], {**current['limits'], 'model_requests': 6})
        revision = self.repo.get('alice', goal_id)['revision']
        action = {'event_id': 'continue', 'expected_revision': revision, 'action': 'continue_candidate', 'candidate_id': candidate['candidate_id']}
        self.service.action('alice', goal_id, action)
        self.service.action('alice', goal_id, action)
        self.drain()
        final = self.service.view('alice', goal_id)
        self.assertEqual(final['recommendations'], [candidate['candidate_id']])
        self.assertEqual(final['candidates'][0]['case_id'], candidate['case_id'])
        self.assertEqual(final['allowances']['investigations_used'], 1)
        self.assertEqual(final['model_requests_used'], 5)

    def test_continue_cannot_bypass_unknown_provider_outcome(self):
        current = self.blocked()
        candidate = current['candidates'][0]
        with self.repo.store.connect() as db:
            raw = json.loads(db.execute('SELECT payload FROM purchase_goal_requests WHERE goal_id=? ORDER BY rowid DESC LIMIT 1', (current['goal_id'],)).fetchone()[0])
            raw['config']['candidate_id'] = candidate['candidate_id']
            db.execute('INSERT INTO purchase_goal_requests VALUES(?,?,?,?)', ('unknown-call', current['goal_id'], 'UNKNOWN', json.dumps(raw)))
        with self.assertRaises(ValueError):
            self.service.action('alice', current['goal_id'], {'event_id': 'continue', 'expected_revision': current['revision'],
                'action': 'continue_candidate', 'candidate_id': candidate['candidate_id']})

    def test_only_explanatory_prose_is_bounded_and_raw_decision_is_preserved(self):
        goal = {'request': 'A phone', 'requirements': [], 'model_guidance': []}
        raw = {'title': 'Phone', 'category': 'phone', 'rationale': 'Explanation ' * 150, 'queries': ['used phone']}
        saved = copy.deepcopy(raw)
        plan, intent = validate_plan(raw, goal)
        self.assertLessEqual(len(plan['rationale']), 1600)
        self.assertTrue(plan['rationale'].endswith('[shortened]'))
        self.assertEqual(raw, saved)
        with self.assertRaises(ValueError):
            validate_plan({**raw, 'queries': ['a', 'b', 'c', 'd']}, goal)

    def test_reason_length_repairs_do_not_change_authoritative_review_or_plan_fields(self):
        from inspectbeforebuy_api.investigation_reconciliation import parse_plan, parse_review
        plan = {'schema_version': 'investigation-plan-v1', 'checks': [], 'assertions': [], 'assumptions': [], 'actions': [],
            'disposition': 'FINISH', 'reason': 'Detailed supporting explanation. ' * 100}
        original = copy.deepcopy(plan)
        parsed, repairs = parse_plan(plan)
        self.assertEqual(parsed.disposition, 'FINISH')
        self.assertLessEqual(len(parsed.reason), 2000)
        self.assertEqual(plan, original)
        self.assertEqual(repairs[0]['field'], 'reason')
        audit = {'schema_version': 'investigation-review-v1', 'decision': 'REVISE', 'reason': plan['reason'],
            'issues': [{'kind': 'coverage', 'reason': 'One actual missing check', 'required_fix': 'Inspect the missing condition'}]}
        record = {'sources': {}, 'evidence': [], 'checks': {}}
        review, repairs = parse_review(audit, record)
        self.assertEqual(review.decision, 'REVISE')
        self.assertEqual(review.issues[0].required_fix, 'Inspect the missing condition')
        with self.assertRaises(ValueError):
            parse_review({**audit, 'decision': 'APPROVE'}, record)
