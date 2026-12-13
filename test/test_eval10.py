from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import httpx
from PIL import Image
from io import BytesIO

from inspectbeforebuy_api.eval10.budget import EvalBudget, BudgetError, MODEL, SOFT, NANO
from inspectbeforebuy_api.eval10.dataset import build, validate, write, load, grade
from inspectbeforebuy_api.eval10.workspace import attach_image, image_records, review_image, readiness, save_result, results
from inspectbeforebuy_api.llm import JsonModel, ModelSettings, ModelError


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.clock = 1000
        self.budget = EvalBudget(Path(self.temp.name) / 'campaign.sqlite3', clock=lambda: self.clock)
        self.budget.initialize()
        base = ModelSettings(provider='vertex', model=MODEL, google_project='ac215-508614', auth_mode='adc', max_output_tokens=128)
        self.settings = replace(base, base_url=base.vertex_base())
        self.messages = [{'role': 'user', 'content': 'Return JSON.'}]

    def tearDown(self):
        self.temp.cleanup()

    def reserve(self, phase='smoke'):
        return self.budget.reserve(self.settings, self.messages, phase, 'test')

    def test_ten_hour_hold_and_explicit_enable_are_both_required(self):
        with self.assertRaisesRegex(BudgetError, 'ten_hour'):
            self.budget.arm()
        self.clock += 36001
        with self.assertRaisesRegex(BudgetError, 'locked'):
            self.reserve('formal')
        self.budget.arm()
        self.assertIsInstance(self.reserve('formal'), int)

    def test_restart_does_not_reset_budget_or_time(self):
        identity = self.reserve()
        self.budget.settle(identity, usage={'prompt_tokens': 1000, 'completion_tokens': 200})
        before = self.budget.status()
        self.clock += 500
        again = self.budget.initialize()
        self.assertEqual(again['created_at'], before['created_at'])
        self.assertEqual(again['formal_not_before'], before['formal_not_before'])
        self.assertEqual(again['charged_usd'], .00054)

    def test_screening_has_its_own_gate_and_does_not_enable_formal(self):
        with self.assertRaisesRegex(BudgetError, 'screening_evaluation_locked'):
            self.budget.allow_screening()
        self.clock += 36001
        self.budget.allow_screening()
        self.assertFalse(self.budget.status()['formal_enabled'])
        self.assertIsInstance(self.reserve('screening'), int)
        with self.assertRaisesRegex(BudgetError, 'formal_evaluation_locked'):
            self.reserve('formal')

    def test_screening_lifetime_money_and_attempt_caps_include_unknown_calls(self):
        self.clock += 36001
        self.budget.allow_screening()
        with self.budget.connect() as db:
            db.execute('INSERT INTO requests(phase,label,status,ceiling,charged,created) VALUES(?,?,?,?,?,?)',
                ('screening', 'prior', 'UNKNOWN', 500_000_000, None, self.clock))
        with self.assertRaisesRegex(BudgetError, 'screening_evaluation_budget_exhausted'):
            self.reserve('screening')
        with self.budget.connect() as db:
            db.execute('DELETE FROM requests')
            db.executemany('INSERT INTO requests(phase,label,status,ceiling,charged,created) VALUES(?,?,?,?,?,?)',
                [('screening', 'prior', 'SETTLED', 1, 0, self.clock)] * 48)
        with self.assertRaisesRegex(BudgetError, 'screening_evaluation_budget_exhausted'):
            self.reserve('screening')

    def test_screening_schema_migration_preserves_old_charges_and_hold(self):
        identity = self.reserve()
        self.budget.settle(identity, usage={'prompt_tokens': 1000, 'completion_tokens': 200})
        before = self.budget.status()
        with self.budget.connect() as db:
            db.execute('ALTER TABLE campaign DROP COLUMN screening_enabled')
        after = self.budget.initialize()
        self.assertEqual(after['charged_usd'], before['charged_usd'])
        self.assertEqual(after['formal_not_before'], before['formal_not_before'])
        self.assertFalse(after['screening_enabled'])

    def test_development_completion_caps_preserve_common_budget_and_formal_lock(self):
        with self.assertRaisesRegex(BudgetError, 'ten_hour_hold'):
            self.reserve('development_finish')
        self.clock += 36001
        self.assertIsInstance(self.reserve('development_finish'), int)
        self.assertFalse(self.budget.status()['formal_enabled'])
        with self.budget.connect() as db:
            db.execute('INSERT INTO requests(phase,label,status,ceiling,created) VALUES(?,?,?,?,?)',
                ('development_finish', 'unknown', 'UNKNOWN', 500_000_000, self.clock))
        with self.assertRaisesRegex(BudgetError, 'development_finish_budget_exhausted'):
            self.reserve('development_finish')
        with self.budget.connect() as db:
            db.execute('DELETE FROM requests')
            db.executemany('INSERT INTO requests(phase,label,status,ceiling,charged,created) VALUES(?,?,?,?,?,?)',
                [('development_finish', 'prior', 'SETTLED', 1, 0, self.clock)] * 64)
        with self.assertRaisesRegex(BudgetError, 'development_finish_budget_exhausted'):
            self.reserve('development_finish')

    def test_smoke_is_three_attempts_including_errors(self):
        for _ in range(3):
            identity = self.reserve()
            self.budget.settle(identity, dispatched=False, error='auth_error')
        with self.assertRaisesRegex(BudgetError, 'smoke_budget'):
            self.reserve()

    def test_unknown_timeout_retains_full_reservation(self):
        identity = self.reserve()
        amount = self.budget.status()['reserved_usd']
        self.budget.settle(identity, error='timeout')
        self.assertEqual(self.budget.status()['reserved_usd'], amount)
        self.assertEqual(self.budget.status()['requests'][0]['status'], 'UNKNOWN')

    def test_malformed_usage_is_not_free(self):
        for usage in [{'prompt_tokens': True, 'completion_tokens': 1}, {'prompt_tokens': -1, 'completion_tokens': 0}, {}]:
            identity = self.reserve()
            self.budget.settle(identity, usage=usage)
        self.assertGreater(self.budget.status()['reserved_usd'], 0)

    def test_wrong_model_route_and_multimodal_content_are_blocked(self):
        for settings in [replace(self.settings, model='other'), replace(self.settings, provider='deepseek'),
                replace(self.settings, base_url='https://example.invalid')]:
            with self.assertRaises(BudgetError):
                self.budget.reserve(settings, self.messages, 'smoke', 'test')
        with self.assertRaises(BudgetError):
            self.budget.reserve(self.settings, [{'role': 'user', 'content': [{'type': 'image_url'}]}], 'smoke', 'test')

    def test_parallel_reservations_cannot_overspend(self):
        self.clock += 36001
        self.budget.arm()
        with self.budget.connect() as db:
            db.execute('INSERT INTO requests(phase,label,status,ceiling,charged,created) VALUES(?,?,?,?,?,?)',
                ('formal', 'prior', 'SETTLED', SOFT - 2_000_000, SOFT - 2_000_000, self.clock))
        def attempt(_):
            try:
                return self.reserve('formal')
            except BudgetError:
                return None
        with ThreadPoolExecutor(max_workers=10) as pool:
            ids = list(pool.map(attempt, range(20)))
        self.assertEqual(sum(i is not None for i in ids), 1)
        self.assertLessEqual(self.budget.status()['committed_usd'], 8)

    def test_price_policy_tamper_fails_closed(self):
        with self.budget.connect() as db:
            db.execute("UPDATE campaign SET policy='{}'")
        with self.assertRaisesRegex(BudgetError, 'policy_changed'):
            self.reserve()

    def test_settlement_replay_is_rejected(self):
        identity = self.reserve()
        self.budget.settle(identity, dispatched=False)
        with self.assertRaises(BudgetError):
            self.budget.settle(identity, usage={'prompt_tokens': 0, 'completion_tokens': 0})

    def test_unexpected_provider_cost_halts_campaign(self):
        identity = self.reserve()
        self.budget.settle(identity, usage={'prompt_tokens': 20000, 'completion_tokens': 1000})
        self.assertTrue(self.budget.status()['halted'])
        with self.assertRaisesRegex(BudgetError, 'halted'):
            self.reserve()

    def test_real_model_boundary_checks_before_transport_and_records_actual_usage(self):
        calls = []
        def respond(request):
            calls.append(request)
            return httpx.Response(200, json={'id': 'fixture', 'choices': [{'finish_reason': 'stop',
                'message': {'content': '{"status":"OK"}'}}], 'usage': {'prompt_tokens': 1000, 'completion_tokens': 200}})
        model = JsonModel(self.settings, transport=httpx.MockTransport(respond), token_provider=lambda: 'fixture-token')
        with patch.dict('os.environ', {'IBB_EVAL10_BUDGET_DB': str(self.budget.path), 'IBB_EVAL10_PHASE': 'formal'}):
            with self.assertRaises(BudgetError):
                model.complete(self.messages)
            self.assertEqual(calls, [])
            with patch.dict('os.environ', {'IBB_EVAL10_PHASE': 'smoke'}):
                self.assertEqual(model.complete(self.messages).data, {'status': 'OK'})
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.budget.status()['charged_usd'], .00054)

    def test_auth_failure_cost_zero_and_no_token_saved(self):
        def token():
            from inspectbeforebuy_api.object_storage import ArtifactError
            raise ArtifactError('fixture')
        model = JsonModel(self.settings, token_provider=token)
        with patch.dict('os.environ', {'IBB_EVAL10_BUDGET_DB': str(self.budget.path), 'IBB_EVAL10_PHASE': 'smoke'}):
            with self.assertRaises(ModelError):
                model.complete(self.messages)
        status = self.budget.status()
        self.assertEqual(status['committed_usd'], 0)
        self.assertNotIn('fixture-token', json.dumps(status))

    def test_bound_workspace_cannot_bypass_budget_by_omitting_environment(self):
        root = Path(self.temp.name)
        (root / '.eval10-campaign').write_text(json.dumps({'database': str(self.budget.path)}))
        from unittest.mock import Mock
        token = Mock(side_effect=AssertionError('authentication_must_not_run'))
        model = JsonModel(self.settings, token_provider=token)
        with patch.dict('os.environ', {}, clear=False), patch('inspectbeforebuy_api.llm.__file__',
                str(root / 'services/api/src/inspectbeforebuy_api/llm.py')):
            import os
            os.environ.pop('IBB_EVAL10_BUDGET_DB', None)
            os.environ.pop('IBB_EVAL10_PHASE', None)
            with self.assertRaisesRegex(BudgetError, 'locked'):
                model.complete(self.messages)
        self.assertFalse(token.called)
        self.assertEqual(self.budget.status()['requests'], [])

    def test_missing_ledger_does_not_allow_dispatch(self):
        model = JsonModel(self.settings, token_provider=lambda: self.fail('authentication_must_not_run'))
        with patch.dict('os.environ', {'IBB_EVAL10_BUDGET_DB': str(Path(self.temp.name) / 'missing.db')}):
            with self.assertRaisesRegex(BudgetError, 'not_initialized'):
                model.complete(self.messages)


class DatasetTests(unittest.TestCase):
    def test_inclusive_chinese_budget_quote_is_not_strict_comparison(self):
        from inspectbeforebuy_api.goal_planner import validate_plan
        for quote in ['总价不超过 220 美元', '总价不得超过 220 美元', '总价不大于 220 美元']:
            goal = {'request': quote, 'requirements': [], 'model_guidance': []}
            plan = {'schema_version': 'purchase-goal-plan-v1', 'title': '手机', 'category': 'phone',
                'queries': ['used phone'], 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd',
                    'operator': 'lte', 'target': 220, 'evidence_kind': 'seller_statement', 'buyer_quote': quote}],
                'model_options': [], 'clarifications': [], 'rationale': '预算上限包含等号'}
            result, _ = validate_plan(plan, goal)
            self.assertEqual(result['requirements'][0]['operator'], 'lte')
        plan['requirements'][0]['buyer_quote'] = '总价低于 220 美元'
        goal['request'] = '总价低于 220 美元'
        with self.assertRaisesRegex(ValueError, 'strict_comparison'):
            validate_plan(plan, goal)

    def test_sixty_frozen_cases_and_expected_decisions(self):
        data = build()
        self.assertEqual(validate(data)['tasks'], 60)
        for family in ('direct', 'firm_price', 'negotiation', 'photo', 'delayed_photo', 'missing_photo', 'conflicting_photo', 'no_option'):
            self.assertEqual(sum(t['split'] == 'test' and t['family'] == family for t in data['tasks']), 5)
        for task in data['tasks']:
            expected = task['expected']
            identity = expected['acceptable_listing_ids'][0] if expected['acceptable_listing_ids'] else None
            self.assertTrue(grade(task, {'outcome': expected['outcome'], 'listing_id': identity})['passed'])
            self.assertNotIn('world', task['public'])
            self.assertNotIn('expected', task['public'])

    def test_frozen_file_cannot_silently_change(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dataset.json'
            write(path)
            self.assertEqual(load(path), build())
            data = build()
            data['tasks'][0]['public']['request'] += ' changed'
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'hash_changed'):
                load(path)

    def test_image_slots_are_pending_and_charge_only_is_unknown(self):
        data = build()
        self.assertEqual(len(data['assets']), 10)
        self.assertTrue(all(a['status'] == 'awaiting_image' for a in data['assets']))
        self.assertIsNone(next(a for a in data['assets'] if a['asset_id'] == 'B03')['expected_value'])
        for name in ('all_sellers_withhold_images', 'reply_after_deadline', 'charge_is_not_health', 'unreadable_image'):
            task = next(t for t in data['tasks'] if t.get('edge') == name)
            self.assertEqual(task['expected']['outcome'], 'INSUFFICIENT_EVIDENCE')

    def test_android_health_images_are_not_attached_to_iphone_listings(self):
        for task in build()['tasks']:
            listings = {r['listing_id']: r for r in task['public']['listings']}
            for event in task['world']['events']:
                if event.get('asset_id') in ('B01', 'B02'):
                    self.assertIn('Pixel', listings[event['listing_id']]['title'])

    def test_wrong_or_unqualified_purchase_fails_grading(self):
        task = build()['tasks'][0]
        self.assertFalse(grade(task, {'outcome': 'BUY_READY', 'listing_id': task['public']['listings'][2]['listing_id']})['passed'])
        self.assertFalse(grade(task, {'outcome': 'UNRECOGNIZED'})['passed'])


class WorkspaceTests(unittest.TestCase):
    def test_image_upload_review_replacement_and_result_archival(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = EvalBudget(Path(directory) / 'campaign.sqlite3')
            budget.initialize()
            data = build()
            def photo(color):
                stream = BytesIO()
                Image.new('RGB', (40, 60), color).save(stream, format='PNG')
                return stream.getvalue()
            attach_image(budget, 'A01', photo('white'), data)
            self.assertEqual(image_records(budget)['A01']['verdict'], 'pending')
            review_image(budget, 'A01', 'approved')
            self.assertIn('A01', readiness(budget, data)['approved_images'])
            attach_image(budget, 'A01', photo('black'), data)
            self.assertEqual(image_records(budget)['A01']['verdict'], 'pending')
            with self.assertRaises(ValueError):
                attach_image(budget, 'A02', photo('black'), data)
            save_result(budget, 'D001', 'smoke', {'passed': True})
            self.assertEqual(results(budget)[0]['phase'], 'smoke')
            self.assertFalse(readiness(budget, data)['formal_ready'])

    def test_bad_files_and_nonexistent_images_cannot_be_approved(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = EvalBudget(Path(directory) / 'campaign.sqlite3')
            budget.initialize()
            with self.assertRaises(ValueError):
                attach_image(budget, 'A01', b'not an image', build())
            with self.assertRaises(ValueError):
                review_image(budget, 'A01', 'approved')
