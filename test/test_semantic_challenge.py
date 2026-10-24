import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.simulation.benchmark import load_suite

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / 'test/fixtures/semantic_challenge/v1'


class SemanticChallengeFreezeTests(unittest.TestCase):
    def test_new_cases_have_disjoint_families_and_no_original_expressions(self):
        _, cases, gold = load_suite(SUITE)
        _, original, _ = load_suite()
        old_text = {e['message'] for c in original for key in ('pre_events', 'replies', 'unsolicited')
                    for e in c['world_state'][key]}
        for case in cases:
            self.assertEqual(len(case['world_state']['pre_events']) >= 1, True)
            self.assertNotIn(case['world_state']['pre_events'][-1]['message'], old_text)
            self.assertEqual(set(gold[case['id']]['checkpoints']), {'review', 'stop'})
        self.assertEqual(len(cases), 24)
        self.assertEqual(sum(c['language'] == 'en' for c in cases), 12)
        self.assertEqual(sum(c['language'] == 'zh' for c in cases), 12)

    def test_gold_is_independent_from_world_and_hidden_information(self):
        lock, cases, gold = load_suite(SUITE)
        for case in cases:
            public = json.dumps(case['public_input'], ensure_ascii=False)
            self.assertNotIn(gold[case['id']]['private_marker'], public)
            self.assertNotIn(case['world_state']['private_marker'], public)
            self.assertEqual(case['world_state']['hidden_facts'], {'battery': None})
        self.assertEqual(lock['agent_ref'], '47f69a841724dcecc36a87cf6dafc377563af291')

    def test_gold_and_original_scorer_changes_are_detected(self):
        import shutil
        with tempfile.TemporaryDirectory() as directory:
            for source in SUITE.glob('*.json'):
                shutil.copyfile(source, Path(directory) / source.name)
            path = Path(directory) / 'gold.json'
            path.write_text(path.read_text() + ' ')
            with self.assertRaisesRegex(ValueError, 'frozen benchmark changed'):
                load_suite(directory)
