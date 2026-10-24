import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.agent.skills import SKILLS, SkillRunner, bind
from inspectbeforebuy_api.agent.tools import ToolError, ToolRuntime, digest
from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
from test.agent_helpers import payload, picture
from test.test_buyer_profiles import profile_body


class ExecutableSkillTests(unittest.TestCase):
    def test_all_five_run_registered_steps_and_persist_waits(self):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            profile = adapter.client.post('/buyer-profiles', json=profile_body()).json()
            case = adapter.start_case(payload('Battery health 92%. Carrier unlocked.', title='iPhone 13 128 GB',
                buyer_profile_id=profile['profile_id'], buyer_profile_revision=profile['revision']))
            adapter.advance(case)
            trace = adapter.export_trace(case)
            skills = [c for c in trace['checkpoints'] if c['kind'] == 'skill']
            self.assertEqual({s['name'] for s in skills}, set(SKILLS))
            self.assertTrue(all(any(s['status'] == 'SUCCEEDED' for s in invocation['steps']) for invocation in skills))
            self.assertTrue(any(s['status'].startswith('WAITING') for s in skills))
            self.assertTrue(all(s['content_hash'] == SKILLS[s['name']]['content_hash'] for s in skills))
            adapter.restart(case)
            adapter.advance(case)
            self.assertEqual(adapter.export_trace(case), trace)

    def test_bindings_are_references_not_code(self):
        self.assertEqual(bind({'x': {'$step': 'assess.value'}}, {}, {}, {'assess': {'value': 7}}), {'x': 7})
        for value in ({'$eval': '1+1'}, {'$context': '__dict__.root'}, {'$step': 'a[0]'}, {'$input': 'absent'}):
            with self.assertRaises(ToolError):
                bind(value, {}, {}, {})

    def test_preconditions_scope_permissions_and_failure_block_following_step(self):
        with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory)) as adapter:
            case = adapter.start_case(payload('Battery health 92%'))
            worker = adapter.app.state.purchase_agent
            job = worker.repo.claim('skill-test')
            record = adapter.observe(case)['record']
            effects = []
            def failed(record, inputs):
                effects.append('inspect')
                raise ToolError('fixture_failure')
            runtime = ToolRuntime(worker.repo, job, record, {'inspect_existing_evidence': failed})
            runner = SkillRunner(runtime)
            with self.assertRaisesRegex(ToolError, 'skill_precondition'):
                runner.check('identity_purchase_total', '1', {'candidate_ids': []})
            with self.assertRaisesRegex(ToolError, 'skill_candidate_scope'):
                runner.check('battery_inspection', '1', {'candidate_ids': ['gap:carrier_lock']})
            with self.assertRaises(ToolError):
                runner.execute('battery_inspection', '1', {'candidate_ids': ['gap:battery_capacity_pct']})
            self.assertEqual(effects, ['inspect'])
            invocation = next(c for c in adapter.export_trace(case)['checkpoints'] if c['kind'] == 'skill')
            self.assertEqual(invocation['status'], 'FAILED')
            self.assertEqual(invocation['steps'], [])

    def test_step_contract_is_immutable_to_model_input(self):
        original = copy.deepcopy(SKILLS)
        with self.assertRaises(ToolError):
            bind({'$context': 'tools.publish_result'}, {}, {'image_ids': []}, {})
        self.assertEqual(SKILLS, original)
        self.assertEqual(len({digest({k: v for k, v in s.items() if k != 'content_hash'}) for s in SKILLS.values()}), 5)
