from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from inspectbeforebuy_api.main import create_app
from inspectbeforebuy_api.agent.tools import CATALOG, ToolError, ToolRuntime, TransientToolError, UnknownOutcome
from test.agent_helpers import payload


class ToolRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temp.name), 'http://127.0.0.1:9', agent_background=False)
        self.client = TestClient(self.app)
        self.record = self.client.post('/trackers', json=payload('Battery health 92%')).json()
        self.repo = self.app.state.agent_repository
        self.job = self.repo.claim('test-worker')
        self.count = 0
        def action(record, inputs):
            self.count += 1
            return {'suitability': 'INSUFFICIENTLY_VERIFIED', 'findings': []}
        self.runtime = ToolRuntime(self.repo, self.job, self.record, {'assess_requirements': action})

    def tearDown(self):
        self.app.state.purchase_agent.close()
        self.app.state.inspections.close()
        self.client.close()
        self.temp.cleanup()

    def call(self, **kwargs):
        return self.runtime.call('assess_requirements', {'policy_version': 'purchase-policy-v1'}, **kwargs)

    def test_inputs_versions_permissions_and_refs_rejected_before_effect(self):
        for name, inputs, version, permissions in (
                ('absent', {}, '1', None), ('assess_requirements', {}, '99', None),
                ('assess_requirements', {'policy_version': 'v', 'path': '/etc/passwd'}, '1', None),
                ('assess_requirements', {'policy_version': 7}, '1', None),
                ('assess_requirements', {'policy_version': 'v'}, '1', set())):
            with self.subTest(name=name, inputs=inputs), self.assertRaises(ToolError):
                self.runtime.call(name, inputs, version=version, permissions=permissions)
        self.assertEqual(self.count, 0)
        self.runtime.handlers['read_case'] = lambda r: {}
        with self.assertRaisesRegex(ToolError, 'foreign_case'):
            self.runtime.call('read_case', {'tracker_id': 'another-buyer'})

    def test_output_validation_preserves_domain_record(self):
        def invalid(record):
            record['title'] = 'mutated'
            return {'suitability': True, 'findings': []}
        with self.assertRaises(ToolError):
            self.call(operation=invalid)
        self.assertNotEqual(self.record['title'], 'mutated')
        self.assertFalse(any(c['status'] == 'SUCCEEDED' for c in self.repo.trace(self.job['run_id'])['checkpoints']))

    def test_cache_reuse_and_context_invalidation(self):
        self.call()
        restarted = ToolRuntime(self.repo, self.job, self.record, self.runtime.handlers)
        restarted.call('assess_requirements', {'policy_version': 'purchase-policy-v1'})
        self.assertEqual(self.count, 1)
        self.record['context']['access'] = 'unavailable'
        self.call()
        self.assertEqual(self.count, 2)

    def test_retryable_failure_retries_only_when_declared_safe(self):
        attempts = []
        def transient(record):
            attempts.append(1)
            if len(attempts) == 1:
                raise TransientToolError('connection_reset_before_response')
            return {'suitability': 'INSUFFICIENTLY_VERIFIED', 'findings': []}
        with patch.dict(CATALOG, assess_requirements=replace(CATALOG['assess_requirements'], retries=1)):
            self.call(operation=transient)
        self.assertEqual(len(attempts), 2)
        for error in (ToolError('permanent'), UnknownOutcome('unknown')):
            attempts.clear()
            self.record['title'] = str(error)
            def failed(record):
                attempts.append(1)
                raise error
            with patch.dict(CATALOG, assess_requirements=replace(CATALOG['assess_requirements'], retries=2)), self.assertRaises(ToolError):
                self.call(operation=failed)
            self.assertEqual(len(attempts), 1)

    def test_timeout_isolates_late_mutation_and_keeps_late_receipt(self):
        released = threading.Event()
        ended = threading.Event()
        def slow(record):
            released.wait(2)
            record['title'] = 'late-mutation'
            ended.set()
            return {'suitability': 'INSUFFICIENTLY_VERIFIED', 'findings': []}
        with patch.dict(CATALOG, assess_requirements=replace(CATALOG['assess_requirements'], timeout=.01)):
            with self.assertRaises(UnknownOutcome):
                self.call(operation=slow)
        released.set()
        self.assertTrue(ended.wait(1))
        for _ in range(20):
            if any(c['status'] == 'LATE_RESULT' for c in self.repo.trace(self.job['run_id'])['calls']):
                break
            time.sleep(.01)
        self.assertNotEqual(self.record['title'], 'late-mutation')
        self.assertTrue(any(c['status'] == 'LATE_RESULT' for c in self.repo.trace(self.job['run_id'])['calls']))

    def test_unknown_side_effect_is_not_repeated(self):
        spec = replace(CATALOG['assess_requirements'], idempotent=False, effect='external_write')
        def unknown(record):
            self.count += 1
            raise UnknownOutcome('lost_receipt')
        with patch.dict(CATALOG, assess_requirements=spec):
            with self.assertRaises(UnknownOutcome):
                self.call(operation=unknown)
            with self.assertRaises(UnknownOutcome):
                self.call(operation=unknown)
        self.assertEqual(self.count, 1)

    def test_revision_or_lease_change_rejects_tool_checkpoint_and_patch(self):
        def stale(record):
            with self.app.state.store.connect() as db:
                db.execute('UPDATE agent_jobs SET lease_until=0 WHERE id=?', (self.job['execution_id'],))
            record['title'] = 'stale'
            return {'suitability': 'INSUFFICIENTLY_VERIFIED', 'findings': []}
        with self.assertRaises(ToolError):
            self.call(operation=stale)
        self.assertNotEqual(self.record['title'], 'stale')
        self.assertFalse(self.repo.workflow_put(self.job, self.record['revision'], 'forged', 'node', 'SUCCEEDED', {}))

    def test_unbound_external_adapters_are_explicitly_unavailable(self):
        for name in ('ebay_read', 'rag_guidance', 'vision_read'):
            self.assertEqual(self.runtime.available(name), (False, 'adapter_not_bound'))
            with self.assertRaisesRegex(ToolError, 'tool_permission_denied'):
                self.runtime.call(name, {})

    def test_adapter_configuration_uses_the_same_local_loader_as_production(self):
        self.runtime.handlers['ebay_read'] = lambda r, p: {}
        with patch('inspectbeforebuy_api.config_env.runtime_env', return_value={'EBAY_CLIENT_ID': 'fixture', 'EBAY_CLIENT_SECRET': 'fixture'}):
            self.assertEqual(self.runtime.available('ebay_read'), (True, None))
        with patch('inspectbeforebuy_api.config_env.runtime_env', return_value={}):
            available, reason = self.runtime.available('ebay_read')
            self.assertFalse(available)
            self.assertIn('EBAY_CLIENT_SECRET', reason)
