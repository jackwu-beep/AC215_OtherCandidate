import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.run_local import LocalStack
from inspectbeforebuy_api.local_demo import DemoGoalModel, DemoMarket, create_local_app
from inspectbeforebuy_api.goal_planner import validate_plan
from inspectbeforebuy_api.goal_input import analyze


class LocalStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stack = LocalStack(self.root, 'ibb-e2e-unit')

    def test_restart_reuses_private_configuration_and_distinct_owners(self):
        with self.stack.locked():
            first = self.stack.configure(0, 0)
            second = self.stack.configure()
        self.assertEqual(first, second)
        self.assertNotEqual(first['tokens']['demo'], first['tokens']['other'])
        self.assertTrue(all(len(token) >= 32 for token in first['tokens'].values()))
        self.assertEqual(self.stack.config_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.stack.env_file.stat().st_mode & 0o777, 0o600)
        self.assertIn('IBB_LOCAL_USER_TOKENS=', self.stack.env_file.read_text())

    def test_invalid_ports_preserve_existing_credentials(self):
        with self.stack.locked():
            original = self.stack.configure()
            for app, api in [(-1, None), (65536, None), (18090, 18090)]:
                with self.assertRaises(ValueError):
                    self.stack.configure(app, api)
                self.assertEqual(self.stack.config(), original)

    def test_unmanaged_directory_and_other_project_are_preserved(self):
        existing = self.root / 'existing.txt'
        existing.write_text('keep')
        with self.stack.locked(), self.assertRaises(ValueError):
            self.stack.configure()
        self.assertEqual(existing.read_text(), 'keep')
        existing.unlink()
        with self.stack.locked():
            self.stack.configure()
        other = LocalStack(self.root, 'ibb-e2e-other')
        with self.assertRaises(ValueError):
            other.config()

    def test_concurrent_startup_is_rejected_and_lock_recovers(self):
        with self.stack.locked():
            self.stack.configure()
            with self.assertRaises(ValueError), LocalStack(self.root, self.stack.project).locked():
                pass
        with self.stack.locked():
            self.assertEqual(self.stack.configure()['project'], self.stack.project)

    def test_occupied_port_is_reported_before_building(self):
        with self.stack.locked():
            config = self.stack.configure()
        with patch('scripts.run_local.socket.socket') as connection:
            connection.return_value.__enter__.return_value.bind.side_effect = OSError('Address already in use')
            with patch('scripts.run_local.subprocess.run', return_value=SimpleNamespace(returncode=1)):
                with self.assertRaisesRegex(ValueError, 'is in use'):
                    self.stack.check_ports(config)
            connection.return_value.__enter__.return_value.bind.assert_called_once_with(('127.0.0.1', config['app_port']))

    def test_compose_uses_only_generated_local_credentials_and_real_model_services(self):
        with self.stack.locked():
            config = self.stack.configure(0, 0)
        with patch.dict(os.environ, {'LLM_PROVIDER': 'vertex', 'EBAY_CLIENT_ID': 'must-not-leak',
                'IBB_GOAL_USER_TOKENS': 'must-not-leak', 'IBB_LOCAL_USER_TOKENS': 'must-not-leak'}):
            result = self.stack.run('config', '--format', 'json',
                capture_output=True, text=True)
        compose = json.loads(result.stdout)
        services = compose['services']
        self.assertEqual(set(services), {'db', 'qdrant', 'rag-init', 'rag', 'vision', 'api', 'app'})
        env = services['api']['environment']
        self.assertEqual(env['LLM_PROVIDER'], 'offline')
        self.assertEqual(json.loads(env['IBB_GOAL_USER_TOKENS']), config['tokens'])
        self.assertNotIn('must-not-leak', result.stdout)
        self.assertEqual(env['RAG_URL'], 'http://rag:8001')
        self.assertEqual(env['VISION_URL'], 'http://vision:8080')
        self.assertEqual(services['api']['depends_on']['rag']['condition'], 'service_healthy')
        self.assertEqual(services['rag']['depends_on']['rag-init']['condition'], 'service_completed_successfully')


class LocalDemoTests(unittest.TestCase):
    def test_structured_price_uses_the_effective_tax_scope(self):
        conditions = [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200}]
        for phrase, scope, kind in [('before tax', 'before_tax', 'seller_statement'),
                ('including tax', 'all_in', 'buyer_confirmation')]:
            for selected in ('all_in', 'before_tax'):
                draft = analyze({'request': 'iPhone 13 at most USD 200 ' + phrase,
                    'category': 'phone', 'budget_scope': selected, 'conditions': conditions})
                self.assertEqual(draft['budget_scope'], scope)
                self.assertEqual(draft['requirements'][0]['evidence_kind'], kind)

    def test_fixed_catalogue_and_empty_search_do_not_read_the_marketplace(self):
        market = DemoMarket()
        result = market.search('iPhone 13')
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(market.search('a Sony camera')['items'], [])
        identity = result['items'][0]['itemId']
        first = market.detail(identity)
        first['raw']['title'] = 'changed'
        self.assertNotEqual(market.detail(identity)['raw']['title'], 'changed')

    def test_demo_plan_preserves_confirmed_conditions_and_real_reference_ids(self):
        goal = {'request': 'iPhone 13', 'category': 'phone', 'requirements': [
            {'requirement_id': 'storage', 'attribute': 'storage_gb', 'operator': 'eq', 'target': 128,
             'evidence_kind': 'seller_statement'}], 'model_guidance': [{'source_id': 'reference-one'}]}
        result = DemoGoalModel().complete([{'content': json.dumps(goal)}])
        plan, intent = validate_plan(result.data, goal)
        self.assertEqual(intent['requirements'], [{**goal['requirements'][0], 'unit': ''}])
        self.assertEqual(plan['model_basis_source_ids'], ['reference-one'])

    def test_local_entry_requires_explicit_offline_mode(self):
        for env in [{'IBB_LOCAL_DEMO': '', 'LLM_PROVIDER': 'offline'},
                    {'IBB_LOCAL_DEMO': '1', 'LLM_PROVIDER': 'vertex'}]:
            with patch.dict(os.environ, env), self.assertRaises(ValueError):
                create_local_app()
