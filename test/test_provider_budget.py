from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.llm import JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget


class SharedProviderBudgetTests(unittest.TestCase):
    def test_new_authorized_policy_is_persistent_and_rounds_never_exceed_three(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'new-task.sqlite3'
            ProviderBudget(path, limit=12)
            for index in range(12):
                ProviderBudget(path).reserve(None, str(index))
            with self.assertRaises(ModelError):
                ProviderBudget(path).reserve(None, 'retry')
            with self.assertRaisesRegex(ValueError, 'immutable'):
                ProviderBudget(path, limit=24)
            with ProviderBudget(path).connect() as db:
                self.assertEqual(db.execute('SELECT round_id,COUNT(*) FROM provider_requests GROUP BY round_id').fetchall(), [(1, 3), (2, 3), (3, 3), (4, 3)])

    def test_shared_across_instances_rounds_restarts_and_unknown_results(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'budget.sqlite3'
            def attempt(index):
                try:
                    ProviderBudget(path).reserve(1, str(index))
                    return True
                except ModelError:
                    return False
            with ThreadPoolExecutor(max_workers=8) as pool:
                self.assertEqual(sum(pool.map(attempt, range(20))), 3)
            for _ in range(3):
                with self.assertRaises(ModelError):
                    ProviderBudget(path).complete(lambda m: (_ for _ in ()).throw(ModelError('model_timeout')), [], 2, 'unknown')
            with self.assertRaisesRegex(ModelError, 'budget_exhausted'):
                ProviderBudget(path).reserve(2, 'retry-with-new-instance')
            with ProviderBudget(path).connect() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0], 6)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM provider_requests WHERE status='UNKNOWN'").fetchone()[0], 3)

    def test_json_models_share_the_guard_before_provider_side_effect(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'IBB_PROVIDER_BUDGET_DB': str(Path(directory) / 'budget.sqlite3'),
                'IBB_PROVIDER_BUDGET_ROUND': '1'}):
            effects = []
            result = SimpleNamespace(request_id='fixture-id', usage={'total_tokens': 1})
            with patch.object(JsonModel, '_complete', side_effect=lambda m: effects.append(1) or result):
                for _ in range(3):
                    JsonModel(ModelSettings()).complete([])
                with self.assertRaises(ModelError):
                    JsonModel(ModelSettings()).complete([])
            self.assertEqual(len(effects), 3)
