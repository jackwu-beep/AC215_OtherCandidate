import ast
import copy
from pathlib import Path
import unittest

from contracts.purchase_quality import AnnotationSheet, CandidateAnnotation, QualityCase, QualityGold, QualityTrace
from inspectbeforebuy_api.simulation.quality import evaluate, score_case


def scenario():
    case = QualityCase(case_id='one', category='phone', split='test', source_mode='synthetic',
        collected_at='2026-11-02T00:00:00+00:00', request='A phone at most USD 200 before tax', deadline_seconds=259200,
        budget_scope='before_tax', requirements=[{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': 200, 'evidence_kind': 'seller_statement'}], limits={'model_requests': 24, 'candidate_details': 12, 'investigations': 3}, candidates=[
            {'candidate_id': i, 'snapshot_sha256': 'a' * 64, 'seller_group': 'seller-' + i, 'snapshot_file': i + '.json'} for i in ('good', 'ordinary', 'bad', 'unknown')]).model_dump()
    labels = [
        {'candidate_id': 'good', 'eligibility': 'PASS', 'worth_investigating': True, 'value_grade': 3, 'source_ids': ['observed-good'], 'reason': 'Independent actual-unit inspection'},
        {'candidate_id': 'ordinary', 'eligibility': 'PASS', 'worth_investigating': True, 'value_grade': 1, 'source_ids': ['observed-ordinary'], 'reason': 'Qualified but lower buying value'},
        {'candidate_id': 'bad', 'eligibility': 'FAIL', 'worth_investigating': False, 'value_grade': 0, 'source_ids': ['observed-bad'], 'reason': 'Observed required condition failed'},
        {'candidate_id': 'unknown', 'eligibility': 'UNKNOWN', 'worth_investigating': True, 'value_grade': None, 'source_ids': [], 'reason': 'Actual-unit condition unavailable'}]
    gold = QualityGold(case_id='one', annotator_ids=['person-a', 'person-b'], labels=labels).model_dump()
    trace = QualityTrace(case_id='one', model_mode='fixture', discovered=['good', 'ordinary', 'bad', 'unknown'],
        screened=['good','ordinary','unknown'],screening_exclusions={'bad':'Known price exceeds budget'},
        detailed=['good', 'ordinary', 'bad'], investigated=['good', 'ordinary'], ranked=['good', 'ordinary', 'unknown'],
        recommended=['good', 'ordinary'], model_requests=7, search_requests=1, detail_requests=3).model_dump()
    return case, gold, trace


class QualityScorerTests(unittest.TestCase):
    def test_obvious_negative_only_case_does_not_have_to_spend_money_to_pass_native_campaign(self):
        case,gold,trace=scenario();trace['model_mode']='native'
        other,other_gold,other_trace=copy.deepcopy((case,gold,trace))
        other['case_id']=other_gold['case_id']=other_trace['case_id']='all-negative'
        for label in other_gold['labels']:
            label.update(eligibility='FAIL',worth_investigating=False,value_grade=0,source_ids=['listing:'+label['candidate_id']])
        other_trace.update(screened=[],investigated=[],ranked=[],recommended=[],model_requests=0,model_mode='fixture',screening_exclusions={})
        report=evaluate([case,other],[gold,other_gold],[trace,other_trace],require_native=True)
        self.assertTrue(report['passed'],report['gates'])

    def test_twenty_eight_worthwhile_candidates_can_pass_with_only_five_ranked(self):
        case,gold,trace=scenario()
        extras=['worth-'+str(n) for n in range(25)]
        for identity in extras:
            case['candidates'].append({'candidate_id':identity,'snapshot_sha256':'a'*64,'seller_group':identity,'snapshot_file':identity+'.json'})
            gold['labels'].append({'candidate_id':identity,'eligibility':'UNKNOWN','worth_investigating':True,'value_grade':None,'source_ids':[],'reason':'Worth obtaining unit evidence'})
        trace['discovered']+=extras;trace['screened']+=extras;trace['ranked']+=extras[:2]
        report=evaluate([case],[gold],[trace])
        self.assertTrue(report['passed'],report['gates'])
        self.assertEqual(report['summary']['screening_recall_micro'],1)
        self.assertEqual(report['summary']['investigation_precision'],1)
        self.assertEqual(report['summary']['candidate_recall_at_5_micro'],5/28)
        self.assertEqual(report['cases'][0]['top5_recall_upper_bound'],5/28)

    def test_screening_is_explicit_and_cannot_be_inferred_from_a_good_ranking(self):
        case,gold,trace=scenario();trace['screened']=None
        report=evaluate([case],[gold],[trace])
        self.assertFalse(report['gates']['screening_trace_present'])
        self.assertIsNone(report['summary']['screening_recall_micro'])

    def test_filtering_a_good_item_keeps_it_in_recall_and_identifies_the_stage(self):
        case,gold,trace=scenario()
        trace.update(screened=['ordinary','unknown'],screening_exclusions={'good':'Wrong model rule','bad':'Over budget'},
            investigated=['ordinary'],ranked=['ordinary','unknown'],recommended=['ordinary'])
        report=evaluate([case],[gold],[trace])
        self.assertFalse(report['gates']['screening_recall'])
        self.assertEqual(report['summary']['recommendation_recall_micro'],.5)
        self.assertEqual(report['cases'][0]['misses'][0]['primary_reason'],'screened_out')

    def test_spending_on_unworthy_items_and_impossible_stage_traces_fail(self):
        case,gold,trace=scenario();trace['investigated'].append('bad')
        report=evaluate([case],[gold],[trace])
        self.assertFalse(report['gates']['investigation_precision'])
        self.assertFalse(report['gates']['protocol_valid'])

    def test_correct_recommendations_report_requests_per_actual_success(self):
        case,gold,trace=scenario();summary=evaluate([case],[gold],[trace])['summary']
        self.assertEqual(summary['requests_per_successful_goal'],7)
        self.assertEqual(summary['requests_per_correct_recommendation'],3.5)

    def test_positive_recommendation_and_value_ranking_are_required(self):
        case, gold, trace = scenario()
        report = evaluate([case], [gold], [trace])
        self.assertTrue(report['passed'])
        self.assertEqual(report['summary']['recommendation_recall_micro'], 1)
        self.assertEqual(report['summary']['supported_precision'], 1)
        self.assertEqual(report['summary']['ndcg_at_3'], 1)

    def test_reject_everything_has_zero_recall_and_undefined_precision(self):
        case, gold, trace = scenario()
        trace['recommended'] = []
        report = evaluate([case], [gold], [trace])
        self.assertFalse(report['passed'])
        self.assertEqual(report['summary']['false_negative'], 2)
        self.assertEqual(report['summary']['recommendation_recall_micro'], 0)
        self.assertIsNone(report['summary']['supported_precision'])
        self.assertEqual(report['summary']['normalized_value_regret'], 1)

    def test_uninvestigated_positive_remains_in_denominator_and_keeps_budget_reason(self):
        case, gold, trace = scenario()
        trace.update(investigated=['ordinary'], recommended=['ordinary'], miss_reasons={'good': 'budget_exhausted'}, error_code='goal_investigation_budget_exhausted')
        score = score_case(case, gold, trace)
        self.assertEqual(score['recommendation_recall'], .5)
        self.assertEqual(score['misses'][0]['primary_reason'], 'not_allocated')
        self.assertEqual(score['misses'][0]['reported_reason'], 'budget_exhausted')

    def test_missing_execution_is_not_dropped(self):
        case, gold, trace = scenario()
        report = evaluate([case], [gold], [])
        self.assertFalse(report['passed'])
        self.assertEqual(report['summary']['recommendation_recall_micro'], 0)
        self.assertEqual(report['summary']['missing_runs'], 1)
        self.assertEqual(report['summary']['miss_reasons'], {'execution_failed': 2})

    def test_unknown_recommendation_is_not_a_confirmed_negative_or_a_success(self):
        case, gold, trace = scenario()
        trace.update(investigated=['good', 'ordinary', 'unknown'], detailed=['good', 'ordinary', 'unknown'], recommended=['good', 'ordinary', 'unknown'])
        report = evaluate([case], [gold], [trace])
        self.assertFalse(report['passed'])
        self.assertEqual(report['summary']['false_positive'], 0)
        self.assertEqual(report['summary']['unsupported_recommendations'], 1)
        self.assertAlmostEqual(report['summary']['supported_precision'], 2 / 3)

    def test_known_bad_recommendation_and_wrong_value_order_fail_independently(self):
        case, gold, trace = scenario()
        trace['recommended'] = ['ordinary', 'good', 'bad']
        report = evaluate([case], [gold], [trace])
        self.assertFalse(report['gates']['no_hard_failure_recommendations'])
        self.assertFalse(report['gates']['value_regret'])
        self.assertLess(report['summary']['ndcg_at_3'], .9)
        self.assertEqual(report['summary']['recommendation_recall_micro'], 1)

    def test_no_qualified_pool_has_no_fake_perfect_recall(self):
        case, gold, trace = scenario()
        for label in gold['labels']:
            label.update(eligibility='UNKNOWN', value_grade=None)
        trace['recommended'] = []
        score = score_case(case, gold, trace)
        self.assertIsNone(score['recommendation_recall'])
        self.assertIsNone(score['ndcg_at_3'])
        self.assertIsNone(score['goal_has_correct_recommendation'])

    def test_capacity_pressure_is_reported_without_removing_false_negatives(self):
        case, gold, trace = scenario()
        case['limits']['investigations'] = 1
        case['cohort'] = 'capacity_pressure'
        trace.update(investigated=['good'], recommended=['good'], miss_reasons={'ordinary': 'budget_exhausted'})
        score = score_case(case, gold, trace)
        self.assertEqual(score['capacity_recall_upper_bound'], .5)
        self.assertEqual(score['recommendation_recall'], .5)
        self.assertEqual(score['false_negative'], 1)

    def test_native_acceptance_cannot_be_obtained_by_fixture_or_saved_response(self):
        case, gold, trace = scenario()
        for mode in ('fixture', 'stored_response', 'mixed'):
            trace['model_mode'] = mode
            self.assertFalse(evaluate([case], [gold], [trace], require_native=True)['passed'])

    def test_budget_and_deadline_violations_fail_even_with_all_correct_recommendations(self):
        case, gold, trace = scenario()
        trace.update(model_requests=25, elapsed_seconds=259201)
        report = evaluate([case], [gold], [trace])
        self.assertFalse(report['gates']['protocol_valid'])
        self.assertEqual(report['summary']['protocol_violations'], 2)

    def test_duplicate_unknown_and_incomplete_identities_are_rejected(self):
        case, gold, trace = scenario()
        for ids in (['good', 'good'], ['nonexistent']):
            with self.assertRaises(ValueError):
                score_case(case, gold, {**trace, 'recommended': ids})
        with self.assertRaises(ValueError):
            evaluate([case], [gold], [trace, trace])
        with self.assertRaises(ValueError):
            score_case(case, {**gold, 'labels': gold['labels'][:-1]}, trace)

    def test_scorer_does_not_import_product_decisions_or_model(self):
        from inspectbeforebuy_api.simulation import quality
        tree = ast.parse(Path(quality.__file__).read_text())
        names = [n.module if isinstance(n, ast.ImportFrom) else n.names[0].name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
        self.assertEqual(names, ['collections', 'math'])

    def test_phone_average_cannot_hide_failed_camera_group(self):
        case, gold, trace = scenario()
        cases, golds, runs = [], [], []
        for n in range(20):
            c, g, t = copy.deepcopy((case, gold, trace))
            c['case_id'] = g['case_id'] = t['case_id'] = str(n)
            cases.append(c); golds.append(g); runs.append(t)
        c, g, t = copy.deepcopy((case, gold, trace))
        c.update(case_id='camera', category='camera')
        g['case_id'] = t['case_id'] = 'camera'
        t.update(recommended=[], miss_reasons={'good': 'budget_exhausted', 'ordinary': 'budget_exhausted'})
        report = evaluate(cases + [c], golds + [g], runs + [t])
        self.assertGreater(report['summary']['recommendation_recall_micro'], .9)
        self.assertFalse(report['passed'])
        self.assertFalse(report['category_pass']['camera'])

    def test_perfect_small_sample_does_not_have_certain_population_success(self):
        case, gold, trace = scenario()
        interval = evaluate([case], [gold], [trace])['summary']['goal_completion_95pct_wilson']
        self.assertLess(interval[0], .5)
        self.assertAlmostEqual(interval[1], 1)


class QualityContractTests(unittest.TestCase):
    def test_unknown_cannot_receive_verified_value_or_pass_without_source(self):
        _, gold, _ = scenario()
        for label in [{**gold['labels'][0], 'source_ids': []}, {**gold['labels'][3], 'value_grade': 3}]:
            with self.assertRaises(ValueError):
                CandidateAnnotation.model_validate(label)

    def test_independent_annotator_and_dispute_rules_are_explicit(self):
        _, gold, _ = scenario()
        for change in ({'annotator_ids': ['same', 'same']}, {'disputed_candidate_ids': ['good']},
                {'disputed_candidate_ids': ['good'], 'adjudicator_id': 'person-a'}):
            with self.assertRaises(ValueError):
                QualityGold.model_validate({**gold, **change})
        with self.assertRaises(ValueError):
            AnnotationSheet(case_id='one', annotator_id='x', attests_independent=False, labels=gold['labels'])

    def test_pool_paths_timestamps_and_evidence_bindings_are_validated(self):
        case, _, _ = scenario()
        for path in ('/private/file', '../outside.json', 'folder/../../file'):
            value = copy.deepcopy(case)
            value['candidates'][0]['snapshot_file'] = path
            with self.assertRaises(ValueError):
                QualityCase.model_validate(value)
        with self.assertRaises(ValueError):
            QualityCase.model_validate({**case, 'collected_at': '2026-11-02T00:00:00'})
