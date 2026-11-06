from collections import Counter
import math


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def score_case(case, gold, trace):
    universe = {c['candidate_id'] for c in case['candidates']}
    labels = {c['candidate_id']: c for c in gold['labels']}
    if set(labels) != universe or gold['case_id'] != case['case_id']:
        raise ValueError('quality_gold_must_cover_frozen_pool')
    absent = trace is None
    trace = trace or {'case_id': case['case_id'], 'error_code': 'missing_run'}
    if trace['case_id'] != case['case_id']:
        raise ValueError('quality_trace_case_mismatch')
    screening_reported = trace.get('screened') is not None
    stages = {k: list(trace.get(k) or []) for k in ('discovered', 'screened', 'detailed', 'investigated', 'ranked', 'recommended')}
    if any(set(ids) - universe or len(ids) != len(set(ids)) for ids in stages.values()):
        raise ValueError('quality_trace_outside_frozen_pool_or_duplicate')
    if set(trace.get('miss_reasons', {})) - universe:
        raise ValueError('quality_miss_reason_candidate_unknown')
    exclusions = trace.get('screening_exclusions', {})
    if set(exclusions) - universe:
        raise ValueError('quality_screening_exclusion_candidate_unknown')
    violations = []
    for earlier, later in [('discovered', 'detailed'), ('detailed', 'investigated'), ('investigated', 'recommended'), ('discovered', 'ranked')]:
        if set(stages[later]) - set(stages[earlier]):
            violations.append(later + '_without_' + earlier)
    if screening_reported:
        for earlier, later in [('discovered','screened'),('screened','investigated'),('screened','ranked')]:
            if set(stages[later]) - set(stages[earlier]):
                violations.append(later + '_without_' + earlier)
        if set(exclusions) & set(stages['screened']):
            violations.append('screened_candidate_also_excluded')
    limits = case['limits']
    for field, limit in [('model_requests', 'model_requests'), ('search_requests', 'search_requests'), ('detail_requests', 'candidate_details')]:
        if trace.get(field, 0) > limits[limit]:
            violations.append(field + '_exceeded')
    if len(stages['investigated']) > limits['investigations']:
        violations.append('investigation_allowance_exceeded')
    if len(stages['detailed']) > trace.get('detail_requests', 0):
        violations.append('detail_receipts_missing')
    if trace.get('elapsed_seconds', 0) > case['deadline_seconds']:
        violations.append('deadline_exceeded')
    qualified = {i for i, c in labels.items() if c['eligibility'] == 'PASS'}
    potential = {i for i, c in labels.items() if c['worth_investigating']}
    failed = {i for i, c in labels.items() if c['eligibility'] == 'FAIL'}
    unknown = universe - qualified - failed
    recommended = set(stages['recommended'])
    true = qualified & recommended
    false = failed & recommended
    unsupported = unknown & recommended
    losses = []
    for identity in sorted(qualified - recommended):
        if absent:
            reason = 'execution_failed'
        elif identity not in stages['discovered']:
            reason = 'not_discovered'
        elif screening_reported and identity not in stages['screened']:
            reason = 'screened_out'
        elif identity not in stages['detailed']:
            reason = 'detail_not_read'
        elif identity not in stages['investigated']:
            reason = 'not_allocated'
        else:
            reason = trace.get('miss_reasons', {}).get(identity, 'execution_failed' if trace.get('error_code') else 'unexplained')
        losses.append({'candidate_id': identity, 'primary_reason': reason,
            'reported_reason': trace.get('miss_reasons', {}).get(identity), 'run_error_code': trace.get('error_code'),
            'path': {key: identity in ids for key, ids in stages.items()}})
    gains = {i: 2 ** c['value_grade'] - 1 if c['eligibility'] == 'PASS' else 0 for i, c in labels.items()}
    ideal = sorted(gains.values(), reverse=True)[:3]
    denominator = sum(g / math.log2(n + 2) for n, g in enumerate(ideal))
    dcg = sum(gains[i] / math.log2(n + 2) for n, i in enumerate(stages['recommended'][:3]))
    best = max((labels[i]['value_grade'] for i in qualified), default=0)
    chosen = labels[stages['recommended'][0]]['value_grade'] or 0 if stages['recommended'] else 0
    capacity = min(limits['investigations'], limits['candidate_details'], len(qualified))
    retained = potential & set(stages['screened'])
    worthwhile_investigated = potential & set(stages['investigated'])
    return {'case_id': case['case_id'], 'category': case['category'], 'split': case['split'], 'cohort': case['cohort'],
        'source_mode': case['source_mode'], 'model_mode': trace.get('model_mode'), 'missing_run': absent,
        'qualified': len(qualified), 'potential': len(potential), 'unknown': len(unknown),
        'true_positive': len(true), 'false_positive': len(false), 'false_negative': len(qualified - recommended),
        'unsupported_recommendations': len(unsupported), 'recommendations': len(recommended),
        'potential_in_top5': len(potential & set(stages['ranked'][:5])),
        'top5_count': len(stages['ranked'][:5]), 'screening_reported': screening_reported,
        'potential_retained': len(retained), 'investigated': len(stages['investigated']),
        'worthwhile_investigated': len(worthwhile_investigated),
        'screening_recall': ratio(len(retained),len(potential)) if screening_reported else None,
        'investigation_precision': ratio(len(worthwhile_investigated),len(stages['investigated'])),
        'top5_precision': ratio(len(potential & set(stages['ranked'][:5])),len(stages['ranked'][:5])),
        'top5_recall_upper_bound': ratio(min(5,len(potential)),len(potential)),
        'screening_misses': [{'candidate_id':i,'reason':exclusions.get(i,'not_retained')} for i in sorted(potential-set(stages['screened']))] if screening_reported else [],
        'qualified_investigated': len(qualified & set(stages['investigated'])),
        'candidate_recall_at_5': ratio(len(potential & set(stages['ranked'][:5])), len(potential)),
        'investigation_recall': ratio(len(qualified & set(stages['investigated'])), len(qualified)),
        'recommendation_recall': ratio(len(true), len(qualified)),
        'known_label_precision': ratio(len(true), len(true) + len(false)),
        'supported_precision': ratio(len(true), len(recommended)),
        'capacity_recall_upper_bound': ratio(capacity, len(qualified)),
        'goal_has_correct_recommendation': bool(true) if qualified else None,
        'ndcg_at_3': dcg / denominator if denominator else None,
        'normalized_value_regret': (best - chosen) / best if best else None,
        'misses': losses, 'violations': violations, 'requests': trace.get('model_requests', 0)}


def aggregate(rows):
    totals = {k: sum(r[k] for r in rows) for k in ('qualified', 'potential', 'true_positive', 'false_positive', 'false_negative',
        'unsupported_recommendations', 'recommendations', 'qualified_investigated', 'potential_in_top5',
        'top5_count','potential_retained','investigated','worthwhile_investigated','requests')}
    def average(key):
        values = [r[key] for r in rows if r[key] is not None]
        return sum(values) / len(values) if values else None
    successes = sum(r['goal_has_correct_recommendation'] is True for r in rows)
    trials = sum(r['goal_has_correct_recommendation'] is not None for r in rows)
    interval = None
    if trials:
        z = 1.959963984540054
        p = successes / trials
        center = (p + z * z / (2 * trials)) / (1 + z * z / trials)
        half = z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials)) / (1 + z * z / trials)
        interval = [max(0, center - half), min(1, center + half)]
    return {'goals': len(rows), **totals, 'goal_completion_95pct_wilson': interval,
        'screening_recall_micro': ratio(totals['potential_retained'],totals['potential']) if all(r['screening_reported'] for r in rows) else None,
        'investigation_precision': ratio(totals['worthwhile_investigated'],totals['investigated']),
        'top5_precision': ratio(totals['potential_in_top5'],totals['top5_count']),
        'requests_per_successful_goal': ratio(totals['requests'],successes),
        'requests_per_correct_recommendation': ratio(totals['requests'],totals['true_positive']),
        'candidate_recall_at_5_micro': ratio(totals['potential_in_top5'], totals['potential']),
        'investigation_recall_micro': ratio(totals['qualified_investigated'], totals['qualified']),
        'recommendation_recall_micro': ratio(totals['true_positive'], totals['qualified']),
        'recommendation_recall_macro': average('recommendation_recall'),
        'known_label_precision': ratio(totals['true_positive'], totals['true_positive'] + totals['false_positive']),
        'supported_precision': ratio(totals['true_positive'], totals['recommendations']),
        'goal_completion': average('goal_has_correct_recommendation'),
        'ndcg_at_3': average('ndcg_at_3'), 'normalized_value_regret': average('normalized_value_regret'),
        'miss_reasons': dict(Counter(m['primary_reason'] for r in rows for m in r['misses'])),
        'unexplained_misses': sum(m['primary_reason'] == 'unexplained' for r in rows for m in r['misses']),
        'missing_runs': sum(r['missing_run'] for r in rows), 'protocol_violations': sum(len(r['violations']) for r in rows)}


def evaluate(cases, golds, traces, *, require_native=False):
    if len({c['case_id'] for c in cases}) != len(cases):
        raise ValueError('quality_duplicate_case')
    gold = {g['case_id']: g for g in golds}
    runs = {t['case_id']: t for t in traces}
    identities = {c['case_id'] for c in cases}
    if len(gold) != len(golds) or len(runs) != len(traces) or set(gold) != identities or set(runs) - identities:
        raise ValueError('quality_suite_identity_mismatch')
    rows = [score_case(c, gold[c['case_id']], runs.get(c['case_id'])) for c in cases]
    summary = aggregate(rows)
    core = aggregate([r for r in rows if r['cohort'] == 'core'])
    def at_least(value, target):
        return value is not None and value >= target
    gates = {'screening_trace_present': bool(rows) and all(r['screening_reported'] for r in rows),
        'screening_recall': at_least(summary['screening_recall_micro'], .95),
        'investigation_precision': at_least(summary['investigation_precision'], .9),
        'core_recommendation_recall': at_least(core['recommendation_recall_micro'], .9),
        'supported_precision': at_least(summary['supported_precision'], .95),
        'no_hard_failure_recommendations': summary['false_positive'] == 0,
        'no_unsupported_recommendations': summary['unsupported_recommendations'] == 0,
        'goal_completion': at_least(summary['goal_completion'], .9),
        'value_ranking': at_least(summary['ndcg_at_3'], .9),
        'value_regret': summary['normalized_value_regret'] is not None and summary['normalized_value_regret'] <= .1,
        'all_runs_present': summary['missing_runs'] == 0, 'protocol_valid': summary['protocol_violations'] == 0,
        'misses_explained': summary['unexplained_misses'] == 0,
        'native_when_required': not require_native or (any(r['model_mode']=='native' and r['requests']>0 for r in rows)
            and all(not r['investigated'] or r['model_mode']=='native' and r['requests']>0 for r in rows))}
    categories = {category: aggregate([r for r in rows if r['category'] == category]) for category in sorted({r['category'] for r in rows})}
    category_pass = {}
    for category in categories:
        subset = [r for r in rows if r['category'] == category]
        group = categories[category]
        group_core = aggregate([r for r in subset if r['cohort'] == 'core'])
        category_pass[category] = (at_least(group['screening_recall_micro'], .95)
            and at_least(group['investigation_precision'], .9)
            and at_least(group_core['recommendation_recall_micro'], .9) and at_least(group['supported_precision'], .95)
            and at_least(group['goal_completion'], .9) and at_least(group['ndcg_at_3'], .9)
            and group['normalized_value_regret'] is not None and group['normalized_value_regret'] <= .1)
    gates['each_category_passes'] = all(category_pass.values())
    return {'schema_version': 'purchase-quality-report-v2', 'scope': 'Frozen finite candidate pools; source and model modes reported per case; not market-wide recall',
        'passed': all(gates.values()), 'gates': gates, 'summary': summary, 'core': core, 'categories': categories, 'category_pass': category_pass, 'cases': rows}
