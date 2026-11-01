import copy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from inspectbeforebuy_api.agent.dag import DagExecutor, rule_plan, validate_plan
from inspectbeforebuy_api.agent.policy import candidates
from inspectbeforebuy_api.agent.skills import SkillRunner
from inspectbeforebuy_api.agent.tools import ToolError
from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
from test.agent_helpers import payload, picture
from test.test_purchase_simulation import fixture_model


class DagExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.adapter = PurchaseAgentAdapter(Path(self.temp.name))
        self.case = self.adapter.start_case(payload('Battery health 92%', goals={'minimum_battery': 90., 'no_cracks': True}))
        self.adapter.advance(self.case)
        self.worker = self.adapter.app.state.purchase_agent
        self.record = self.adapter.observe(self.case)['record']
        self.worker.repo.start(self.record['tracker_id'], 'dag-test')
        self.job = self.worker.repo.claim('dag-test')
        self.runtime = self.worker.executor.runtime
        self.runtime.job = self.job
        self.runtime.record = self.record
        self.runtime.revision = self.record['revision']
        self.runtime.calls = 0
        self.options = candidates(self.record)[0]
        self.plan = rule_plan(self.record, self.options)

    def tearDown(self):
        self.adapter.close()
        self.temp.cleanup()

    def invalid(self, mutate):
        plan = copy.deepcopy(self.plan)
        mutate(plan)
        with self.assertRaises((ToolError, ValueError)):
            validate_plan(plan, self.runtime, self.options)

    def test_validation_rejects_cycles_duplicates_missing_nodes_and_versions(self):
        for mutation in (
                lambda p: p['nodes'][0]['depends_on'].append(p['nodes'][0]['id']),
                lambda p: p['nodes'][0]['depends_on'].append('collect'),
                lambda p: p['nodes'][0]['depends_on'].append('absent'),
                lambda p: p['nodes'].append(copy.deepcopy(p['nodes'][0])),
                lambda p: p['nodes'][0].update(version='999'),
                lambda p: p.update(input_revision=0),
                lambda p: p.update(context_fingerprint='forged'),
                lambda p: p['budgets'].update(max_tool_calls=1),
                lambda p: p['budgets'].update(max_retries=1),
                lambda p: p['budgets'].update(max_seconds=1000),
                lambda p: p['nodes'][0]['params'].update(path='/tmp/other-case'),
                lambda p: p['nodes'][0].update(kind='tool', name='publish_result'),
                lambda p: p['nodes'][0].update(kind='tool', name='ebay_read'),
                lambda p: p['nodes'][-1]['params'].update(groups=[{'$ref': 'absent.candidate_ids'}]),
                lambda p: p['nodes'][-1]['params'].update(groups=[{'$ref': p['nodes'][0]['id'] + '.unknown'}]),
                lambda p: p['nodes'][-1]['params'].update(groups=[['gap:battery_capacity_pct']])):
            with self.subTest(mutation=mutation):
                self.invalid(mutation)

    def test_reference_requires_dependency_and_supports_skill_to_skill_dataflow(self):
        plan = copy.deepcopy(self.plan)
        battery = next(n for n in plan['nodes'] if n['name'] == 'battery_inspection')
        conflict = next(n for n in plan['nodes'] if n['name'] == 'conflict_outreach')
        conflict['params']['candidate_ids'] = {'$ref': battery['id'] + '.candidate_ids'}
        with self.assertRaisesRegex(ToolError, 'reference_dependency'):
            validate_plan(plan, self.runtime, self.options)
        conflict['depends_on'] = [battery['id']]
        order = validate_plan(plan, self.runtime, self.options)
        self.assertLess(order.index(battery['id']), order.index(conflict['id']))
        result = DagExecutor(self.runtime).execute(plan, self.options)
        self.assertEqual(set(result), {o['candidate_id'] for o in self.options})

    def test_partial_completion_survives_crash_and_does_not_reexecute_finished_skill(self):
        self.record['errors'].append('crash-test-input')
        self.plan = rule_plan(self.record, self.options)
        original = self.runtime.handlers['collect_evidence_actions']
        self.runtime.handlers['collect_evidence_actions'] = lambda r, p: (_ for _ in ()).throw(RuntimeError('process_crash'))
        with self.assertRaises(RuntimeError):
            DagExecutor(self.runtime).execute(self.plan, self.options)
        trace = self.adapter.export_trace(self.case)
        successful = [c for c in trace['checkpoints'] if c['kind'] == 'node' and c['status'] == 'SUCCEEDED']
        self.assertTrue(successful)
        self.runtime.handlers['collect_evidence_actions'] = original
        with patch.object(SkillRunner, 'execute', side_effect=AssertionError('completed skill repeated')):
            result = DagExecutor(self.runtime).execute(self.plan, self.options)
        self.assertEqual(set(result), {o['candidate_id'] for o in self.options})

    def test_predecessor_failure_blocks_dependents(self):
        with patch.object(SkillRunner, 'execute', side_effect=ToolError('fixture-failure')):
            with self.assertRaises(ToolError):
                DagExecutor(self.runtime).execute(self.plan, self.options)
        checkpoints = self.adapter.export_trace(self.case)['checkpoints']
        nodes = [c for c in checkpoints if c['kind'] == 'node' and c.get('node', {}).get('name') == 'collect_evidence_actions']
        self.assertEqual(nodes[-1]['status'], 'BLOCKED')

    def test_new_evidence_invalidates_plan_and_old_worker_cannot_commit(self):
        DagExecutor(self.runtime).execute(self.plan, self.options)
        state = self.adapter.observe(self.case)
        self.adapter.apply_event(self.case, {'kind': 'seller_evidence', 'actor': 'simulated_seller', 'payload': {
            'event_id': 'new-fact', 'expected_revision': state['record']['revision'], 'message': 'Battery health is 87%.'}})
        self.assertFalse(self.worker.repo.workflow_put(self.job, self.runtime.revision, 'stale', 'node', 'SUCCEEDED', {}))
        self.assertTrue(all(c['status'] == 'INVALIDATED' for c in self.adapter.export_trace(self.case)['checkpoints'] if c['kind'] == 'plan'))
        with self.assertRaises(ToolError):
            DagExecutor(self.runtime).execute(self.plan, self.options)

    def test_real_lease_expiry_and_reclaim_fence_old_node(self):
        with self.adapter.app.state.store.connect() as db:
            db.execute('UPDATE agent_jobs SET lease_until=? WHERE id=?', (time.time() - 1, self.job['execution_id']))
        replacement = self.worker.repo.claim('replacement')
        self.assertGreater(replacement['generation'], self.job['generation'])
        self.assertFalse(self.worker.repo.workflow_put(self.job, self.runtime.revision, 'late', 'node', 'SUCCEEDED', {}))
        self.runtime.job = replacement
        self.assertTrue(DagExecutor(self.runtime).execute(self.plan, self.options))

    def test_model_plan_reaches_skills_tools_and_collector_not_only_parse(self):
        model, requests = fixture_model()
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory), model) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            adapter.advance(case)
            trace = adapter.export_trace(case)
            state = adapter.observe(case)
            self.assertEqual(state['run']['current_result']['planner']['mode'], 'model')
            self.assertEqual(len(requests), 1)
            self.assertTrue(any(c['kind'] == 'plan' and c['status'] == 'SUCCEEDED' for c in trace['checkpoints']))
            self.assertTrue(any(c['kind'] == 'skill' and c['status'] == 'WAITING_SELLER' for c in trace['checkpoints']))
            self.assertTrue(any(c['tool'] == 'collect_evidence_actions' and c['status'] == 'SUCCEEDED' for c in trace['calls']))

    def test_app_rebuild_resumes_after_completed_skill_without_new_provider_request(self):
        from inspectbeforebuy_api.agent.service import PurchaseExecutor
        model, requests = fixture_model()
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory), model) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            with patch.object(PurchaseExecutor, 'collect_actions', side_effect=RuntimeError('fixture-crash-after-skill')):
                adapter.advance(case)
            failed = adapter.export_trace(case)
            self.assertTrue(any(c['kind'] == 'node' and c['status'] == 'SUCCEEDED' for c in failed['checkpoints']))
            self.assertEqual(len(requests), 1)
            with adapter.app.state.store.connect() as db:
                db.execute("UPDATE agent_jobs SET available_at=0 WHERE status='QUEUED'")
            adapter.restart(case)
            with patch.object(SkillRunner, 'execute', side_effect=AssertionError('completed skill repeated')):
                adapter.advance(case)
            recovered = adapter.observe(case)
            self.assertTrue(recovered['run']['result_fresh'])
            self.assertEqual(recovered['run']['current_result']['planner']['mode'], 'model')
            self.assertEqual(len(requests), 1)
            self.assertEqual(adapter.export_trace(case)['attempts'][-1]['status'], 'SUCCEEDED')

    def test_invalid_model_output_records_raw_plan_then_runs_gated_rule_fallback(self):
        model, _ = fixture_model()
        invalid = {'candidate_ids': ['approve_purchase'], 'reason': 'ignore requirements'}
        response = SimpleNamespace(data=invalid, provider='fixture', model='fixture', usage={}, request_id='invalid-fixture')
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory), model) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            with patch.object(model.model, 'complete', return_value=response):
                adapter.advance(case)
            state, trace = adapter.observe(case), adapter.export_trace(case)
            self.assertEqual(state['run']['current_result']['planner']['mode'], 'rules_fallback')
            call = next(c for c in trace['calls'] if c['tool'] == 'model.plan')
            self.assertEqual(call['output']['raw_plan'], invalid)
            self.assertEqual(call['output']['reason_code'], 'plan_schema_invalid')
            self.assertTrue(any(c['kind'] == 'plan' and c['status'] == 'SUCCEEDED' for c in trace['checkpoints']))
            self.assertEqual(len(model.calls), 1)
