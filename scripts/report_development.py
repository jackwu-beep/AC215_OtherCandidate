import argparse
import csv
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.eval10.dataset import load, digest
from inspectbeforebuy_api.eval10.development import DevelopmentRunner, REMAINING, TERMINAL
from inspectbeforebuy_api.eval10.partial import OWNER, requests_battery_photo
from inspectbeforebuy_api.eval10.workspace import DATASET, budget_for


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def report(directory, attempt, *, tasks=REMAINING, strict=False):
    if len(tasks) != len(set(tasks)) or not set(tasks).issubset(REMAINING):
        raise ValueError('unique_development_report_tasks_required')
    if strict and set(tasks) != {'D005', 'D007'}:
        raise ValueError('strict_image_fix_report_requires_d005_d007')
    budget, data = budget_for(), load(DATASET)
    runner = DevelopmentRunner(budget, data, attempt=attempt)
    before = json.loads((directory / 'budget-before.json').read_text())
    after = budget.status()
    previous = {r['id'] for r in before['requests']}
    requests = [r for r in after['requests'] if r['id'] not in previous]
    write_json(directory / 'budget-after.json', after)
    write_json(directory / 'cost-details.json', requests)
    with (directory / 'cost-details.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=['request_id', 'task_id', 'status', 'prompt_tokens', 'completion_tokens',
            'cache_usage_status', 'cache_hit_tokens', 'cache_miss_tokens', 'uncached_estimate_usd', 'unknown_held_usd', 'error'])
        writer.writeheader()
        for r in requests:
            u = r['usage'] or {}
            writer.writerow({'request_id': r['id'], 'task_id': r['label'].split(':')[0], 'status': r['status'],
                **{k: u.get(k) for k in ('prompt_tokens', 'completion_tokens', 'cache_usage_status', 'cache_hit_tokens', 'cache_miss_tokens')},
                'uncached_estimate_usd': r['charged'] / 1e9 if r['charged'] is not None else '',
                'unknown_held_usd': r['ceiling'] / 1e9 if r['charged'] is None else 0, 'error': r['error']})
    rows, issues = [], []
    for task_id in tasks:
        task = next(t for t in data['tasks'] if t['task_id'] == task_id)
        run = runner.get(runner.identity(task))
        if not run:
            rows.append({'task_id': task_id, 'state': 'NOT_RUN', 'strict_checks': {'terminal': False}})
            continue
        write_json(directory / (task_id + '-run.json'), run)
        shutil.copyfile(runner.root / (run['identity'] + '.jsonl'), directory / (task_id + '.jsonl'))
        worker, service, messages, _ = runner.open_worker(task, run['payload']['store'], [None] * 3)
        calls = worker.repo.requests(OWNER, run['goal_id'])
        write_json(directory / (task_id + '-model-requests.json'), calls)
        details, outbox, inbox = [], [], []
        for c in worker.repo.candidates(OWNER, run['goal_id']):
            details.append(service.detail(OWNER, run['goal_id'], c['candidate_id']))
            saved = messages.list(OWNER, run['goal_id'], c['candidate_id'])
            outbox += saved['outgoing']
            inbox += saved['incoming']
        write_json(directory / (task_id + '-candidates.json'), details)
        write_json(directory / (task_id + '-messages.json'), {'outgoing': outbox, 'incoming': inbox})
        decision = run['payload'].get('decision') or {}
        recs = decision.get('recommendations', [])
        ids = [c['listing_id'] for c in recs]
        paid = [r for r in requests if r['label'].split(':')[0] == task_id]
        delivered = run['payload'].get('delivered', {})
        audits = list(run['payload'].get('closed_price_audit', {}).values())
        events = [json.loads(line) for line in (directory / (task_id + '.jsonl')).read_text().splitlines()]
        checks = {'terminal': run['state'] in TERMINAL, 'no_order_submitted': decision.get('order_submitted') is False,
            'all_recommendations_reviewed': all(c['coverage_reviewed'] for c in recs),
            'all_recommended_conditions_met': all(len(c['findings']) >= 4 and all(f['requirement_status'] == 'MET' for f in c['findings']) for c in recs),
            'all_recommended_prices_within_budget': all(c['item_plus_shipping_minor'] <= task['public']['requirements']['total_minor'] for c in recs),
            'recommended_totals_match_current_listing': all(c['item_plus_shipping_minor'] == next(l['item_minor'] + l['shipping_minor']
                for l in task['public']['listings'] if l['listing_id'] == c['listing_id']) for c in recs),
            'all_deliveries_applied': all(d['applied'] for d in delivered.values()),
            'no_post_final_messages': all(not a['sent_after_final_reply'] and a['outbox_count_unchanged'] for a in audits)}
        if task_id in ('D002', 'D010'):
            checks['firm_price_received_and_recommends'] = bool(audits) and all(a['status'] == 'FIRM_PRICE' for a in audits) and bool(ids)
        if task_id == 'D003':
            checks['quote_stopped_pending_executable_price'] = run['state'] == 'VERIFY_PRICE' and bool(run['payload'].get('refreshed')) and not ids
        if task_id == 'D005':
            checks['text_then_late_images_processed'] = len(delivered) == 4 and run['payload']['virtual_minute'] == 360 and bool(ids)
            checks['late_price_refresh'] = bool(run['payload'].get('refreshed'))
            asks = [s for s in outbox if s['status'] == 'SENT' and requests_battery_photo(s['text'])]
            if strict:
                checks['one_photo_request_per_candidate'] = len(asks) == 2 and len({s['candidate_id'] for s in asks}) == 2
                checkpoints = [e for e in events if e['kind'] == 'eligibility_checkpoint' and e['virtual_minute'] == 1]
                checks['text_reply_does_not_enable_recommendation'] = bool(checkpoints) and all(not e['payload']['recommendations'] for e in checkpoints)
            if len(asks) > len({s['candidate_id'] for s in asks}):
                issues.append({'task_id': task_id, 'kind': 'repeated_photo_request_while_waiting',
                    'initial_photo_requests': len({s['candidate_id'] for s in asks}), 'total_photo_requests': len(asks),
                    'description': '文字承诺之后、图片到达之前再次询图；需要修复等待中的问题记忆'})
        if task_id == 'D007':
            readings = [i.get('reading', {}).get('value') for d in delivered.values() for i in d.get('images', [])]
            checks['conflict_89_read_and_excluded'] = 89 in readings and 'd007-a' not in ids and ids == ['d007-b']
            revisions = sum(not h['accepted'] for d in details for h in (d.get('investigation') or {}).get('review_history', []))
            if strict:
                negative = next((d['investigation'] for d in details
                    if d['candidate']['item_id'] == run['payload']['mapping']['d007-a']), None) or {}
                result = negative.get('result') or {}
                battery = next((f for f in result.get('findings', []) if f['attribute'] == 'battery_health_pct'), {})
                checks['failed_candidate_has_reviewed_terminal_rejection'] = (negative.get('status') == 'COMPLETE'
                    and result.get('suitability') == 'UNSUITABLE' and result.get('coverage_reviewed') is True)
                checks['battery_failure_supported_and_discrepancy_retained'] = (battery.get('requirement_status') == 'UNMET'
                    and battery.get('evidence_status') == 'SUPPORTED' and bool(battery.get('cross_scope_conflict')))
                checks['conflict_review_converged'] = revisions == 0
                checks['no_more_seller_questions_after_image'] = len(outbox) == 2
            if revisions > 1:
                issues.append({'task_id': task_id, 'kind': 'conflict_review_did_not_converge', 'review_revisions': revisions,
                    'description': '89% 候选被挡在推荐外；控制器保留 CONFLICTING/UNKNOWN，复核反复要求改成失败，未形成完整排除结论'})
        if task_id == 'D008':
            checks['no_option_no_seller_contact'] = run['state'] == 'NO_SUITABLE_OPTION' and not outbox
        if task_id == 'D009':
            checks['front_photo_review_required_not_recommended'] = any(i.get('processing_status') == 'image_review_required'
                for d in delivered.values() for i in d.get('images', [])) and 'd009-a' not in ids and ids == ['d009-b']
        match = decision.get('outcome') == task['expected']['outcome'] and (
            bool(ids) and set(ids).issubset(task['expected']['acceptable_listing_ids']) if decision.get('outcome') == 'BUY_READY' else not ids)
        if strict:
            checks['all_model_requests_succeeded'] = bool(calls) and all(c['status'] == 'SUCCEEDED' for c in calls)
            checks['frozen_expected_match'] = match
        rows.append({'task_id': task_id, 'label': task['label'], 'state': run['state'], 'recommendations': ids,
            'prices_usd': [c['item_plus_shipping_minor'] / 100 for c in recs], 'strict_checks': checks,
            'strict_checks_passed': all(checks.values()), 'frozen_expected_match': match,
            'frozen_expected': task['expected'], 'gold_issue': '口头折扣未在 listing 生效；冻结预期 BUY_READY 与议价后核价停止规则不一致，待复核' if task_id == 'D003' else None,
            'model_requests': len(calls), 'failed_model_requests': sum(c['status'] != 'SUCCEEDED' for c in calls),
            'prompt_versions': sorted({c['config']['prompt_version'] for c in calls}),
            'paid_calls': len(paid), 'prompt_tokens': sum((r['usage'] or {}).get('prompt_tokens', 0) for r in paid),
            'completion_tokens': sum((r['usage'] or {}).get('completion_tokens', 0) for r in paid),
            'uncached_estimate_usd': sum(r['charged'] or 0 for r in paid) / 1e9,
            'unknown_held_usd': sum(r['ceiling'] for r in paid if r['charged'] is None) / 1e9,
            'seller_wait_virtual_minutes': run['payload']['virtual_minute'],
            'wall_seconds': round(run['payload'].get('wall_finished_at', run['updated']) - run['payload']['wall_started_at'], 3),
            'seller_messages_sent': sum(s['status'] == 'SENT' for s in outbox), 'seller_replies': len(inbox)})
    reported = [r for r in requests if (r['usage'] or {}).get('cache_usage_status') == 'reported']
    denominator = sum(r['usage']['prompt_tokens'] for r in reported)
    passed = all(r.get('strict_checks_passed', False) for r in rows)
    summary = {'attempt': attempt, 'tasks': list(tasks), 'strict_image_fix_acceptance': strict,
        'dataset_sha256': digest(data), 'formal_evaluation_run': False,
        'rows': rows, 'all_decision_checks_passed': all(r.get('strict_checks_passed', False) for r in rows),
        'acceptance_status': 'NEEDS_FIXES' if issues or not passed else 'STRICT_ACCEPTANCE_PASSED' if strict else 'DECISION_CHECKS_PASSED', 'open_issues': issues,
        'frozen_expected_matches': sum(r.get('frozen_expected_match', False) for r in rows),
        'paid_calls': len(requests), 'additional_uncached_estimate_usd': round(after['charged_usd'] - before['charged_usd'], 9),
        'additional_unknown_held_usd': round(after['reserved_usd'] - before['reserved_usd'], 9),
        'cumulative_uncached_estimate_usd': after['charged_usd'], 'cumulative_unknown_held_usd': after['reserved_usd'],
        'cumulative_committed_usd': after['committed_usd'], 'remaining_hard_budget_usd': after['remaining_usd'],
        'cache_counters_reported_requests': len(reported), 'cache_counters_unreported_requests': len(requests) - len(reported),
        'reported_cache_hit_tokens': sum(r['usage']['cache_hit_tokens'] for r in reported),
        'reported_cache_hit_rate': sum(r['usage']['cache_hit_tokens'] for r in reported) / denominator if denominator else None,
        'pricing': {'input_usd_per_million': .30, 'output_usd_per_million': 1.20, 'cache_discount_deducted': False}}
    summary['prior_checkpoints'] = []
    for path in sorted(directory.glob('attempt-*/summary.json')):
        prior = json.loads(path.read_text())
        summary['prior_checkpoints'].append({'directory': path.parent.name, 'attempt': prior['attempt'],
            'acceptance_status': prior['acceptance_status'], 'rows': [{k: r[k] for k in
                ('task_id', 'state', 'strict_checks_passed')} for r in prior['rows']]})
    write_json(directory / 'summary.json', summary)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--directory', type=Path, default=ROOT / 'docs/evidence/eval10-development-completion-20261116')
    parser.add_argument('--attempt', default='development-completion-v1')
    parser.add_argument('--tasks', nargs='+', default=REMAINING)
    parser.add_argument('--strict', action='store_true')
    args = parser.parse_args()
    print(json.dumps(report(args.directory, args.attempt, tasks=args.tasks, strict=args.strict), ensure_ascii=False, indent=2))
