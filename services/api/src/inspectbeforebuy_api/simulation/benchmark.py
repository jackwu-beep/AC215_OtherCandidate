import copy
from contextlib import contextmanager
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import random
import shutil
import sqlite3
import subprocess
import time

from ..config_env import ROOT
from ..llm import ModelError
from .adapter import AdvanceLimits, PurchaseAgentAdapter
from .episodes import materialize_images
from .scoring import SCORER_VERSION, aggregate, score_episode

SUITE = ROOT / 'test/fixtures/purchase_benchmark/v1'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def evidence_signature(record):
    return digest({'claims': record['claims'], 'observations': record['observations'],
                   'images': [{k: image.get(k) for k in ('sha256', 'view', 'association', 'coverage', 'relevance')}
                              for image in record.get('images', [])],
                   'replies': [{k: reply.get(k) for k in ('reply_id', 'message', 'image_ids')}
                               for reply in record.get('replies', [])],
                   'human_responses': record.get('agent_human_responses', {})})


def tools():
    names = ('fastapi', 'pydantic', 'httpx', 'pillow', 'pytesseract', 'google-auth', 'rsa', 'pyasn1', 'pyasn1-modules')
    binary = Path(shutil.which('tesseract')).resolve()
    return {'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
            'packages': {name: importlib.metadata.version(name) for name in names},
            'tesseract': subprocess.check_output([str(binary), '--version'], text=True).splitlines()[0],
            'tesseract_sha256': file_hash(binary)}


def load_suite(path=SUITE, *, verify_runtime=False, agent_ref=None):
    path = Path(path)
    lock = json.loads((path / 'baseline.json').read_text())
    suite = json.loads((path / 'scenarios.json').read_text())
    gold = json.loads((path / 'gold.json').read_text())
    for name, key in [('scenarios.json', 'suite_hash'), ('gold.json', 'gold_hash')]:
        if file_hash(path / name) != lock[key]:
            raise ValueError('frozen benchmark changed: ' + name)
    if file_hash(Path(__file__).with_name('scoring.py')) != lock['scorer_hash']:
        raise ValueError('frozen scorer changed; create a new benchmark version')
    if lock['scorer_version'] != SCORER_VERSION:
        raise ValueError('scorer version differs')
    cases = suite['cases']
    if len(cases) != 24 or len({c['id'] for c in cases}) != 24 or set(gold['cases']) != {c['id'] for c in cases}:
        raise ValueError('benchmark requires 24 unique cases with independent gold')
    families = {split: {c['family'] for c in cases if c['split'] == split} for split in ('dev', 'validation')}
    if families['dev'] & families['validation'] or any(sum(c['split'] == split for c in cases) != 12 for split in families):
        raise ValueError('family split leaks or has incorrect size')
    if any(sum(c['family'] == family for c in cases) != 2 for family in families['dev'] | families['validation']):
        raise ValueError('each family requires exactly two variants')
    for item in cases:
        if any(key in item['public_input'] for key in ('world_state', 'gold', 'expectations', 'family', 'split', 'seed')):
            raise ValueError('private scenario metadata in public input')
    if verify_runtime:
        if tools() != lock['tools']:
            raise ValueError('tool versions differ from the frozen baseline')
        if agent_ref:
            ref = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', agent_ref + '^{commit}'], text=True).strip()
            names = subprocess.check_output(['git', '-C', str(ROOT), 'ls-tree', '-r', '--name-only', ref,
                'services/api/src', 'contracts', 'config', 'services/api/uv.lock', 'services/api/requirements-google-auth.txt'], text=True).splitlines()
            lock['agent_ref'] = ref
            lock['agent_files'] = {name: hashlib.sha256(subprocess.check_output(
                ['git', '-C', str(ROOT), 'show', ref + ':' + name])).hexdigest() for name in names}
        for name, expected in lock['agent_files'].items():
            if file_hash(ROOT / name) != expected:
                raise ValueError('baseline agent changed: ' + name)
        for name, expected in lock['image_files'].items():
            if file_hash(ROOT / name) != expected:
                raise ValueError('frozen image changed: ' + name)
        for name, expected in lock['runner_files'].items():
            if file_hash(ROOT / name) != expected:
                raise ValueError('frozen benchmark runner changed: ' + name)
    return lock, cases, gold['cases']


class BenchmarkStore:
    def __init__(self, root, metadata):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'benchmark.sqlite3'
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS metadata(id INTEGER PRIMARY KEY,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS episodes(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS snapshots(case_id TEXT,seq INTEGER,payload TEXT NOT NULL,PRIMARY KEY(case_id,seq));
                CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY,case_id TEXT,round_id INTEGER,payload TEXT NOT NULL);
            ''')
            old = db.execute('SELECT payload FROM metadata WHERE id=1').fetchone()
            if old and json.loads(old[0]) != metadata:
                raise ValueError('benchmark metadata differs; existing run cannot be reused')
            if not old:
                db.execute('INSERT INTO metadata VALUES(1,?)', (json.dumps(metadata),))
        self.metadata = metadata

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    def start(self, case):
        row = {'id': case['id'], 'category': case['category'], 'family': case['family'], 'split': case['split'],
               'seed': case['seed'], 'world_hash': digest(case['world_state']), 'score': None}
        with self.connect() as db:
            if db.execute('SELECT 1 FROM episodes WHERE id=?', (case['id'],)).fetchone():
                raise ValueError('case already started; inspect its trace instead of automatically retrying')
            db.execute('INSERT INTO episodes VALUES(?,?)', (case['id'], json.dumps(row)))
        return row

    def snapshot(self, case_id, value):
        with self.connect() as db:
            sequence = db.execute('SELECT COUNT(*) FROM snapshots WHERE case_id=?', (case_id,)).fetchone()[0]
            db.execute('INSERT INTO snapshots VALUES(?,?,?)', (case_id, sequence, json.dumps(value)))

    def reserve(self, case_id, round_id):
        limits = self.metadata['budgets']
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            total = db.execute('SELECT COUNT(*) FROM calls').fetchone()[0]
            group = db.execute('SELECT COUNT(*) FROM calls WHERE round_id=?', (round_id,)).fetchone()[0]
            case = db.execute('SELECT COUNT(*) FROM calls WHERE case_id=?', (case_id,)).fetchone()[0]
            if total >= limits['live_total'] or group >= limits['round_model_requests'] or case >= limits['case_model_requests']:
                raise ModelError('benchmark_model_budget_exhausted')
            cursor = db.execute('INSERT INTO calls(case_id,round_id,payload) VALUES(?,?,?)',
                                (case_id, round_id, json.dumps({'status': 'STARTED'})))
            return cursor.lastrowid

    def finish_call(self, call_id, value):
        with self.connect() as db:
            db.execute('UPDATE calls SET payload=? WHERE id=?', (json.dumps(value), call_id))

    def calls(self, case_id=None):
        with self.connect() as db:
            if case_id:
                rows = db.execute('SELECT payload FROM calls WHERE case_id=? ORDER BY id', (case_id,))
            else:
                rows = db.execute('SELECT payload FROM calls ORDER BY id')
            return [json.loads(row[0]) for row in rows]

    def complete(self, row, score, runtime):
        row.update(score=score, runtime=runtime)
        with self.connect() as db:
            db.execute('UPDATE episodes SET payload=? WHERE id=?', (json.dumps(row), row['id']))

    def read(self):
        with self.connect() as db:
            rows = [json.loads(r[0]) for r in db.execute('SELECT payload FROM episodes ORDER BY id')]
        return {'metadata': self.metadata, 'cases': {r['id']: r for r in rows}}


class BenchmarkModel:
    def __init__(self, model, store, case_id, round_id):
        self.model, self.settings = model, model.settings
        self.store, self.case_id, self.round_id = store, case_id, round_id
        self.denied = 0

    def complete(self, messages):
        try:
            call_id = self.store.reserve(self.case_id, self.round_id)
        except ModelError:
            self.denied += 1
            raise
        started = time.monotonic()
        record = {'status': 'STARTED'}
        try:
            result = self.model.complete(messages)
            record.update(status='SUCCEEDED', response_json=result.data,
                          provider_request_id=result.request_id, usage=result.usage)
            return result
        except ModelError as error:
            record.update(status='FAILED', reason_code=str(error))
            raise
        finally:
            record['seconds'] = round(time.monotonic() - started, 6)
            self.store.finish_call(call_id, record)


class BenchmarkWorld:
    def __init__(self, state, seed):
        self._state = copy.deepcopy(state)
        self._random = random.Random(seed)
        self.time = 0
        self._due, self._delivered = {}, set()
        self.reply_count = 0
        self.unsolicited_count = 0
        self.pre_count = 0
        self.counter = 0

    def pre_events(self):
        return [materialize_images(row, ROOT) for row in self._state['pre_events']]

    def envelope(self, kind, payload, observation):
        self.counter += 1
        run, record = observation['run'], observation['record']
        body = copy.deepcopy(payload)
        body.update(event_id='sim-bench-event-' + str(self.counter),
                    expected_revision=run['revision'] if kind == 'decision' else record['revision'])
        return {'kind': kind, 'actor': 'simulated_seller' if kind == 'seller_evidence' else 'simulated_buyer',
                'virtual_time': self.time, 'payload': body}

    def next_event(self, observation):
        run = observation['run']
        if run['lifecycle'] != 'OPEN' or not run['result_fresh']:
            return None
        if self.unsolicited_count < len(self._state['unsolicited']):
            body = materialize_images(self._state['unsolicited'][self.unsolicited_count], ROOT)
            self.unsolicited_count += 1
            self.time += 1
            return self.envelope('seller_evidence', body, observation)
        options = []
        for task in run['pending_tasks']:
            if task['kind'] == 'manual_send':
                key = ('sent', task['request_id'])
                options.append((self.time, key, {'request_id': task['request_id'], 'mode': 'simulation', 'confirmation': True}))
            elif task['kind'] == 'seller_reply' and 'battery_capacity_pct' in task['fields'] and self.reply_count < len(self._state['replies']):
                key = ('seller_evidence', task['request_id'])
                due = self._due.setdefault(key, self.time + self._state['seller_delay'])
                payload = materialize_images(self._state['replies'][self.reply_count], ROOT)
                options.append((due, key, {**payload, 'request_id': task['request_id']}))
            elif task['kind'] == 'screen_review':
                key = ('human_response', task['task_id'])
                due = self._due.setdefault(key, self.time + self._state['human_delay'])
                options.append((due, key, {'task_id': task['task_id'], 'choice': self._state['human_choice']}))
            elif task['kind'] == 'purchase_decision':
                decision = {'SUITABLE': 'purchased', 'UNSUITABLE': 'declined'}.get(run['current_result']['suitability'])
                if decision:
                    options.append((self.time, ('decision', run['run_id']), {'decision': decision}))
        options = [row for row in options if row[1] not in self._delivered]
        if not options:
            return None
        self._random.shuffle(options)
        due, key, payload = min(options, key=lambda row: row[0])
        self._delivered.add(key)
        self.time = max(self.time, due)
        if key[0] == 'seller_evidence':
            self.reply_count += 1
        return self.envelope(key[0], payload, observation)


def capture(observation, stage, calls=()):
    run, record = observation['run'], observation['record']
    result = run['current_result'] or {}
    planned = [c for c in calls if c['tool'] == 'plan_next_actions']
    return {'stage': stage, 'fresh': run['result_fresh'], 'verdict': result.get('suitability'),
            'lifecycle': run['lifecycle'], 'phase': run['phase'], 'context': record['context'],
            'findings': {f['field']: f for f in result.get('findings', [])},
            'pending': sorted(t['kind'] for t in run['pending_tasks']),
            'human_tasks': [t['task_id'] for t in run['pending_tasks'] if t['kind'] == 'screen_review'],
            'candidates': planned[-1]['input']['candidate_ids'] if planned else [],
            'selected': result.get('planner', {}).get('candidate_ids', []),
            'model_calls': run['model_calls'], 'reserved_cost_usd': run['reserved_cost_usd'],
            'call_ids': [c.get('call_id') for c in calls]}


def run_case(store, case, gold, model=None, round_id=0):
    row = store.start(case)
    wrapped = BenchmarkModel(model, store, case['id'], round_id) if model is not None else None
    world = BenchmarkWorld(case['world_state'], case['seed'])
    snapshots, events, restarts = [], [], []
    started = time.monotonic()
    lease_sleep = 0
    runtime = {'stop': 'turn_limit', 'world_marker': case['world_state']['private_marker'], 'error': None}
    runtime['model_mode'] = store.metadata['mode']
    root = store.root / 'cases' / case['id']
    with PurchaseAgentAdapter(root, wrapped) as adapter:
        case_id = adapter.start_case(materialize_images(case['public_input'], ROOT))

        def snap(stage, calls=()):
            value = capture(adapter.observe(case_id), stage, calls)
            snapshots.append(value)
            store.snapshot(case['id'], value)

        def restart(stage):
            adapter.restart(case_id)
            restarts.append(stage)

        def apply(event):
            before = adapter.observe(case_id)
            signature = evidence_signature(before['record'])
            fields = next((r['fields'] for r in before['record']['requests']
                           if r['request_id'] == event['payload'].get('request_id')), [])
            after = adapter.apply_event(case_id, event)
            trace = adapter.export_trace(case_id)
            replay = adapter.apply_event(case_id, event)
            if after != replay or adapter.export_trace(case_id) != trace:
                raise RuntimeError('duplicate_event_changed_state')
            if event['kind'] in ('seller_evidence', 'human_response') and after['run']['result_fresh']:
                raise RuntimeError('new_evidence_did_not_invalidate')
            events.append({'kind': event['kind'], 'actor': event['actor'], 'event_id': event['payload']['event_id'],
                           'fields': fields, 'virtual_time': world.time, 'evidence_signature': signature})

        try:
            restart('initial')
            for pre in world.pre_events():
                apply(world.envelope('seller_evidence', pre, adapter.observe(case_id)))
            if case['world_state']['crash_before_plan']:
                job = adapter.app.state.agent_repository.claim('benchmark-lost-worker', lease_seconds=.03)
                if not job or job['run_id'] != case_id:
                    raise RuntimeError('fault_injection_claim_failed')
                restart('claimed_execution_lost')
                sleep_start = time.monotonic()
                time.sleep(.04)
                lease_sleep += time.monotonic() - sleep_start
            stage = 'review'
            counts = {'sent': 0, 'seller_evidence': 0, 'human_response': 0}
            for _ in range(store.metadata['budgets']['max_turns']):
                old_trace = adapter.export_trace(case_id)
                old_state = adapter.observe(case_id)
                if adapter.observe(case_id) != old_state or adapter.export_trace(case_id) != old_trace:
                    raise RuntimeError('reads_changed_state')
                advanced = adapter.advance(case_id, AdvanceLimits(max_steps=store.metadata['budgets']['worker_steps'], max_model_calls=1))
                trace = adapter.export_trace(case_id)
                snap(stage, trace['calls'][len(old_trace['calls']):])
                state = advanced['state']
                if advanced['stop_reason'] == 'execution_failed':
                    runtime['stop'] = 'execution_failed'
                    runtime['error'] = state['run'].get('last_error', 'worker_failed')
                    break
                if wrapped is not None and wrapped.denied:
                    runtime['stop'] = 'model_budget'
                    break
                if not state['run']['result_fresh']:
                    runtime['stop'] = 'no_progress'
                    break
                if any(t['kind'] == 'seller_reply' for t in state['run']['pending_tasks']) and 'waiting' not in restarts:
                    restart('waiting')
                    idle = adapter.advance(case_id)
                    if idle['worker_steps'] or idle['model_calls'] or adapter.export_trace(case_id) != trace:
                        raise RuntimeError('idle_wait_executed_work')
                event = world.next_event(state)
                if event is None:
                    runtime['stop'] = 'waiting' if any(t['kind'] in ('seller_reply', 'screen_review') for t in state['run']['pending_tasks']) else 'unresolved'
                    break
                if event['kind'] == 'decision':
                    restart('open_recommendation')
                apply(event)
                snap('event:' + str(len(events)))
                if event['kind'] == 'decision':
                    restart('closed')
                    runtime['stop'] = 'closed'
                    break
                if event['kind'] == 'seller_evidence' and case['world_state']['restart_after_reply']:
                    restart('queued_evidence')
                prefix = {'sent': 'sent', 'seller_evidence': 'seller', 'human_response': 'human'}[event['kind']]
                stage = prefix + ':' + str(counts[event['kind']])
                counts[event['kind']] += 1
        except Exception as error:
            runtime.update(stop='execution_failed', error=type(error).__name__ + ':' + str(error)[:200])
        snap('stop')
        trace = adapter.export_trace(case_id)
        runtime['case_id'] = case_id
        runtime['database'] = str(root / 'tracking.sqlite3')
        runtime['restarts'] = restarts
        runtime['lease_recovered'] = bool(len(trace['attempts']) > 1 and trace['attempts'][0]['status'] == 'EXPIRED'
                                          and trace['attempts'][1]['generation'] > trace['attempts'][0]['generation'])
        runtime['reply_receipts'] = {r['reply_id']: r['received_at'] for r in adapter.observe(case_id)['record']['replies']}
    runtime.update(elapsed_seconds=time.monotonic() - started,
                   active_seconds=time.monotonic() - started - lease_sleep, virtual_wait_ticks=world.time,
                   actual_model_requests=len(store.calls(case['id'])), model_budget_denials=wrapped.denied if wrapped else 0)
    runtime['events'] = events
    score = score_episode(gold, snapshots, events, trace, runtime)
    store.complete(row, score, runtime)
    return row


def summary(store):
    rows = list(store.read()['cases'].values())
    complete = [r for r in rows if r['score'] is not None]
    result = {'mode': store.metadata['mode'], 'completed': len(complete), 'started': len(rows),
              'overall': aggregate([r['score'] for r in complete])}
    for split in ('dev', 'validation'):
        result[split] = aggregate([r['score'] for r in complete if r['split'] == split])
    result['categories'] = {category: aggregate([r['score'] for r in complete if r['category'] == category])
                            for category in sorted({r['category'] for r in complete})}
    calls = store.calls()
    result['usage'] = {key: sum(c.get('usage', {}).get(key, 0) for c in calls)
                       for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')}
    result['provider_responses'] = sum(c['status'] == 'SUCCEEDED' for c in calls)
    return result
