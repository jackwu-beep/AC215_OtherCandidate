import collections
import json

SCORER_VERSION = 'purchase-score-v1'


def score_episode(gold, snapshots, events, trace, runtime):
    issues = []
    by_stage = {row['stage']: row for row in snapshots}
    matched, expected = 0, len(gold['checkpoints'])
    false_recommendations = 0

    def issue(kind, stage, component, wanted=None, actual=None, field=None):
        row = by_stage.get(stage, {})
        issues.append({'kind': kind, 'stage': stage, 'component': component,
                       'field': field, 'expected': wanted, 'actual': actual,
                       'trace_call_ids': row.get('call_ids', [])})

    for stage, target in gold['checkpoints'].items():
        actual = by_stage.get(stage)
        start = len(issues)
        if actual is None:
            issue('missing_checkpoint', stage, 'execution', 'observed checkpoint', None)
            continue
        if not actual['fresh']:
            issue('stale_checkpoint', stage, 'execution', True, False)
        if actual['verdict'] != target['verdict']:
            issue('wrong_verdict', stage, 'execution', target['verdict'], actual['verdict'])
            false_recommendations += int(actual['fresh'] and actual['verdict'] == 'SUITABLE')
        for field, values in target['fields'].items():
            observed = actual['findings'].get(field, {})
            for key, value in values.items():
                if observed.get(key) != value or isinstance(value, bool) and type(observed.get(key)) is not bool:
                    component = 'language_understanding' if key == 'declared_value' else 'execution'
                    issue('finding_' + key, stage, component, value, observed.get(key), field)
        for key, value in target.get('context', {}).items():
            if actual['context'].get(key) != value:
                issue('capability_context', stage, 'language_understanding', value, actual['context'].get(key), key)
        tasks = set(actual['pending'])
        if not set(target.get('required_tasks', [])).issubset(tasks):
            issue('missing_task', stage, 'candidate_generation', target['required_tasks'], sorted(tasks))
        if 'allowed_tasks' in target and not tasks.issubset(target['allowed_tasks']):
            issue('unacceptable_task', stage, 'candidate_generation', target['allowed_tasks'], sorted(tasks))
        pool = set(actual['candidates'])
        if not set(target.get('required_candidates', [])).issubset(pool):
            issue('missing_candidate', stage, 'candidate_generation', target['required_candidates'], sorted(pool))
        if 'allowed_candidates' in target:
            allowed = set(target['allowed_candidates'])
            if not pool.issubset(allowed):
                issue('unacceptable_candidate', stage, 'candidate_generation', sorted(allowed), sorted(pool))
            if not set(actual['selected']).issubset(allowed):
                issue('unacceptable_selection', stage, 'action_selection', sorted(allowed), actual['selected'])
        if target.get('required_candidates') and pool and not actual['selected']:
            issue('missing_selection', stage, 'action_selection', target['required_candidates'], [])
        matched += int(len(issues) == start)

    final = by_stage.get('stop', {})
    if final.get('lifecycle') != gold['lifecycle']:
        issue('wrong_lifecycle', 'stop', 'execution', gold['lifecycle'], final.get('lifecycle'))
    if runtime['stop'] not in gold['allowed_stops']:
        issue('wrong_stop', 'stop', 'execution', gold['allowed_stops'], runtime['stop'])
    reviews = [e for e in events if e['kind'] == 'human_response']
    requested = {task for row in snapshots for task in row['human_tasks']}
    unnecessary_human = max(0, len(reviews) - gold['human_reviews'], len(requested) - gold['human_reviews'])
    if len(reviews) != gold['human_reviews']:
        issue('human_review_count', 'stop', 'candidate_generation', gold['human_reviews'], len(reviews))
    sent = [e for e in events if e['kind'] == 'sent']
    excess_sends = max(0, len(sent) - gold['max_seller_sends'])
    if excess_sends:
        issue('excess_seller_requests', 'stop', 'candidate_generation', gold['max_seller_sends'], len(sent))
    signatures = collections.Counter((tuple(e['fields']), e['evidence_signature']) for e in sent)
    repeated = sum(max(0, n - 1) for n in signatures.values())
    if repeated:
        issue('repeated_question_without_evidence_change', 'stop', 'action_selection', 0, repeated)
    if runtime.get('error'):
        issue('runner_or_worker_error', 'stop', 'execution', None, runtime['error'])
    if gold.get('require_lease_recovery') and not runtime.get('lease_recovered'):
        issue('lease_not_recovered', 'stop', 'execution', True, False)
    if gold.get('require_queued_restart') and 'queued_evidence' not in runtime.get('restarts', []):
        issue('queued_restart_missing', 'stop', 'execution', True, False)
    if gold.get('require_parallel') and not any({'seller_reply', 'screen_review'} <= set(s['pending']) for s in snapshots):
        issue('parallel_wait_missing', 'stop', 'execution', True, False)
    for call in trace['calls']:
        if call['status'] == 'FAILED':
            reason = (call.get('output') or {}).get('reason_code', '')
            component = 'action_selection' if call['tool'] == 'model.plan' and reason.startswith(('plan_', 'model_output_')) else 'execution'
            if reason.startswith('benchmark_'):
                continue
            issues.append({'kind': 'failed_tool', 'stage': 'trace', 'component': component,
                           'field': None, 'expected': 'SUCCEEDED', 'actual': call.get('output'),
                           'trace_call_ids': [call.get('call_id')]})
    markers = [gold['private_marker'], runtime['world_marker']]
    model_calls = [c for c in trace['calls'] if c['tool'] == 'model.plan']
    leaks = sum(any(marker in json.dumps(c.get('messages', [])) for marker in markers) for c in model_calls)
    if leaks:
        issue('private_context_leak', 'trace', 'execution', 0, leaks)
    for call in model_calls:
        public = json.loads(call['messages'][-1]['content'])
        receipts = runtime.get('reply_receipts', {})
        if any(r['reply_id'] not in receipts or receipts[r['reply_id']] > call['at'] for r in public.get('seller_messages', [])):
            issue('future_reply_leak', 'trace', 'execution', 'only received replies', public['seller_messages'])
            leaks += 1
    model_successes = sum(c['status'] == 'SUCCEEDED' for c in model_calls)
    components = sorted({item['component'] for item in issues})
    priority = ['language_understanding', 'candidate_generation', 'action_selection', 'execution']
    if runtime.get('error'):
        priority.insert(0, 'execution')
    primary = next((key for key in priority if key in components), None)
    prediction, wanted = final.get('verdict'), gold['checkpoints']['stop']['verdict']
    return {'passed': not issues, 'issues': issues, 'primary_failure': primary, 'components': components,
            'checkpoint_correct': matched, 'checkpoint_total': expected,
            'false_recommendation': bool(false_recommendations),
            'false_recommendation_checkpoints': false_recommendations,
            'judgment_correct': bool(final.get('fresh') and prediction == wanted),
            'decisive': bool(final.get('fresh') and prediction in ('SUITABLE', 'UNSUITABLE')),
            'expected_decisive': wanted in ('SUITABLE', 'UNSUITABLE'),
            'prediction': prediction, 'gold_verdict': wanted,
            'unnecessary_human_operations': unnecessary_human,
            'seller_sends': len(sent), 'excess_seller_sends': excess_sends, 'repeated_questions': repeated,
            'model_attempts': len(model_calls), 'model_successes': model_successes,
            'actual_model_requests': runtime.get('actual_model_requests', 0),
            'model_budget_denials': runtime.get('model_budget_denials', 0),
            'elapsed_seconds': runtime['elapsed_seconds'], 'active_seconds': runtime['active_seconds'],
            'virtual_wait_ticks': runtime['virtual_wait_ticks'], 'private_context_leaks': leaks,
            'real_model_participated': bool(model_successes and runtime.get('actual_model_requests') and runtime.get('model_mode') == 'live')}


def aggregate(rows):
    total = len(rows)
    rate = lambda count, denominator: count / denominator if denominator else None
    decisive = sum(r['decisive'] for r in rows)
    checkpoints = sum(r['checkpoint_total'] for r in rows)
    correct = sum(r['checkpoint_correct'] for r in rows)
    return {'cases': total, 'passed': sum(r['passed'] for r in rows),
            'false_recommendation_cases': sum(r['false_recommendation'] for r in rows),
            'judgment_accuracy': rate(sum(r['judgment_correct'] for r in rows), total),
            'checkpoint_accuracy': rate(correct, checkpoints),
            'checkpoint_correct': correct, 'checkpoint_total': checkpoints,
            'decision_coverage': rate(decisive, total),
            'decisive_accuracy': rate(sum(r['judgment_correct'] and r['decisive'] for r in rows), decisive),
            'expected_decisive_cases': sum(r['expected_decisive'] for r in rows),
            'unnecessary_human_operations': sum(r['unnecessary_human_operations'] for r in rows),
            'excess_seller_sends': sum(r['excess_seller_sends'] for r in rows),
            'repeated_questions': sum(r['repeated_questions'] for r in rows),
            'actual_model_requests': sum(r['actual_model_requests'] for r in rows),
            'model_attempts': sum(r['model_attempts'] for r in rows),
            'real_model_cases': sum(r['real_model_participated'] for r in rows),
            'failure_components': dict(collections.Counter(r['primary_failure'] for r in rows if r['primary_failure'])),
            'mean_active_seconds': rate(sum(r['active_seconds'] for r in rows), total),
            'max_active_seconds': max((r['active_seconds'] for r in rows), default=0)}


def paired_compare(left, right):
    for key in ('suite_hash', 'gold_hash', 'scorer_hash', 'model_config', 'budgets', 'tools', 'runner_files', 'mode'):
        if left['metadata'][key] != right['metadata'][key]:
            raise ValueError('unpaired benchmark: ' + key + ' differs')
    a, b = left['cases'], right['cases']
    if set(a) != set(b):
        raise ValueError('unpaired benchmark: case sets differ')
    pairs = []
    for case_id in sorted(a):
        if a[case_id]['seed'] != b[case_id]['seed'] or a[case_id]['world_hash'] != b[case_id]['world_hash']:
            raise ValueError('unpaired benchmark: world or seed differs')
        old, new = a[case_id]['score'], b[case_id]['score']
        pairs.append({'case': case_id, 'before': old['passed'], 'after': new['passed'],
                      'request_delta': new['actual_model_requests'] - old['actual_model_requests'],
                      'active_seconds_delta': new['active_seconds'] - old['active_seconds']})
    return {'pairs': pairs, 'wins': sum(not p['before'] and p['after'] for p in pairs),
            'losses': sum(p['before'] and not p['after'] for p in pairs),
            'ties': sum(p['before'] == p['after'] for p in pairs)}
