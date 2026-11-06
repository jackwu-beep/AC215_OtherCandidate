import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.staging import StagingModel
from scripts.run_purchase_quality import execute
from test.test_quality_run import pool


class QualityRunnerTests(unittest.TestCase):
    def test_frozen_default_run_is_offline_positive_and_cannot_be_repeated(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,_=pool(root,'phone');(root/'cases.json').write_text(json.dumps([case]))
            prepared=execute(root,root/'run',prepare=True)
            self.assertEqual(prepared['max_model_calls'],0)
            report=execute(root,root/'run')
            self.assertEqual(report['mode'],'fixture')
            self.assertEqual(report['recommendations'],[[case['candidates'][0]['candidate_id']]])
            self.assertEqual(report['marketplace_requests'],0)
            with self.assertRaisesRegex(ValueError,'already_started'):execute(root,root/'run')

    def test_changed_inputs_are_rejected_before_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,_=pool(root,'phone');path=root/'cases.json';path.write_text(json.dumps([case]))
            execute(root,root/'run',prepare=True)
            case['request']='Changed purchase requirements';path.write_text(json.dumps([case]))
            with self.assertRaisesRegex(ValueError,'matching_freeze'):execute(root,root/'run')

    def test_native_preparation_requires_existing_shared_ledger_and_never_recreates_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);case,_=pool(root,'phone');(root/'cases.json').write_text(json.dumps([case]))
            ledger=root/'absent-ledger'
            with patch('scripts.run_purchase_quality.goal_role_settings',return_value=StagingModel.settings):
                with self.assertRaisesRegex(ValueError,'existing_shared_ledger'):
                    execute(root,root/'run',mode='native',shared_budget_root=ledger,prepare=True)
            self.assertFalse(ledger.exists())

    def test_pilot_call_and_cost_caps_are_not_silently_expanded(self):
        for kwargs in ({'max_calls':9},{'max_usd':.09}):
            with self.subTest(kwargs=kwargs),self.assertRaisesRegex(ValueError,'cap_exceeded'):
                execute('unused','unused',**kwargs)
