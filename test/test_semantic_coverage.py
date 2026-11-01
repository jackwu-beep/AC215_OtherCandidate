import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from inspectbeforebuy_api.llm import Completion, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from scripts.semantic_coverage import CoverageModel, EXCLUDED, REFERENCE, extraction_matches


class SemanticCoverageTests(unittest.TestCase):
    def test_remaining_selection_and_semantic_reference_are_independent_of_live_output(self):
        path = Path(__file__).resolve().parents[1] / 'test/fixtures/semantic_challenge/v1/scenarios.json'
        cases = json.loads(path.read_text())['cases']
        self.assertEqual(len([c for c in cases if c['id'] not in EXCLUDED]), 21)
        self.assertEqual(EXCLUDED, {'t01', 't02', 't23'})
        self.assertEqual(json.loads(REFERENCE.read_text())['origin'], 'hand_authored_contract_fixture')

    def test_extraction_separates_wrong_value_scope_and_capability(self):
        rows = json.loads(REFERENCE.read_text())['responses']
        for row in rows:
            expected = row['response']['facts']
            self.assertTrue(extraction_matches(expected, expected))
            if expected:
                changed = copy.deepcopy(expected)
                changed[0]['value'] = 44 if changed[0]['field'] == 'battery_capacity_pct' else 'unknown'
                self.assertFalse(extraction_matches(changed, expected))
        expected = rows[4]['response']['facts']
        changed = copy.deepcopy(expected)
        changed[0].update(unit='offered', time='current')
        self.assertFalse(extraction_matches(changed, expected))

    def test_provider_budget_counts_semantics_planning_and_crossing_round_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = ProviderBudget(Path(directory) / 'budget.sqlite3', limit=36)
            model = SimpleNamespace(settings=ModelSettings(), _complete=lambda messages: Completion({}, 'fixture', 'fixture', {}, 'fixture'))
            funded = CoverageModel(model, budget, 'coverage:t03')
            for i in range(4):
                funded.complete([{'content': json.dumps({'text': 'public'} if i % 2 == 0 else {'nodes': []})}])
            with budget.connect() as db:
                self.assertEqual(db.execute('SELECT round_id,count(*) FROM provider_requests GROUP BY round_id').fetchall(), [(1, 3), (2, 1)])
                self.assertEqual(db.execute('SELECT label FROM provider_requests ORDER BY id LIMIT 2').fetchall(),
                                 [('coverage:t03:semantic',), ('coverage:t03:planner',)])
