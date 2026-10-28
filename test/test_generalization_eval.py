from pathlib import Path
import tempfile
import unittest

from contracts.investigation import InvestigationDecision
from inspectbeforebuy_api.agent.tools import ToolRuntime
from inspectbeforebuy_api.investigator import Investigator
from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.object_storage import LocalObjects
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_generalization_live import load, score, seed


class GeneralizationEvalTests(unittest.TestCase):
    def test_frozen_suite_has_three_categories_two_languages_and_no_gold_in_public_input(self):
        manifest, cases, gold = load()
        self.assertEqual(len(cases), 6)
        self.assertEqual(len({c['public_input']['product']['category'] for c in cases}), 3)
        self.assertEqual(manifest['total_authorized_requests'], 6)
        for case in cases:
            self.assertEqual(case['seed'], 215)
            self.assertEqual(set(case['public_input']), {'product', 'intent', 'evidence', 'is_simulated'})
            self.assertIn(case['id'], gold)

    def test_correct_and_passive_actions_are_distinguished_before_any_paid_call(self):
        _, cases, gold = load()
        questions = {
            'g01': 'Can you select a unit with at least 90% battery health and send a screenshot of that unit?',
            'g02': '能否挑选一台电池健康度至少90%的手机，并发这台实际发货手机的截图？',
            'g03': 'Can you select a camera body with no more than 20,000 shutter actuations and send its shutter record photo?',
            'g04': '能否让仓库挑选快门不超过20000次的机身，并提供实际发货机身的快门记录照片？',
            'g05': 'Can you select a unit with at least 16 GB of RAM and send its system information screenshot?',
        }
        for case in cases:
            with self.subTest(case=case['id']), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                engine = Investigator(Store(root, database_url='', object_store=LocalObjects(root / 'attachments')),
                    model=JsonModel(ModelSettings()), sources=FixtureSources([]))
                record = seed(engine, case)
                job = engine.repo.resume(record['case_id'], record['revision'], 'offline-test')
                job = engine.repo.claim('offline-eval')
                actions = [] if case['id'] == 'g06' else [{'tool': 'prepare_seller_question', 'params': {
                    'check_ids': list(record['checks']), 'question': questions[case['id']]}}]
                decision = InvestigationDecision.model_validate({'schema_version': 'investigation-decision-v1',
                    'checks': [], 'assertions': [], 'assumptions': [], 'actions': actions,
                    'disposition': 'WAIT', 'reason': 'Fixture control', 'review': None})
                engine.apply(record, decision)
                runtime = ToolRuntime(engine.repo, job, record, engine.handlers(job), permissions={'research'})
                for action in decision.actions:
                    runtime.call(action.tool, action.params, permissions={'research'})
                self.assertTrue(score(record, decision, gold[case['id']])['passed'])
                if actions:
                    passive = decision.model_copy(update={'actions': []})
                    self.assertFalse(score(record, passive, gold[case['id']])['passed'])
                self.assertEqual(engine.repo.trace(record['case_id'])['model_requests'], [])

    def test_phase_budget_counts_every_reservation_and_rejects_seventh_request(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = ProviderBudget(Path(directory) / 'budget.sqlite3', limit=6)
            for _ in range(3):
                budget.reserve(1, 'fixture')
            with self.assertRaises(ModelError):
                budget.reserve(1, 'fixture')
            for _ in range(3):
                budget.reserve(2, 'fixture')
            with self.assertRaises(ModelError):
                budget.reserve(2, 'fixture')
            self.assertEqual(budget.remaining, 0)


if __name__ == '__main__':
    unittest.main()
