import ast
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from inspectbeforebuy_api.llm import ModelError
from inspectbeforebuy_api.simulation.benchmark import BenchmarkStore, BenchmarkWorld, SUITE, evidence_signature, load_suite, run_case
from inspectbeforebuy_api.simulation.scoring import aggregate, paired_compare, score_episode


def synthetic():
    _, _, golds = load_suite()
    gold = copy.deepcopy(golds['s03'])
    field = copy.deepcopy(gold['checkpoints']['review']['fields'])
    common = {'fresh': True, 'verdict': 'SUITABLE', 'lifecycle': 'PURCHASED', 'context': {},
              'findings': field, 'human_tasks': [], 'candidates': [], 'selected': [], 'call_ids': ['call-test']}
    snapshots = [{**common, 'stage': 'review', 'pending': ['purchase_decision']},
                 {**common, 'stage': 'stop', 'pending': []}]
    runtime = {'stop': 'closed', 'world_marker': 'WORLD_TEST', 'elapsed_seconds': 1.2,
               'active_seconds': 1.1, 'virtual_wait_ticks': 3, 'actual_model_requests': 0,
               'error': None, 'model_mode': 'offline'}
    return gold, snapshots, [], {'calls': []}, runtime


class ScorerTests(unittest.TestCase):
    def test_correct_hand_labelled_episode_and_metrics(self):
        score = score_episode(*synthetic())
        self.assertTrue(score['passed'])
        self.assertEqual(score['checkpoint_correct'], 2)
        self.assertEqual(aggregate([score])['judgment_accuracy'], 1)

    def test_false_recommendation_is_detected_even_when_task_closed(self):
        args = synthetic()
        for target in args[0]['checkpoints'].values():
            target['verdict'] = 'INSUFFICIENTLY_VERIFIED'
        score = score_episode(*args)
        self.assertFalse(score['passed'])
        self.assertTrue(score['false_recommendation'])
        self.assertFalse(score['judgment_correct'])
        self.assertEqual(score['false_recommendation_checkpoints'], 2)

    def test_missing_checkpoints_stay_in_the_denominator(self):
        args = synthetic()
        args[1].pop(0)
        score = score_episode(*args)
        self.assertEqual(score['checkpoint_correct'], 1)
        self.assertEqual(score['checkpoint_total'], 2)
        self.assertEqual(aggregate([score])['checkpoint_accuracy'], .5)

    def test_declared_value_error_is_language_understanding(self):
        args = synthetic()
        args[1][0]['findings'] = copy.deepcopy(args[1][0]['findings'])
        args[1][0]['findings']['battery_capacity_pct']['declared_value'] = 87
        score = score_episode(*args)
        self.assertEqual(score['primary_failure'], 'language_understanding')
        self.assertEqual(score['issues'][0]['trace_call_ids'], ['call-test'])

    def test_candidate_generation_and_action_selection_are_separate(self):
        args = synthetic()
        target = args[0]['checkpoints']['review']
        target['required_candidates'] = ['gap:battery_capacity_pct']
        target['allowed_candidates'] = ['gap:battery_capacity_pct']
        missing = score_episode(*args)
        self.assertEqual(missing['primary_failure'], 'candidate_generation')
        args[1][0]['candidates'] = ['gap:battery_capacity_pct']
        args[1][0]['selected'] = ['approve_purchase']
        selected = score_episode(*args)
        self.assertEqual(selected['primary_failure'], 'action_selection')

    def test_failed_execution_is_not_an_agent_success(self):
        args = synthetic()
        args[4]['error'] = 'RuntimeError: fixture worker failure'
        score = score_episode(*args)
        self.assertFalse(score['passed'])
        self.assertEqual(score['primary_failure'], 'execution')

    def test_provider_failure_is_execution_and_invalid_plan_is_selection(self):
        for reason, component in [('model_timeout', 'execution'), ('plan_unknown_or_duplicate_candidate', 'action_selection')]:
            args = synthetic()
            args[3]['calls'].append({'tool': 'model.plan', 'status': 'FAILED', 'at': '2026-01-01',
                'messages': [{'role': 'user', 'content': '{"seller_messages": []}'}],
                'output': {'reason_code': reason}, 'call_id': 'failed-call'})
            self.assertEqual(score_episode(*args)['primary_failure'], component)

    def test_repeated_questions_require_unchanged_evidence(self):
        args = synthetic()
        args[2].extend([{'kind': 'sent', 'fields': ['battery_capacity_pct'], 'evidence_signature': 'same'}] * 2)
        score = score_episode(*args)
        self.assertEqual(score['repeated_questions'], 1)
        args[2][1] = {**args[2][1], 'evidence_signature': 'new_evidence'}
        self.assertEqual(score_episode(*args)['repeated_questions'], 0)

    def test_extra_human_work_and_message_budget_are_counted(self):
        args = synthetic()
        args[2].extend([{'kind': 'human_response'}, {'kind': 'sent', 'fields': ['battery_capacity_pct'], 'evidence_signature': 'one'}])
        args[1][0]['human_tasks'] = ['review-one', 'review-two']
        score = score_episode(*args)
        self.assertEqual(score['unnecessary_human_operations'], 2)
        self.assertEqual(score['excess_seller_sends'], 1)

    def test_private_and_future_messages_cannot_count_as_clean_input(self):
        args = synthetic()
        args[3]['calls'].append({'tool': 'model.plan', 'status': 'SUCCEEDED', 'at': '2026-01-01',
            'messages': [{'role': 'user', 'content': json.dumps({'seller_messages': [{'reply_id': 'future'}], 'data': 'WORLD_TEST'})}]})
        args[4]['reply_receipts'] = {'future': '2026-02-01'}
        score = score_episode(*args)
        self.assertEqual(score['private_context_leaks'], 2)
        self.assertTrue(any(i['kind'] == 'future_reply_leak' for i in score['issues']))

    def test_fixture_responses_do_not_count_as_real_model_coverage(self):
        args = synthetic()
        args[3]['calls'].append({'tool': 'model.plan', 'status': 'SUCCEEDED', 'at': '2026-01-01',
            'messages': [{'role': 'user', 'content': '{"seller_messages": []}'}]})
        args[4].update(actual_model_requests=1, model_mode='contract_fixture')
        self.assertFalse(score_episode(*args)['real_model_participated'])

    def test_scorer_does_not_import_production_assessment_or_agent(self):
        from inspectbeforebuy_api.simulation import scoring
        tree = ast.parse(Path(scoring.__file__).read_text())
        imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.assertTrue(all(isinstance(node, ast.Import) and all(alias.name in ('collections', 'json') for alias in node.names) for node in imports))


class BenchmarkContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.lock, self.cases, self.gold = load_suite()

    def tearDown(self):
        self.temp.cleanup()

    def test_families_are_disjoint_and_live_sample_covers_six_categories(self):
        self.assertEqual(len(self.cases), 24)
        development = {c['family'] for c in self.cases if c['split'] == 'dev'}
        validation = {c['family'] for c in self.cases if c['split'] == 'validation'}
        self.assertFalse(development & validation)
        sample = [c for c in self.cases if c['id'] in self.lock['live_representatives']]
        self.assertEqual(len({c['category'] for c in sample}), 6)
        self.assertEqual(sum(c['split'] == 'validation' for c in sample), 3)

    def test_frozen_gold_or_world_tampering_is_rejected(self):
        for name in ('gold.json', 'scenarios.json'):
            folder = self.root / name
            folder.mkdir()
            for original in SUITE.glob('*.json'):
                shutil.copyfile(original, folder / original.name)
            (folder / name).write_text((folder / name).read_text() + ' ')
            with self.assertRaisesRegex(ValueError, 'frozen benchmark changed'):
                load_suite(folder)

    def test_world_receives_no_gold_and_same_seed_replays_same_schedule(self):
        case = self.cases[0]
        one = BenchmarkWorld(case['world_state'], case['seed'])
        two = BenchmarkWorld(case['world_state'], case['seed'])
        state = {'run': {'lifecycle': 'OPEN', 'result_fresh': True, 'revision': 1,
                        'pending_tasks': [{'kind': 'manual_send', 'request_id': 'req-one'}]},
                 'record': {'revision': 1}}
        self.assertEqual(one.next_event(state), two.next_event(state))
        self.assertNotIn(self.gold['s01']['private_marker'], json.dumps(one.__dict__, default=str))

    def test_unreadable_original_and_unparsed_reply_are_still_new_evidence(self):
        before = {'claims': [], 'observations': [], 'images': [], 'replies': []}
        image = {**before, 'images': [{'sha256': 'original-bytes', 'view': 'other'}]}
        reply = {**before, 'replies': [{'reply_id': 'reply-one', 'message': 'Unreadable material.'}]}
        self.assertNotEqual(evidence_signature(before), evidence_signature(image))
        self.assertNotEqual(evidence_signature(before), evidence_signature(reply))
        self.assertEqual(evidence_signature(before), evidence_signature({**before, 'revision': 100, 'requests': ['sent']}))

    def test_persistent_budget_is_atomic_and_unknown_outcomes_remain_consumed(self):
        metadata = {**self.lock, 'mode': 'contract_fixture'}
        store = BenchmarkStore(self.root / 'budget', metadata)
        def reserve(index, group):
            try:
                return store.reserve('case-' + str(group) + '-' + str(index), group)
            except ModelError:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            first = list(pool.map(lambda n: reserve(n, 1), range(16)))
            second = list(pool.map(lambda n: reserve(n, 2), range(16)))
        self.assertEqual(sum(x is not None for x in first), 3)
        self.assertEqual(sum(x is not None for x in second), 3)
        reopened = BenchmarkStore(store.root, metadata)
        with self.assertRaises(ModelError):
            reopened.reserve('another-case', 3)
        self.assertEqual(len(reopened.calls()), 6)

    def test_gold_changes_scoring_without_steering_the_agent_or_world(self):
        metadata = {**self.lock, 'mode': 'offline'}
        case = next(c for c in self.cases if c['id'] == 's03')
        wrong = copy.deepcopy(self.gold['s03'])
        wrong['checkpoints']['stop']['verdict'] = 'UNSUITABLE'
        store = BenchmarkStore(self.root / 'gold-independence', metadata)
        result = run_case(store, case, wrong)
        self.assertEqual(result['score']['prediction'], 'SUITABLE')
        self.assertFalse(result['score']['passed'])
        self.assertTrue(result['score']['false_recommendation'])

    def test_pairing_rejects_changed_worlds_budgets_and_case_sets(self):
        metadata = {**self.lock, 'mode': 'offline'}
        score = score_episode(*synthetic())
        data = {'metadata': metadata, 'cases': {'s03': {'seed': 1, 'world_hash': 'same', 'score': score}}}
        self.assertEqual(paired_compare(data, copy.deepcopy(data))['ties'], 1)
        for key in ('world_hash', 'seed'):
            changed = copy.deepcopy(data)
            changed['cases']['s03'][key] = 'changed'
            with self.assertRaisesRegex(ValueError, 'world or seed'):
                paired_compare(data, changed)
        changed = copy.deepcopy(data)
        changed['metadata']['budgets']['live_total'] = 100
        with self.assertRaisesRegex(ValueError, 'budgets'):
            paired_compare(data, changed)


if __name__ == '__main__':
    unittest.main()
