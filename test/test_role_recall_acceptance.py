import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from contracts.investigation import PlannerDecision
from inspectbeforebuy_api.investigator import Investigator, assess
from inspectbeforebuy_api.llm import Completion, ModelError, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.research_sources import FixtureSources
from inspectbeforebuy_api.tracking_store import Store
from scripts.check_role_recall_live import LedgerModel, scenario, score


class RecallAcceptanceTests(unittest.TestCase):
    def states(self):
        world, update, gold = scenario()
        with tempfile.TemporaryDirectory() as directory:
            engine = Investigator(Store(Path(directory), database_url=''), sources=FixtureSources([]))
            record = engine.repo.create(world, 'offline-recall-scoring')
            rows = [{**r, 'importance': 'required', 'applicability': 'APPLICABLE', 'origin': 'buyer',
                'question': 'Does the offered unit satisfy this requirement?', 'why_material': 'Explicit buyer requirement.'}
                for r in world['intent']['requirements']]
            decision = PlannerDecision.model_validate({'schema_version': 'investigation-plan-v1', 'checks': rows,
                'assertions': [], 'assumptions': [], 'actions': [], 'disposition': 'WAIT', 'reason': 'Scoring fixture.'})
            engine.apply(record, decision)
            record.update(result=assess(record), result_fresh=True)
            initial = copy.deepcopy(record)
            final = copy.deepcopy(initial)
            final['evidence'].append(update)
            final.update(result=assess(final), result_fresh=True)
            final['result']['coverage_reviewed'] = True
            return initial, final, gold

    def test_fixture_has_a_predefined_positive_and_a_genuine_initial_evidence_gap(self):
        initial, final, gold = self.states()
        self.assertEqual(initial['result']['suitability'], 'INSUFFICIENTLY_VERIFIED')
        self.assertEqual(final['result']['suitability'], 'SUITABLE')
        self.assertLess(gold['value_basis']['offered_price'], min(gold['value_basis']['comparison_prices']))
        self.assertTrue(gold['value_basis']['all_prices_simulated'])

    def test_always_waiting_cannot_pass_positive_recall(self):
        initial, final, gold = self.states()
        final['result']['suitability'] = 'INSUFFICIENTLY_VERIFIED'
        result = score(initial, final, gold)
        self.assertEqual(result['positive_opportunity_recall'], 0)
        self.assertEqual(result['missed_positive_opportunities'], 1)
        self.assertIsNone(result['false_positive_rate'])
        self.assertTrue(result['initial_candidate_retained'])

    def test_only_a_fresh_reviewed_positive_counts_as_recalled(self):
        initial, final, gold = self.states()
        self.assertEqual(score(initial, final, gold)['positive_opportunity_recall'], 1)
        for field in ('result_fresh', 'coverage_reviewed'):
            changed = copy.deepcopy(final)
            if field == 'result_fresh':
                changed[field] = False
            else:
                changed['result'][field] = False
            self.assertEqual(score(initial, changed, gold)['positive_opportunity_recall'], 0)

    def test_three_request_ledger_blocks_a_fourth_attempt_before_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            budget = ProviderBudget(folder / 'budget.sqlite3', limit=3)
            model = LedgerModel(ModelSettings('openai_compatible', 'https://fixture.invalid', 'fixture', 'fixture'),
                'planner', folder, budget)
            response = Completion({}, 'fixture', 'fixture', {}, 'fixture-id')
            with patch.object(model.native, '_complete', side_effect=[response, ModelError('model_timeout'), response]) as call:
                model.complete([])
                with self.assertRaisesRegex(ModelError, 'model_timeout'):
                    model.complete([])
                model.complete([])
                with self.assertRaisesRegex(ModelError, 'budget_exhausted'):
                    model.complete([])
                self.assertEqual(call.call_count, 3)
            self.assertEqual(budget.remaining, 0)
