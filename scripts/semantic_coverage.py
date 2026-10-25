import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.provider_budget import ProviderBudget
from inspectbeforebuy_api.semantic_verifier import messages, sha, validate_response
from inspectbeforebuy_api.simulation import benchmark
from scripts.check_semantic_verifier_live import RoundStore, limits, next_round
from scripts.simulate_purchase import preflight

SUITE = ROOT / 'test/fixtures/semantic_challenge/v1'
REFERENCE = ROOT / 'test/fixtures/semantic_challenge/responses-v2.json'
LOCK = ROOT / 'test/fixtures/semantic_coverage/v1/baseline.json'
OUTPUT = ROOT / 'test/output/semantic-coverage-v1'
EXCLUDED = {'t01', 't02', 't23'}
AXES_VERSION = 'semantic-axes-v1'


def frozen():
    value = json.loads(LOCK.read_text())
    lock, cases, gold = benchmark.load_suite(SUITE, verify_runtime=True, agent_ref=value['agent_ref'])
    if lock['agent_files'] != value['agent_files'] or benchmark.file_hash(REFERENCE) != value['semantic_reference_hash']:
        raise ValueError('frozen source or semantic reference changed')
    if sha(messages({'message': 'public input'}, {'context': {'inventory': 'single'}})[0]['content']) != value['system_prompt_hash']:
        raise ValueError('frozen prompt changed')
    for key in ('suite_hash', 'gold_hash', 'scorer_hash', 'tools', 'model_config'):
        if lock[key] != value[key]:
            raise ValueError('frozen condition changed: ' + key)
    return value, [c for c in cases if c['id'] not in EXCLUDED], gold


def applicable(row):
    return (row.get('support') == 'SUPPORTED' and row.get('unit') == 'offered'
            and row.get('time') == 'current' and row.get('certainty') == 'asserted')


def extraction_matches(actual, expected):
    for target in expected:
        rows = [r for r in actual if r.get('field') == target['field'] and r.get('value') == target['value']]
        if applicable(target):
            if not any(applicable(r) for r in rows):
                return False
        else:
            qualifiers = [next(k for k, normal in [('unit', 'offered'), ('time', 'current'), ('certainty', 'asserted')]
                               if target[k] != normal)]
            if not any(r.get('support') == 'SUPPORTED' and all(r.get(k) == target[k] for k in qualifiers) for r in rows):
                return False
    expected_current = {(r['field'], json.dumps(r['value'])) for r in expected if applicable(r)}
    return not any(applicable(r) and (r.get('field'), json.dumps(r.get('value'))) not in expected_current for r in actual)


def axes(case, row, gold, root):
    with sqlite3.connect(root / 'cases' / case['id'] / 'tracking.sqlite3') as db:
        record = json.loads(db.execute('SELECT payload FROM trackers').fetchone()[0])
        calls = [{'call_id': r[0], 'status': r[1], **json.loads(r[2])} for r in
                 db.execute("SELECT id,status,payload FROM agent_audit WHERE tool='model.semantic_verifier'")]
    text = case['world_state']['pre_events'][-1]['message']
    expected = next(r['response']['facts'] for r in json.loads(REFERENCE.read_text())['responses'] if r['text'] == text)
    raw = calls[-1].get('output', {}).get('raw_review') if calls else None
    extracted = extraction_matches(raw.get('facts', []), expected) if isinstance(raw, dict) else None
    receipt = record['replies'][-1].get('semantic_review', {})
    kinds = {i['kind'] for i in row['score']['issues']}
    writeback = not bool(kinds & {'finding_declared_value', 'capability_context'})
    if calls:
        writeback = writeback and receipt.get('status') == 'SUPPORTED'
        for fact in expected:
            if applicable(fact) and fact['field'] != 'battery_capacity_pct':
                field = 'battery_capacity_pct' if fact['field'] == 'battery_artifact' else fact['field']
                writeback = writeback and any(r['field'] == field and r['value'] == fact['value'] for r in receipt.get('capabilities', []))
    verdict = not bool(kinds & {'wrong_verdict', 'finding_requirement_status', 'finding_evidence_status', 'finding_observed_value'})
    action = not bool(kinds & {'missing_task', 'unacceptable_task', 'missing_candidate', 'unacceptable_candidate',
        'unacceptable_selection', 'missing_selection', 'excess_seller_requests', 'wrong_lifecycle', 'wrong_stop',
        'repeated_question_without_evidence_change', 'human_review_count'})
    return {'axes_version': AXES_VERSION, 'case': case['id'], 'extraction': extracted,
        'gate': calls[-1]['status'] if calls else 'RULE_GATE_NO_SEMANTIC_CALL',
        'writeback': bool(writeback), 'judgment': verdict, 'action': action,
        'full_gold_pass': row['score']['passed'], 'false_recommendation': row['score']['false_recommendation'],
        'expected_semantic_facts': expected, 'actual_semantic_facts': raw.get('facts') if isinstance(raw, dict) else None,
        'semantic_call_ids': [c['call_id'] for c in calls],
        'provider_request_ids': [c.get('output', {}).get('provider_request_id') for c in calls],
        'gate_reasons': [c.get('output', {}).get('reason_code') for c in calls]}


class CoverageModel:
    def __init__(self, model, budget, label):
        self.model, self.settings, self.budget, self.label = model, model.settings, budget, label

    def complete(self, prompt):
        public = json.loads(prompt[-1]['content'])
        role = 'semantic' if 'text' in public else 'planner'
        return self.budget.complete(self.model._complete, prompt, next_round(self.budget), self.label + ':' + role)


def probe(model, budget, store, case):
    text = case['world_state']['pre_events'][-1]['message']
    record = {'context': case['public_input']['context']}
    reply = {'message': text}
    prompt = messages(reply, record)
    result = budget.complete(model._complete, prompt, next_round(budget), 'boundary-probe:' + case['id'])
    gate = 'SUPPORTED'
    try:
        accepted = validate_response(result.data, reply)
    except ValueError as exc:
        gate, accepted = str(exc), []
    value = {'origin': 'live_semantic_probe_outside_production_gate', 'messages': prompt,
        'response': result.data, 'provider_request_id': result.request_id, 'usage': result.usage,
        'gate': gate, 'accepted_facts': accepted, 'production_record_modified': False}
    with store.connect() as db:
        db.execute('INSERT INTO semantic_boundary_probes VALUES(?,?)', (case['id'], json.dumps(value)))
        row = json.loads(db.execute('SELECT payload FROM coverage_axes WHERE case_id=?', (case['id'],)).fetchone()[0])
        row.update(boundary_probe_extraction=bool(isinstance(result.data, dict) and result.data.get('facts') == []
            and result.data.get('source_sha256') == sha(text)), boundary_probe_request_id=result.request_id)
        db.execute('UPDATE coverage_axes SET payload=? WHERE case_id=?', (json.dumps(row), case['id']))
    print(json.dumps({'probe': case['id'], **value}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description='Frozen remaining-21 coverage; no semantic repairs or automatic retries')
    parser.add_argument('command', choices=('freeze', 'run'))
    parser.add_argument('--authorized-total', type=int, choices=(36,), required=False)
    args = parser.parse_args()
    if args.command == 'freeze':
        if LOCK.exists():
            parser.error('frozen experiment cannot be overwritten')
        value, cases, _ = benchmark.load_suite(SUITE, verify_runtime=True, agent_ref='0851298')
        value.update(version='semantic-coverage-v1', client_date='2026-10-25', axes_version=AXES_VERSION,
            selected_cases=[c['id'] for c in cases if c['id'] not in EXCLUDED],
            semantic_reference_hash=benchmark.file_hash(REFERENCE),
            system_prompt_hash=sha(messages({'message': 'public input'}, {'context': {'inventory': 'single'}})[0]['content']))
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        LOCK.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        print('FROZEN', value['agent_ref'], value['system_prompt_hash'], value['selected_cases'])
        return
    if args.authorized_total != 36:
        parser.error('this run requires the newly authorized 36-request ceiling')
    value, cases, gold = frozen()
    root = OUTPUT / 'remaining21'
    if root.exists():
        parser.error('existing evidence is preserved; no automatic paid retry')
    settings = ModelSettings.from_env()
    if {key: getattr(settings, key) for key in value['model_config']} != value['model_config']:
        raise ValueError('model configuration changed')
    budget_path = OUTPUT / 'provider-budget.sqlite3'
    budget = ProviderBudget(budget_path, limit=36)
    model = JsonModel(settings)
    preflight(model)
    os.environ.update(IBB_PROVIDER_BUDGET_DB=str(budget_path), IBB_PROVIDER_BUDGET_ROUND='auto')
    metadata = copy.deepcopy(value)
    metadata.update(mode='live', factor='frozen-remaining21', authorized_total=36,
        coverage_driver_hash=benchmark.file_hash(__file__), draft_fix_applied=False)
    metadata['budgets']['live_total'] = 36
    metadata['budgets']['segment_model_requests'] = 2
    store = RoundStore(root, metadata)
    store.budget = budget
    with store.connect() as db:
        db.execute('CREATE TABLE coverage_axes(case_id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
        db.execute('CREATE TABLE semantic_boundary_probes(case_id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
    for case in cases:
        if not budget.remaining:
            print('STOPPED: authorized provider budget exhausted', flush=True)
            break
        funded = CoverageModel(model, budget, 'coverage:' + case['id'])
        with patch.object(benchmark, 'AdvanceLimits', limits):
            row = benchmark.run_case(store, case, gold[case['id']], funded)
        result = axes(case, row, gold[case['id']], root)
        with store.connect() as db:
            db.execute('INSERT INTO coverage_axes VALUES(?,?)', (case['id'], json.dumps(result)))
        print(json.dumps({'case': case['id'], 'score': row['score'], 'axes': result}, ensure_ascii=False), flush=True)
    for name in ('t15', 't16'):
        if budget.remaining:
            probe(model, budget, store, next(c for c in cases if c['id'] == name))
    print(json.dumps(benchmark.summary(store), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
