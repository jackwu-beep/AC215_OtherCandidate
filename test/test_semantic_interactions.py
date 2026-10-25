import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.agent.service import PurchaseExecutor
from inspectbeforebuy_api.llm import JsonModel
from scripts.replay_semantic_verifier import rule_choose
from scripts.semantic_interactions import read_spec, run
from test.test_semantic_verifier import SemanticFixture, fact, response


class SemanticInteractionTests(unittest.TestCase):
    def test_integer_model_reading_and_float_ocr_agree_but_distinct_values_keep_conflict(self):
        from inspectbeforebuy_api.simulation import PurchaseAgentAdapter
        from test.agent_helpers import payload, picture
        for value, status in [(92, 'SUPPORTED'), (93, 'CONFLICTING')]:
            text = 'The offered device battery health reads ' + str(value) + '%.'
            model = SemanticFixture(lambda t: response(t, [fact(t, value=value, number=str(value) + '%')]))
            with tempfile.TemporaryDirectory() as directory, PurchaseAgentAdapter(Path(directory), model) as adapter:
                case = adapter.start_case(payload('Battery health 92%', images=[picture('Maximum Capacity 92%')]))
                state = adapter.observe(case)
                adapter.apply_event(case, {'kind': 'seller_evidence', 'actor': 'simulated_seller', 'payload': {
                    'event_id': 'numeric-equivalence', 'expected_revision': state['record']['revision'], 'message': text}})
                with patch.object(PurchaseExecutor, 'choose', rule_choose):
                    adapter.advance(case)
                finding = adapter.observe(case)['run']['current_result']['findings'][0]
                self.assertEqual(finding['evidence_status'], status)

    def test_purchase_invalidation_and_second_reply_resolution_through_real_domain_endpoints(self):
        spec, _ = read_spec()
        model = SemanticFixture(lambda text: response(text, [fact(text,
            value=92 if text == spec['positive_message'] else 88,
            number='ninety-two percent' if text == spec['positive_message'] else '88%')]))
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()) as output:
            with patch.object(JsonModel, '_complete', side_effect=AssertionError('no provider in fixture tests')):
                with patch.object(PurchaseExecutor, 'choose', rule_choose):
                    for name in spec['scenarios']:
                        run(Path(directory) / name, name, model, spec)
            self.assertEqual(output.getvalue().count('"passed": true'), 3)
            self.assertEqual(len([m for m in model.calls if 'text' in m]), 5)
