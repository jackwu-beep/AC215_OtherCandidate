import json
from pathlib import Path
import tempfile
import unittest

from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.semantic_verifier import sha, validate_response
from scripts.replay_semantic_verifier import FIXTURES, ReplayModel, ReplayStore, digest


class SemanticReplayTests(unittest.TestCase):
    def test_supplemental_counts_keep_live_provider_calls_distinct_from_replay(self):
        from scripts.replay_semantic_verifier import breakdown
        for mode in ('live', 'offline'):
            with tempfile.TemporaryDirectory() as directory:
                store = ReplayStore(directory, {'mode': mode, 'completion_replay_limit': 4,
                    'budgets': {'case_model_requests': 2}})
                store.reserve('one', 0)
                result = breakdown(store, {})
                self.assertEqual(result['provider_requests'], int(mode == 'live'))
                self.assertEqual(result['completion_replays'], int(mode == 'offline'))

    def test_diagnosis_distinguishes_extraction_rejection_writeback_and_assessment(self):
        from scripts.diagnose_semantic_failures import classify
        record = {'replies': []}
        issue = {'kind': 'finding_declared_value', 'field': 'battery_capacity_pct', 'expected': 77}
        call = {'tool': 'model.semantic_verifier', 'status': 'REJECTED'}
        self.assertEqual(classify(record, [], [issue]), 'EXTRACTION_NOT_EXECUTED')
        self.assertEqual(classify(record, [call], [issue]), 'VERIFIER_REJECTED_OR_UNKNOWN')
        call['status'] = 'SUCCEEDED'
        record['replies'] = [{'semantic_review': {'status': 'SUPPORTED', 'claims': []}}]
        self.assertEqual(classify(record, [call], [issue]), 'EXTRACTION_SEMANTIC_MISMATCH')
        record['replies'][0]['semantic_review']['claims'] = [{'field': 'battery_capacity_pct', 'value': 77}]
        self.assertEqual(classify(record, [call], [issue]), 'WRITEBACK_FAILURE')
        self.assertEqual(classify(record, [call], [{'kind': 'wrong_verdict'}]), 'ASSESSMENT_OR_ACTION')

    def test_fixture_replay_is_anchored_to_public_text_and_distinguishable_from_provider_response(self):
        fixture = json.loads(FIXTURES.read_text())
        self.assertEqual(fixture['origin'], 'hand_authored_contract_fixture')
        for row in fixture['responses']:
            self.assertEqual(row['response']['source_sha256'], sha(row['text']))
            self.assertEqual(set(row), {'origin', 'text', 'response'})
            if row['response']['facts']:
                validate_response(row['response'], {'message': row['text']})
        row = fixture['responses'][0]
        model = ReplayModel({sha(row['text']): row}, 'v2')
        public = {'schema_version': 'semantic-verifier-v2', 'source_sha256': sha(row['text']),
                  'text': row['text'], 'thread': 'single offered device'}
        completion = model.complete([{'content': json.dumps(public)}])
        self.assertTrue(completion.request_id.startswith('replay:'))
        self.assertEqual(completion.provider, 'replay')
        self.assertEqual(completion.usage, {})
        for changed in ({**public, 'text': 'different text'}, {**public, 'hidden_fact': 77},
                        {'candidates': []}):
            with self.assertRaises(ModelError):
                model.complete([{'content': json.dumps(changed)}])

    def test_legacy_projection_preserves_values_quotes_and_non_current_applicability(self):
        fixture = json.loads(FIXTURES.read_text())
        for row in fixture['responses']:
            model = ReplayModel({sha(row['text']): row}, 'v1')
            public = {'schema_version': 'semantic-verifier-v1', 'source_sha256': sha(row['text']),
                      'text': row['text'], 'thread': 'single offered device'}
            projected = model.complete([{'content': json.dumps(public)}]).data
            for before, after in zip(row['response']['facts'], projected['facts']):
                self.assertEqual(after['value'], before['value'])
                self.assertEqual(after['quote'], before['quote'])
                self.assertEqual(after['certainty'], before['certainty'])
                self.assertEqual(after['unit'] == 'offered', before['unit'] == 'offered')

    def test_replay_ledger_is_bounded_and_does_not_create_a_provider_ledger(self):
        metadata = {'completion_replay_limit': 4, 'budgets': {'case_model_requests': 2}}
        with tempfile.TemporaryDirectory() as directory:
            store = ReplayStore(directory, metadata)
            store.reserve('first', 0)
            store.reserve('first', 0)
            with self.assertRaises(ModelError):
                store.reserve('first', 0)
            store.reserve('second', 0)
            store.reserve('second', 0)
            with self.assertRaises(ModelError):
                store.reserve('third', 0)
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT round_id,count(*) FROM calls GROUP BY round_id').fetchall(), [(1, 3), (2, 1)])
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='provider_requests'").fetchone())
