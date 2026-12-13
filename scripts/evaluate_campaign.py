"""Run InspectBeforeBuy's offline evaluations and prepare the formal go/no-go report."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/api/src')]

import httpx
from inspectbeforebuy_api.config_env import read_env_file
from inspectbeforebuy_api.eval10 import dataset
from inspectbeforebuy_api.eval10.workspace import DATASET, budget_for, readiness, results
from inspectbeforebuy_api.llm import JsonModel
from inspectbeforebuy_api.simulation import benchmark
from inspectbeforebuy_api.simulation.scoring import paired_compare
from inspectbeforebuy_api.agent.service import PurchaseExecutor
from inspectbeforebuy_api.traceroot_monitor import send
from scripts import benchmark_autonomy, check_goal_benchmark
from scripts.benchmark_purchase import rescore
from scripts.eval_campaign_report import assemble, write_reports
from scripts.eval_campaign_traces import ENVIRONMENT, SKIPPED_STATES, build_packet
from scripts.replay_semantic_verifier import FIXTURES, SUITE, ReplayModel, ReplayStore, receipts, rule_choose

EPISODE_LANES = ('purchase', 'semantic-rules', 'semantic-replay')
FAULT_MODULES = (
    'test_goal_recovery', 'test_goal_delivery_faults', 'test_goal_provider_backoff',
    'test_goal_daily_resume', 'test_goal_negotiation', 'test_goal_memory_five',
    'test_goal_checkout', 'test_goal_supervision', 'test_goal_freshness',
)
SMOKE_CASES = {'purchase': {'s03', 's04', 's13', 's23'},
               'semantic': {'t01', 't05', 't13', 't23'}}
SMOKE_FAULTS = ('test_goal_recovery', 'test_goal_delivery_faults')
VERSION = 1


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def write_json(path, value):
    write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode())


def write_bytes(path, content):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_bytes(content)
    temporary.replace(path)


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args])


def source_fingerprint():
    paths = git('ls-files', '-z', '--cached', '--others', '--exclude-standard', '--',
                'services/api/src', 'services/api/uv.lock', 'services/api/requirements-google-auth.txt',
                'contracts', 'config', 'scripts', 'test/fixtures', 'test/test_*.py', 'data/eval10/v1',
                'compose.yaml').decode().split('\0')
    files = {name: benchmark.file_hash(ROOT / name) for name in sorted(set(paths) - {''})
             if (ROOT / name).is_file()}
    return {'git_head': git('rev-parse', 'HEAD').decode().strip(),
            'dirty': bool(git('status', '--porcelain', '--untracked-files=normal')),
            'source_sha256': benchmark.digest(files), 'files': files}


MACHINE_BOUND_TOOL_KEYS = ('tesseract_sha256',)  # the installed binary hash never matches on another machine


def toolchain_drift(frozen, actual):
    """Version differences between the frozen lock and this machine, ignoring machine-bound binary hashes."""
    drift = {}
    for key in sorted(set(frozen) | set(actual)):
        if key in MACHINE_BOUND_TOOL_KEYS:
            continue
        if key == 'packages':
            packages = {name: (frozen.get('packages', {}).get(name), actual.get('packages', {}).get(name))
                        for name in set(frozen.get('packages', {})) | set(actual.get('packages', {}))}
            drift.update({'packages.' + name: pair for name, pair in sorted(packages.items()) if pair[0] != pair[1]})
        elif frozen.get(key) != actual.get(key):
            drift[key] = (frozen.get(key), actual.get(key))
    return {key: {'frozen': pair[0], 'actual': pair[1]} for key, pair in drift.items()}


def episode_specs(allow_drift=False):
    actual_tools = benchmark.tools()
    suites, drift = {}, {}
    for name, path in [('purchase', benchmark.SUITE), ('semantic', SUITE)]:
        lock, cases, gold = benchmark.load_suite(path)
        differences = toolchain_drift(lock['tools'], actual_tools)
        if differences and not allow_drift:
            raise ValueError(f'{name}: frozen Python, library, SQLite or Tesseract versions differ: '
                             + ', '.join(f"{k} {v['frozen']}→{v['actual']}" for k, v in differences.items())
                             + ' (pass --allow-toolchain-drift to run anyway and label the report)')
        drift.update({name + '.' + key: value for key, value in differences.items()})
        for filename, digest in (lock['image_files'] | lock['runner_files']).items():
            if benchmark.file_hash(ROOT / filename) != digest:
                raise ValueError(f'{name}: frozen input or runner differs: {filename}')
        suites[name] = lock, cases, gold
    return actual_tools, suites, drift


def replay_inputs(output_root):
    if output_root is not None:
        rows = receipts('repaired', output_root)
        if not rows:
            raise ValueError('no archived provider responses were found')
        provenance = {key: {k: v for k, v in row.items() if k not in ('text', 'response')}
                      for key, row in rows.items()}
        return rows, 'original', {'origin': 'received_provider_response',
                                  'receipt_count': len(rows), 'receipts_sha256': benchmark.digest(provenance)}
    fixture = json.loads(FIXTURES.read_text())
    rows = {hashlib.sha256(row['text'].encode()).hexdigest(): row for row in fixture['responses']}
    return rows, 'v2', {'origin': 'hand_authored_contract_fixture', 'receipt_count': len(rows),
                        'receipts_sha256': benchmark.file_hash(FIXTURES)}


def formal_preflight():
    data = dataset.load(DATASET)
    report = {'dataset': dataset.validate(data), 'run_in_this_campaign': False}
    budget = budget_for()
    if not budget.path.is_file():
        return {**report, 'formal_ready': False, 'blockers': ['Original campaign ledger unavailable']}
    status = budget.status()
    ready = readiness(budget, data)
    selected = {task['task_id'] for task in data['tasks'] if task['split'] == 'test'}
    prior = results(budget)
    return {**report, **ready, 'ledger': {k: v for k, v in status.items() if k != 'requests'},
            'prior_formal_result_rows': sum(r['phase'] == 'formal' and r['task_id'] in selected for r in prior),
            'prior_formal_provider_requests': sum(r['phase'] == 'formal' for r in status['requests']),
            'development_result_rows': sum(r['phase'] in ('screening', 'development_finish', 'development') for r in prior)}


def guarded_model(self, messages):
    if self.settings.provider != 'offline' and not isinstance(self.transport, httpx.MockTransport):
        raise AssertionError('live provider transport is disabled in the offline evaluation')
    return ORIGINAL_COMPLETE(self, messages)


ORIGINAL_COMPLETE = JsonModel._complete


def setup_worker(rows, contract):
    global REPLAY_ROWS, REPLAY_CONTRACT
    REPLAY_ROWS, REPLAY_CONTRACT = rows, contract
    for key in ('IBB_EVAL10_BUDGET_DB', 'IBB_PROVIDER_BUDGET_DB', 'IBB_DATABASE_URL'):
        os.environ.pop(key, None)
    os.environ.update(IBB_ENV_FILE=os.devnull, LLM_PROVIDER='offline', TRACEROOT_API_KEY='',
                      IBB_LOCAL_DEMO='1', PYTHONDONTWRITEBYTECODE='1')


def run_episode(lane, store, case, gold):
    if lane == 'purchase':
        return benchmark.run_case(store, case, gold)
    with patch.object(PurchaseExecutor, 'choose', rule_choose):
        if lane == 'semantic-replay':
            return benchmark.run_case(store, case, gold, ReplayModel(REPLAY_ROWS, REPLAY_CONTRACT))
        with patch.object(PurchaseExecutor, 'verify_seller_semantics',
                          lambda executor, job, record: {'verified': [], 'unavailable': [],
                                                       'covered': [r['reply_id'] for r in record['replies']]}):
            return benchmark.run_case(store, case, gold)


def timed_out(*_):
    raise TimeoutError('evaluation_job_wall_clock_limit')


def execute(root, name, lane, payload, timeout):
    record = root / 'jobs' / (name + '.json')
    started_at = now()
    write_json(record, {'state': 'RUNNING', 'started_at': started_at})
    seconds = time.monotonic()
    signal.signal(signal.SIGALRM, timed_out)
    signal.alarm(timeout)
    details = {}
    try:
        with (root / 'jobs' / (name + '.log')).open('w') as log, redirect_stdout(log), redirect_stderr(log):
            with patch.object(JsonModel, '_complete', guarded_model):
                if lane in EPISODE_LANES:
                    row = run_episode(lane, *payload)
                    passed = row['score']['passed']
                elif lane == 'goal-policy':
                    passed = check_goal_benchmark.run(root / lane) == 0
                elif lane == 'autonomy':
                    summary = benchmark_autonomy.run(root / lane)['summary']
                    grounded = summary['grounded']
                    passed = grounded['passed'] == grounded['cases'] and not grounded['false_recommendations']
                else:
                    suite = unittest.defaultTestLoader.loadTestsFromName('test.' + name)
                    result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
                    details = {'tests_run': result.testsRun, 'failed': len(result.failures),
                               'errors': len(result.errors), 'skipped': len(result.skipped),
                               'unsuccessful_tests': [test.id() for test, _ in result.failures + result.errors]}
                    passed = result.wasSuccessful() and result.testsRun > len(result.skipped)
        state = 'PASS' if passed else 'FAIL'
    except Exception as error:
        import traceback
        with (root / 'jobs' / (name + '.log')).open('a') as log:
            traceback.print_exc(file=log)
        state = 'ERROR'
        details = {'error_type': type(error).__name__}
    finally:
        signal.alarm(0)
    write_json(record, {'state': state, 'started_at': started_at, 'finished_at': now(),
                         'elapsed_seconds': time.monotonic() - seconds, **details})
    return state


def get_record(root, key):
    path = root / 'jobs' / (key + '.json')
    return json.loads(path.read_text()) if path.is_file() else {'state': 'NOT_STARTED'}


@contextmanager
def campaign_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.campaign.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('this campaign is already running') from error
        yield


def initialize_stores(root, plan, suites):
    stores, jobs, golds = {}, {}, {}
    for lane in EPISODE_LANES:
        lock, cases, gold = suites['purchase' if lane == 'purchase' else 'semantic']
        if plan['profile'] == 'smoke':
            selected = SMOKE_CASES['purchase' if lane == 'purchase' else 'semantic']
            cases = [case for case in cases if case['id'] in selected]
            if {case['id'] for case in cases} != selected:
                raise ValueError(f'{lane}: missing frozen smoke cases')
        cls = ReplayStore if lane == 'semantic-replay' else benchmark.BenchmarkStore
        metadata = {**lock, 'mode': 'offline', 'factor': lane, 'agent_ref': plan['source']['git_head'],
                    'source_sha256': plan['source']['source_sha256'], 'run_id': plan['run_id']}
        if lane == 'semantic-replay':
            metadata.update(completion_replay_limit=48, replay_provenance=plan['replay'])
        stores[lane] = cls(root / lane, metadata)
        golds[lane] = gold
        with stores[lane].connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
        for case in cases:
            case_id = case['id']
            jobs[f'{lane}-{case_id}'] = (lane, (stores[lane], case, gold[case_id]))
    if plan['profile'] == 'full':
        for lane in ('goal-policy', 'autonomy'):
            jobs[lane] = (lane, ())
    for name in (SMOKE_FAULTS if plan['profile'] == 'smoke' else FAULT_MODULES):
        jobs[name] = ('fault-regression', ())
    return stores, jobs, golds


def dispatch(root, jobs, workers, rows, contract, publish):
    pending = {}
    for key, job in jobs.items():
        state = get_record(root, key)
        if state['state'] == 'RUNNING':
            write_json(root / 'jobs' / (key + '.json'), {**state, 'state': 'INTERRUPTED'})
        elif state['state'] == 'NOT_STARTED':
            pending[key] = job
    if not pending:
        return
    context = multiprocessing.get_context('spawn')
    with ProcessPoolExecutor(max_workers=workers, mp_context=context, initializer=setup_worker,
                             initargs=(rows, contract)) as pool:
        futures = {pool.submit(execute, root, key, lane, payload, 300 if lane == 'goal-policy' else 90): key
                   for key, (lane, payload) in pending.items()}
        for future in as_completed(futures):
            key = futures[future]
            try:
                state = future.result()
            except Exception as error:
                record = get_record(root, key)
                state = 'INTERRUPTED' if record['state'] == 'RUNNING' else 'NOT_STARTED'
                write_json(root / 'jobs' / (key + '.json'),
                           {**record, 'state': state, 'error_type': type(error).__name__})
            print(f'{key} {state}', flush=True)
            lane, payload = pending[key]
            if lane in EPISODE_LANES and state in ('PASS', 'FAIL'):
                store, scenario, _ = payload
                row = store.read()['cases'][scenario['id']]
                publish(lane, row)


class TraceExport:
    def __init__(self, root, plan, mode, upload):
        self.root, self.plan, self.mode, self.upload = root, plan, mode, upload
        self.sent = {}
        self.pool = ThreadPoolExecutor(max_workers=1) if upload else None
        self.key = (os.getenv('TRACEROOT_API_KEY') or read_env_file(ROOT / '.env.traceroot').get('TRACEROOT_API_KEY')) if upload else None
        self.failure = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.pool:
            self.pool.shutdown()

    def selected(self, row):
        return self.mode == 'all' or (self.mode == 'failures' and not row['score']['passed'])

    def packet(self, rows):
        return build_packet(self.plan['run_id'], self.plan['source']['git_head'], self.root, rows)

    def enqueue(self, lane, row):
        case = (lane, row['id'])
        if self.pool and self.selected(row) and case not in self.sent:
            self.sent[case] = self.pool.submit(self.send_case, lane, row)

    def send_case(self, lane, row):
        if self.failure:
            return self.failure
        packet, index = self.packet([(lane, row)])
        if not packet:
            return index[0]['state']
        key = index[0]['trace_id']
        receipts = self.root / 'trace-receipts'
        receipts.mkdir(exist_ok=True)
        done = receipts / (key + '.json')
        checksum = hashlib.sha256(packet).hexdigest()
        if done.is_file() and json.loads(done.read_text()).get('sha256') == checksum:
            return 'accepted'
        try:
            if not self.key:
                raise ValueError('TraceRoot key missing')
            send(self.key, packet)
        except (OSError, ValueError, URLError) as error:
            self.failure = f'HTTP {error.code}' if isinstance(error, HTTPError) else type(error).__name__
            return self.failure
        write_json(done, {'sha256': checksum, 'accepted_at': now()})
        return 'accepted'

    def finish(self, episodes):
        if self.mode == 'off':
            return {'state': 'off', 'traces': []}
        selected = [(lane, row) for lane, row in episodes if self.selected(row)]
        packet, index = self.packet(selected)
        status = {'state': 'packaged' if packet else 'empty', 'mode': self.mode, 'environment': ENVIRONMENT,
                  'traces': index, 'bytes': len(packet)}
        if packet:
            write_bytes(self.root / 'traceroot.otlp.pb', packet)
        if self.pool:
            for lane, row in selected:
                self.enqueue(lane, row)
            for entry in index:
                entry['upload'] = self.sent[(entry['lane'], entry['case'])].result()
            if index:
                uploads = [r['upload'] for r in index]
                if any(u not in ('accepted', *SKIPPED_STATES) for u in uploads):
                    status['state'] = 'upload_failed'
                elif 'accepted' in uploads:
                    status['state'] = 'accepted'
                status['skipped'] = sum(u in SKIPPED_STATES for u in uploads)
        return status


def campaign(args):
    root = args.root.resolve()
    with campaign_lock(root):
        (root / 'jobs').mkdir(exist_ok=True)
        source = source_fingerprint()
        tools, suites, drift = episode_specs(args.allow_toolchain_drift)
        rows, contract, replay = replay_inputs(args.receipts_from)
        fixed = {'version': VERSION, 'source': source, 'toolchain': tools, 'workers': args.workers,
                 'replay': replay, 'profile': args.profile, 'toolchain_drift': drift}
        manifest = root / 'manifest.json'
        if manifest.is_file():
            plan = json.loads(manifest.read_text())
            if any(plan[k] != v for k, v in fixed.items()):
                raise ValueError('campaign inputs changed; provide a new --root')
        else:
            if any(p.name not in ('.campaign.lock', 'jobs') for p in root.iterdir()) or any((root / 'jobs').iterdir()):
                raise ValueError('output directory already contains unrelated files')
            plan = {**fixed, 'run_id': uuid4().hex, 'started_at': now()}
            write_json(manifest, plan)
        stores, jobs, golds = initialize_stores(root, plan, suites)
        dispatch_receipt = root / 'dispatch.json'
        with TraceExport(root, plan, args.trace, args.upload_traces) as exporter:
            start = time.monotonic()
            dispatch(root, jobs, args.workers, rows, contract, exporter.enqueue)
            wall = time.monotonic() - start
            if dispatch_receipt.is_file():
                prior = json.loads(dispatch_receipt.read_text())
                if all(get_record(root, name)['state'] in ('PASS', 'FAIL') for name in jobs):
                    wall = prior['wall_seconds']
            write_json(dispatch_receipt, {'wall_seconds': wall})
            trace = exporter.finish([(lane, row) for lane, store in stores.items()
                                     for row in store.read()['cases'].values() if row['score'] is not None])
        records = {key: get_record(root, key) for key in jobs}
        episodes, rescores = {}, {}
        with patch.dict(os.environ, {'IBB_ENV_FILE': os.devnull, 'TRACEROOT_API_KEY': ''}):
            for lane, store in stores.items():
                episodes[lane] = store.read()
                try:
                    rescore(store, golds[lane])
                except (ValueError, KeyError, OSError, sqlite3.Error) as error:
                    rescores[lane] = {'state': 'error', 'type': type(error).__name__, 'detail': str(error)}
                else:
                    rescores[lane] = {'state': 'matched', 'scored': sum(
                        row['score'] is not None for row in episodes[lane]['cases'].values())}
        semantic = [episodes[lane] for lane in EPISODE_LANES[1:]]
        pairs = None
        expected = len(SMOKE_CASES['semantic']) if args.profile == 'smoke' else 24
        if all(len(data['cases']) == expected and all(r['score'] is not None for r in data['cases'].values())
               for data in semantic):
            pairs = paired_compare(*semantic)
        quality = assemble(root, plan, jobs, records, episodes, rescores, pairs, formal_preflight(), trace,
                           source_fingerprint() == source, wall)
        write_reports(root, quality)
        counts = Counter(record['state'] for record in records.values())
        print(json.dumps({'root': str(root), 'jobs': dict(counts), 'offline_complete': quality['offline_complete'],
                          'formal_ready': quality['formal']['formal_ready'], 'traceroot': trace['state']}, indent=2))
    return 0 if quality['offline_complete'] and trace['state'] != 'upload_failed' else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='New or resumable evidence directory')
    parser.add_argument('--profile', choices=('smoke', 'full'), default='full')
    parser.add_argument('--workers', type=int, choices=range(1, 5), default=2)
    parser.add_argument('--receipts-from', type=Path, help='Prior test/output directory with repaired semantic provider receipts')
    parser.add_argument('--trace', choices=('off', 'failures', 'all'), default='failures')
    parser.add_argument('--upload-traces', action='store_true', help='Send redacted evaluation traces to the configured TraceRoot project')
    parser.add_argument('--allow-toolchain-drift', action='store_true',
                        help='Run even if Python, library, SQLite or Tesseract versions differ from the frozen lock; the report is labelled as non-reproducing')
    args = parser.parse_args()
    if args.upload_traces and args.trace == 'off':
        parser.error('--upload-traces requires a non-off --trace mode')
    try:
        return campaign(args)
    except (OSError, sqlite3.Error, ValueError, subprocess.CalledProcessError) as error:
        print(f'Evaluation setup failed: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
