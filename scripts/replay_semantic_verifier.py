import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

ROOT = Path(os.getenv('IBB_ACCEPTANCE_PROJECT') or Path(__file__).resolve().parents[1]).resolve()
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.agent.service import PurchaseExecutor
from inspectbeforebuy_api.llm import Completion, JsonModel, ModelError, ModelSettings
from inspectbeforebuy_api.simulation import benchmark
from scripts.benchmark_purchase import open_run, rescore

FIXTURES = Path(os.getenv('IBB_SEMANTIC_FIXTURES') or ROOT / 'test/fixtures/semantic_challenge/responses-v2.json')
SUITE = ROOT / 'test/fixtures/semantic_challenge/v1'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def receipts(phase):
    if phase in ('coverage', 'repaired'):
        result = receipts('final')
        paths = sorted((ROOT / 'test/output/semantic-coverage-v1/remaining21/cases').glob('*/tracking.sqlite3'))
        if phase == 'repaired':
            paths += [ROOT / 'test/output/semantic-five-repair-v1' / ('live-' + name) / 'cases' / name / 'tracking.sqlite3'
                      for name in ('t13', 't14')]
        for path in paths:
            with sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True) as db:
                for call, payload in db.execute("SELECT id,payload FROM agent_audit WHERE tool='model.semantic_verifier'"):
                    data = json.loads(payload)
                    output = data['output']
                    raw = output['raw_review']
                    text = json.loads(data['messages'][-1]['content'])['text']
                    result[raw['source_sha256']] = {'text': text, 'response': raw,
                        'origin': 'received_provider_response', 'source_database': str(path.relative_to(ROOT)),
                        'source_call_id': call, 'source_payload_sha256': digest(data),
                        'original_request_id': output['provider_request_id']}
        return result
    result = {}
    cases = ('t01', 't02', 't23') if phase in ('initial', 'final') else ('t23',)
    folder = 'candidate' if phase == 'initial' else 'candidate-repair-t23'
    for name in cases:
        path = ROOT / 'test/output/semantic-verifier-v1/live' / folder / 'cases' / name / 'tracking.sqlite3'
        if phase == 'final':
            path = ROOT / 'test/output/semantic-verifier-v2/live/final-contract/cases' / name / 'tracking.sqlite3'
        with sqlite3.connect(path) as db:
            for call, payload in db.execute("SELECT id,payload FROM agent_audit WHERE tool='model.semantic_verifier'"):
                data = json.loads(payload)
                output = data['output']
                raw = output['raw_review']
                text = json.loads(data['messages'][-1]['content'])['text']
                result[raw['source_sha256']] = {'text': text, 'response': raw, 'origin': 'received_provider_response',
                    'source_database': str(path.relative_to(ROOT)), 'source_call_id': call,
                    'source_payload_sha256': digest(data), 'original_request_id': output['provider_request_id']}
    return result


class ReplayModel:
    def __init__(self, rows, contract):
        self.settings = ModelSettings('deepseek', 'https://replay.invalid', 'offline-response-replay', 'fixture')
        self.rows, self.contract, self.used = rows, contract, []

    def complete(self, messages):
        public = json.loads(messages[-1]['content'])
        if set(public) != {'schema_version', 'source_sha256', 'text', 'thread'}:
            raise ModelError('replay_semantic_messages_only')
        row = self.rows.get(public['source_sha256'])
        if row is None or row['text'] != public['text']:
            raise ModelError('replay_source_missing')
        data = copy.deepcopy(row['response'])
        if self.contract == 'v1':
            data['schema_version'] = 'semantic-verifier-v1'
            for fact in data['facts']:
                fact.pop('support', None)
                if fact['unit'] == 'example':
                    fact['unit'] = 'other'
        self.used.append({'source_sha256': public['source_sha256'], **{k: v for k, v in row.items() if k not in ('text', 'response')}})
        return Completion(data, 'replay', 'offline-response-replay', {},
                          'replay:' + row.get('original_request_id', public['source_sha256']))


class ReplayStore(benchmark.BenchmarkStore):
    def reserve(self, case_id, round_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            count = db.execute('SELECT COUNT(*) FROM calls').fetchone()[0]
            case = db.execute('SELECT COUNT(*) FROM calls WHERE case_id=?', (case_id,)).fetchone()[0]
            if count >= self.metadata['completion_replay_limit'] or case >= self.metadata['budgets']['case_model_requests']:
                raise ModelError('benchmark_replay_budget_exhausted')
            cursor = db.execute('INSERT INTO calls(case_id,round_id,payload) VALUES(?,?,?)',
                (case_id, count // 3 + 1, json.dumps({'status': 'STARTED', 'origin': 'offline_replay'})))
            return cursor.lastrowid


def rule_choose(executor, job, record, options):
    with patch.object(executor.model, 'settings', ModelSettings()):
        return ORIGINAL_CHOOSE(executor, job, record, options)


ORIGINAL_CHOOSE = PurchaseExecutor.choose


def breakdown(store, gold):
    rows = []
    for name, episode in store.read()['cases'].items():
        with store.connect() as db:
            snapshots = [json.loads(r[0]) for r in db.execute('SELECT payload FROM snapshots WHERE case_id=? ORDER BY seq', (name,))]
        stages = {r['stage']: r for r in snapshots}
        fields = all(stages.get(stage, {}).get('context', {}).get(k) == value
                     for stage, target in gold[name]['checkpoints'].items() for k, value in target.get('context', {}).items())
        fields = fields and all(stages.get(stage, {}).get('findings', {}).get(field, {}).get(k) == value
            for stage, target in gold[name]['checkpoints'].items() for field, expected in target['fields'].items()
            for k, value in expected.items())
        actions = not any(i['kind'] in ('missing_task', 'unacceptable_task', 'missing_candidate', 'unacceptable_candidate',
            'unacceptable_selection', 'missing_selection', 'excess_seller_requests', 'wrong_lifecycle', 'wrong_stop')
            for i in episode['score']['issues'])
        rows.append({'case': name, 'facts_and_context': fields, 'reasonable_actions': actions,
                     'false_recommendation': episode['score']['false_recommendation'], 'full_pass': episode['score']['passed']})
    count = len(store.calls())
    live = store.metadata.get('mode') == 'live'
    return {'cases': rows, 'facts_and_context': sum(r['facts_and_context'] for r in rows),
            'reasonable_actions': sum(r['reasonable_actions'] for r in rows),
            'false_recommendations': sum(r['false_recommendation'] for r in rows),
            'full_pass': sum(r['full_pass'] for r in rows), 'provider_requests': count if live else 0,
            'completion_replays': 0 if live else count}


def main():
    parser = argparse.ArgumentParser(description='Offline rules and explicitly labelled semantic response replay; never calls providers')
    parser.add_argument('--mode', choices=('rules', 'contract-v1', 'contract-v2', 'received-initial', 'received-repair', 'received-final', 'received-coverage', 'received-repaired'), required=True)
    parser.add_argument('--cases', nargs='+')
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--agent-ref', required=True)
    args = parser.parse_args()
    if args.root.exists():
        parser.error('existing evidence is preserved')
    lock, cases, gold = benchmark.load_suite(SUITE, verify_runtime=True, agent_ref=args.agent_ref)
    model = None
    provenance = {'origin': 'pure_rules'}
    if args.mode.startswith('contract-'):
        fixture = json.loads(FIXTURES.read_text())
        rows = {hashlib.sha256(r['text'].encode()).hexdigest(): r for r in fixture['responses']}
        model = ReplayModel(rows, args.mode.removeprefix('contract-'))
        provenance = {'origin': 'hand_authored_contract_fixture', 'fixture_sha256': benchmark.file_hash(FIXTURES)}
    elif args.mode.startswith('received-'):
        rows = receipts(args.mode.removeprefix('received-'))
        if args.mode not in ('received-coverage', 'received-repaired'):
            cases = [c for c in cases if any(e['message'] == r['text'] for e in c['world_state']['pre_events'] for r in rows.values())]
        model = ReplayModel(rows, 'original')
        provenance = {'origin': 'received_provider_response', 'receipts': [{k: v for k, v in r.items() if k not in ('text', 'response')} for r in rows.values()]}
    metadata = copy.deepcopy(lock)
    if args.cases:
        if set(args.cases) - {c['id'] for c in cases}:
            parser.error('unknown or unavailable case')
        cases = [c for c in cases if c['id'] in args.cases]
    metadata.update(mode='offline', factor='semantic-contract-v2', semantic_execution=args.mode,
        replay_provenance=provenance, provider_requests=0, completion_replay_limit=24)
    metadata['runner_files']['scripts/replay_semantic_verifier.py'] = benchmark.file_hash(__file__)
    store = ReplayStore(args.root, metadata)
    with patch.object(JsonModel, '_complete', side_effect=AssertionError('provider_calls_forbidden_in_replay')):
        with patch.object(PurchaseExecutor, 'choose', rule_choose):
            for case in cases:
                if args.mode == 'rules':
                    with patch.object(PurchaseExecutor, 'verify_seller_semantics',
                            lambda executor, job, record: {'verified': [], 'unavailable': [], 'covered': [r['reply_id'] for r in record['replies']]}):
                        row = benchmark.run_case(store, case, gold[case['id']])
                else:
                    row = benchmark.run_case(store, case, gold[case['id']], model)
                print(json.dumps({'case': case['id'], 'mode': args.mode, 'passed': row['score']['passed'],
                                  'issues': row['score']['issues']}, ensure_ascii=False), flush=True)
        rescore(store, gold)
    print(json.dumps(breakdown(store, gold), ensure_ascii=False, indent=2))
    print('ORIGINAL TRACE RESCORE MATCHES; PROVIDER REQUESTS = 0')


if __name__ == '__main__':
    main()
