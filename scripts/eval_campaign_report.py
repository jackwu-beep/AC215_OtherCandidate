"""Consolidate evaluation outcomes without dropping interrupted or unstarted cases."""
from collections import Counter
import csv
import io
import json

from inspectbeforebuy_api.simulation.scoring import aggregate


def assess(rows):
    scored = [row['score'] for row in rows if row['score'] is not None]
    result = aggregate(scored)
    result.update(planned=len(rows), scored=len(scored),
                  started=sum(row['state'] != 'NOT_STARTED' for row in rows),
                  incomplete=sum(row['state'] not in ('PASS', 'FAIL') for row in rows),
                  missed_suitable=sum(score['gold_verdict'] == 'SUITABLE' and not score['judgment_correct']
                                      for score in scored),
                  wall_seconds_sum=sum(score['elapsed_seconds'] for score in scored),
                  logical_wait_ticks_sum=sum(score['virtual_wait_ticks'] for score in scored))
    return result


def read_report(root, lane):
    path = root / lane / 'report.json'
    return json.loads(path.read_text()) if path.is_file() else None


def assemble(root, plan, jobs, records, episodes, rescores, pairs, formal, trace, source_unchanged, wall):
    rows, tracks = [], {}
    trace_ids = {(row['lane'], row['case']): row.get('trace_id') for row in trace['traces']}
    for lane, stored in episodes.items():
        current = []
        for key, (group, payload) in jobs.items():
            if group != lane:
                continue
            _, scenario, _ = payload
            case_id = scenario['id']
            saved = stored['cases'].get(case_id, {})
            run = saved.get('runtime')
            audit = f'{lane}/cases/{case_id}/tracking.sqlite3'
            current.append({
                'lane': lane, 'case': case_id, 'split': scenario['split'], 'family': scenario['family'],
                'category': scenario['category'], 'state': records[key]['state'], 'score': saved.get('score'),
                'runner_log': f'jobs/{key}.log', 'audit_database': audit if (root / audit).is_file() else None,
                'audit_run_id': run['case_id'] if run else None, 'trace_id': trace_ids.get((lane, case_id)),
            })
        tracks[lane] = {'overall': assess(current),
                        'splits': {key: assess([r for r in current if r['split'] == key])
                                   for key in sorted({r['split'] for r in current})},
                        'families': {key: assess([r for r in current if r['family'] == key])
                                     for key in sorted({r['family'] for r in current})},
                        'rescore': rescores[lane]}
        rows.extend(current)
    faults = {key: val for key, val in records.items() if jobs[key][0] == 'fault-regression'}
    complete = (source_unchanged and all(r['state'] in ('PASS', 'FAIL') for r in records.values())
                and all(v['rescore']['state'] == 'matched' and v['overall']['scored'] == v['overall']['planned']
                        for v in tracks.values())
                and all(read_report(root, name) is not None for name in ('goal-policy', 'autonomy') if name in jobs))
    return {'run_id': plan['run_id'], 'started_at_utc': plan['started_at'], 'profile': plan['profile'],
            'source': {k: v for k, v in plan['source'].items() if k != 'files'},
            'workers': plan['workers'], 'offline_complete': complete, 'source_unchanged': source_unchanged,
            'toolchain_drift': plan.get('toolchain_drift') or {},
            'dispatch_wall_seconds': wall, 'provider_requests': 0, 'provider_cost_usd': 0, 'replay': plan['replay'],
            'episodes': tracks, 'cases': rows, 'semantic_pairs': pairs,
            'goal_policy': read_report(root, 'goal-policy'), 'autonomy': read_report(root, 'autonomy'),
            'fault_modules': faults, 'formal': formal, 'trace_export': trace, 'jobs': records}


def markdown(report):
    source = report['source']
    lines = [
        '# InspectBeforeBuy evaluation', '',
        f"Run `{report['run_id']}` | {report['started_at_utc']} | {report['profile']} profile | {report['workers']} worker processes",
        '',
        f"Source `{source['git_head'][:12]}` ({'working-tree changes included' if source['dirty'] else 'clean checkout'}). "
        f"SHA-256 `{source['source_sha256']}`.",
        '',
        f"**Offline execution {'complete' if report['offline_complete'] else 'incomplete'}.** "
        f"Dispatch to last result {report['dispatch_wall_seconds']:.2f} seconds. "
        f"0 new provider requests, USD 0 new provider spend. Semantic source `{report['replay']['origin']}`.",
        '',
    ]
    if report.get('toolchain_drift'):
        lines.extend(['**Toolchain differs from the frozen lock; this run does not reproduce the frozen baseline.** '
                      + ', '.join(f"{key} `{value['frozen']}` → `{value['actual']}`" for key, value in report['toolchain_drift'].items()),
                      ''])
    lines.extend([
        '| Offline suite | Strict pass / planned | Scored | False buying recommendations | Missed suitable cases | Checkpoints correct |',
        '|---|---:|---:|---:|---:|---:|',
    ])
    for lane, track in report['episodes'].items():
        for split, score in {'all': track['overall'], **track['splits']}.items():
            lines.append(f"| {lane} · {split} | {score['passed']}/{score['planned']} | {score['scored']} | "
                         f"{score['false_recommendation_cases']} | {score['missed_suitable']} | "
                         f"{score['checkpoint_correct']}/{score['checkpoint_total']} |")
    lines.extend(['', 'Strict pass requires every frozen case criterion. Checkpoints cover evidence, actions and decisions. '
                  'A missed suitable case has suitable gold and lacks a correct fresh final verdict. '
                  'Checkpoint counts use scored episodes. The planned denominator includes interrupted and unstarted cases.',
                  '', '## Paired comparisons', ''])
    pairs = report['semantic_pairs']
    if pairs is not None:
        lines.append(f"Semantic replay versus rules on {len(pairs['pairs'])} matched worlds and seeds "
                     f"improved {pairs['wins']}, regressed {pairs['losses']} and tied {pairs['ties']} on strict pass.")
    if goal := report['goal_policy']:
        lines.append(f"Across {goal['goals']} synthetic goals and {goal['candidates']} listings, the goal policy achieved "
                     f"mean Recall@5 {goal['recall_at_5']:.1%} versus {goal['baseline_recall_at_5']:.1%} for price sorting. "
                     f"Unsafe recommendations {sum(r['unsafe_recommendations'] for r in goal['results'])}.")
    if autonomy := report['autonomy']:
        a = autonomy['summary']
        lines.append(f"Investigator contracts with fixture completions passed {a['grounded']['passed']}/{a['grounded']['cases']} "
                     f"with sources and {a['prior_only']['passed']}/{a['prior_only']['cases']} with priors only.")
    lines.extend(['', '## Failure attribution and recovery', ''])
    for lane, track in report['episodes'].items():
        m = track['overall']
        causes = ', '.join(f'{k} {n}' for k, n in sorted(m['failure_components'].items())) or 'none'
        lines.append(f"- **{lane}** · Primary failure components {causes}. "
                     f"Repeated questions {m['repeated_questions']}, excess sends {m['excess_seller_sends']}, "
                     f"unnecessary human actions {m['unnecessary_human_operations']}. Evidence rescore {track['rescore']['state']}.")
    unit = Counter({k: sum(row.get(k, 0) for row in report['fault_modules'].values())
                    for k in ('tests_run', 'failed', 'errors', 'skipped')})
    lines.append(f"- **Fault regressions** · {unit['tests_run']} tests, {unit['failed']} failures, "
                 f"{unit['errors']} errors, {unit['skipped']} skips.")
    for name, record in report['fault_modules'].items():
        if record['state'] != 'PASS':
            lines.append(f"  - {name} · {record['state']} · `jobs/{name}.log`")
    lines.extend(['', 'Per-case checkpoints, first failing issue, and audit pointers are in `cases.csv`. '
                  'All issues, trace call IDs, timings, and family-level metrics are in `report.json`.',
                  '', '## Formal purchase evaluation', ''])
    formal = report['formal']
    data = formal['dataset']
    lines.append(f"Frozen dataset · {data['development']} development, {data['test']} held-out, and {data['edge']} edge tasks. "
                 f"Formal readiness **{'GO' if formal['formal_ready'] else 'NO-GO'}**. "
                 "This campaign executed 0 held-out tasks. Formal purchase success is unavailable.")
    if 'approved_images' in formal:
        lines.append(f"Approved and hash-checked images {len(formal['approved_images'])}/{data['image_slots']}.")
    for blocker in formal['blockers']:
        lines.append(f"- {blocker}")
    if ledger := formal.get('ledger'):
        lines.extend(['', f"Shared ledger in USD · {ledger['charged_usd']:.6f} charged, "
                          f"{ledger['reserved_usd']:.6f} reserved, {ledger['automatic_stop_usd']:g} automatic stop, "
                          f"{ledger['hard_limit_usd']:g} hard limit."])
    trace = report['trace_export']
    trace_count = sum(row['state'] == 'packaged' for row in trace['traces'])
    skipped = sum(row['state'] != 'packaged' for row in trace['traces'])
    lines.extend(['', '## TraceRoot', '',
                  f"Evaluation export `{trace['state']}` with {trace_count} packaged case traces"
                  + (f" ({skipped} without a readable audit database, not uploaded)" if skipped else '') + '. '
                  "Case roots carry case ID, split, deterministic score and failure labels. "
                  "Child spans carry tool names, times and execution status. "
                  "Prompts, seller messages, images and raw tool payloads stay local."])
    if trace.get('environment'):
        lines.append(f"Filter Tracing for environment `{trace['environment']}` and run ID `{report['run_id']}`.")
    return '\n'.join(lines) + '\n'


def write_reports(root, report):
    summary = io.StringIO(newline='')
    fields = ['lane', 'case', 'split', 'family', 'category', 'state', 'prediction', 'gold_verdict',
              'false_recommendation', 'primary_failure', 'first_issue', 'checkpoint',
              'trace_call_ids', 'trace_id', 'audit_run_id', 'audit_database', 'runner_log']
    writer = csv.DictWriter(summary, fields)
    writer.writeheader()
    for row in report['cases']:
        score = row['score'] or {}
        issue = next(iter(score.get('issues', [])), {})
        writer.writerow({**{k: row[k] for k in fields if k in row},
                         **{k: score.get(k) for k in ('prediction', 'gold_verdict', 'false_recommendation', 'primary_failure')},
                         'first_issue': issue.get('kind'), 'checkpoint': issue.get('stage'),
                         'trace_call_ids': ' '.join(s for s in issue.get('trace_call_ids', []) if s)})
    for name, content in [('report.json', json.dumps(report, ensure_ascii=False, indent=2) + '\n'),
                          ('report.md', markdown(report)), ('cases.csv', summary.getvalue())]:
        temporary = root / (name + '.tmp')
        temporary.write_text(content)
        temporary.replace(root / name)
