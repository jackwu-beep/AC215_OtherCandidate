"""Durable single-database queue, purchase lifecycle and unsampled audit.

Domain writes call wake() in their own transaction. SQLite is the single-host
default; PostgreSQL uses per-case locks. No Worker slot is held during waits.
"""
import hashlib
import json
import time
from uuid import uuid4

from ..tracking_store import Conflict, now

TERMINAL = {'PURCHASED', 'DECLINED', 'CANCELLED'}


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS agent_runs(id TEXT PRIMARY KEY, tracker_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agent_events(run_id TEXT, event_id TEXT, payload TEXT NOT NULL, PRIMARY KEY(run_id,event_id));
        CREATE TABLE IF NOT EXISTS agent_jobs(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,event_id TEXT NOT NULL,
            status TEXT NOT NULL,owner TEXT,generation INTEGER NOT NULL DEFAULT 0,
            lease_until REAL NOT NULL DEFAULT 0,available_at REAL NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,payload TEXT NOT NULL,UNIQUE(run_id,event_id));
        CREATE INDEX IF NOT EXISTS agent_jobs_ready ON agent_jobs(status,available_at,lease_until);
        CREATE INDEX IF NOT EXISTS agent_jobs_run ON agent_jobs(run_id,status);
        CREATE TABLE IF NOT EXISTS agent_results(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,
            execution_id TEXT NOT NULL,tracker_revision INTEGER NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS agent_audit(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,
            execution_id TEXT NOT NULL,tool TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS agent_audit_run ON agent_audit(run_id);
        CREATE TABLE IF NOT EXISTS agent_attempts(execution_id TEXT,generation INTEGER,run_id TEXT NOT NULL,
            status TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(execution_id,generation));
        CREATE TABLE IF NOT EXISTS agent_checkpoints(run_id TEXT,checkpoint_key TEXT,kind TEXT NOT NULL,
            status TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(run_id,checkpoint_key));
    ''')


def _save(db, run):
    db.execute('UPDATE agent_runs SET payload=? WHERE id=?', (json.dumps(run), run['run_id']))


def _lock_run(db, run_id):
    row = db.execute('SELECT tracker_id FROM agent_runs WHERE id=?', (run_id,)).fetchone()
    if row is None:
        return False
    db.lock_case(row[0])
    return bool(db.execute('SELECT 1 FROM agent_runs WHERE id=?', (run_id,)).fetchone())


def _end_attempt(db, job, status):
    row = db.execute('SELECT status,payload FROM agent_attempts WHERE execution_id=? AND generation=?',
                     (job['execution_id'], job['generation'])).fetchone()
    if row and row[0] == 'RUNNING':
        data = json.loads(row[1])
        data.update(status=status, ended_at=now())
        db.execute('UPDATE agent_attempts SET status=?,payload=? WHERE execution_id=? AND generation=?',
                   (status, json.dumps(data), job['execution_id'], job['generation']))


def _projection(db, run):
    record = db.execute('SELECT revision FROM trackers WHERE id=?', (run['tracker_id'],)).fetchone()
    if record is None:
        raise KeyError(run['tracker_id'])
    run['result_fresh'] = run['last_assessed_revision'] == record[0]
    result = db.execute('SELECT payload FROM agent_results WHERE id=?', (run['current_result_id'],)).fetchone() if run.get('current_result_id') else None
    run['current_result'] = json.loads(result[0]) if result else None
    run['waiting_parties'] = sorted({task['owner'] for task in run['pending_tasks']})
    run['executions'] = [dict(zip(('execution_id', 'status', 'attempts', 'generation'), row)) for row in
        db.execute('SELECT id,status,attempts,generation FROM agent_jobs WHERE run_id=? ORDER BY rowid', (run['run_id'],))]
    return run


def wake(db, record, event_id, action):
    """Same transaction as the domain event. Replays never make another job."""
    row = db.execute('SELECT payload FROM agent_runs WHERE tracker_id=?', (record['tracker_id'],)).fetchone()
    if row:
        run = json.loads(row[0])
    else:
        run = {'run_id': 'buy_' + uuid4().hex, 'tracker_id': record['tracker_id'],
               'revision': 1, 'lifecycle': 'OPEN', 'phase': 'QUEUED',
               'created_at': now(), 'updated_at': now(), 'pending_tasks': [], 'task_history': [],
               'current_result_id': None, 'last_assessed_revision': None,
               'model_calls': 0, 'reserved_cost_usd': 0.0, 'budget_limit_usd': 1.0,
               'model_call_limit': 20}
        db.execute('INSERT INTO agent_runs VALUES(?,?,?)', (run['run_id'], record['tracker_id'], json.dumps(run)))
    event = {'event_id': event_id, 'action': action, 'tracker_revision': record['revision'], 'at': now(),
             'archived': run['lifecycle'] in TERMINAL}
    if db.execute('SELECT 1 FROM agent_events WHERE run_id=? AND event_id=?', (run['run_id'], event_id)).fetchone():
        return run
    db.execute('INSERT INTO agent_events VALUES(?,?,?)', (run['run_id'], event_id, json.dumps(event)))
    if run['lifecycle'] in TERMINAL:
        return run
    db.execute("UPDATE agent_checkpoints SET status='INVALIDATED' WHERE run_id=? AND kind IN ('plan','node','skill') AND status<>'INVALIDATED'", (run['run_id'],))
    db.execute('INSERT INTO agent_jobs(id,run_id,event_id,status,payload) VALUES(?,?,?,?,?)',
               ('exe_' + uuid4().hex, run['run_id'], event_id, 'QUEUED', json.dumps(event)))
    run.update(phase='QUEUED', updated_at=now(), revision=run['revision'] + 1)
    _save(db, run)
    return run


class AgentRepository:
    def __init__(self, store):
        self.store = store
        from ..investigation_store import InvestigationRepository
        InvestigationRepository(store)

    def workflow_live(self, job, revision, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.workflow_live(job, revision, connection)
        return bool(db.execute('''SELECT 1 FROM agent_jobs j JOIN agent_runs r ON r.id=j.run_id
            JOIN trackers t ON t.id=r.tracker_id WHERE j.id=? AND j.owner=? AND j.generation=?
            AND j.status='RUNNING' AND j.lease_until>? AND t.revision=?''',
            (job['execution_id'], job['owner'], job['generation'], db.clock(), revision)).fetchone())

    def workflow_get(self, run_id, key):
        with self.store.connect() as db:
            row = db.execute('SELECT status,payload FROM agent_checkpoints WHERE run_id=? AND checkpoint_key=?', (run_id, key)).fetchone()
        return {**self.store.artifacts.unpack(json.loads(row[1])), 'status': row[0]} if row else None

    def workflow_put(self, job, revision, key, kind, status, payload, *, published=False):
        packed = self.store.artifacts.pack({**payload, 'input_revision': revision, 'execution_id': job['execution_id'],
                                            'generation': job['generation'], 'at': now()})
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not _lock_run(db, job['run_id']):
                return False
            committed = published and db.execute("SELECT 1 FROM agent_jobs WHERE id=? AND owner=? AND generation=? AND status='SUCCEEDED'",
                (job['execution_id'], job['owner'], job['generation'])).fetchone()
            if not committed and not self.workflow_live(job, revision, db):
                return False
            db.execute('''INSERT INTO agent_checkpoints VALUES(?,?,?,?,?) ON CONFLICT(run_id,checkpoint_key)
                DO UPDATE SET kind=excluded.kind,status=excluded.status,payload=excluded.payload''',
                (job['run_id'], key, kind, status, json.dumps(packed)))
            self.store.artifacts.bind_payload(db, 'checkpoint', job['run_id'] + ':' + key, packed)
        return True

    def for_tracker(self, tracker_id):
        self.store.get(tracker_id)
        with self.store.connect() as db:
            row = db.execute('SELECT payload FROM agent_runs WHERE tracker_id=?', (tracker_id,)).fetchone()
        return self.get(json.loads(row[0])['run_id']) if row else None

    def get(self, run_id):
        with self.store.connect() as db:
            db.execute('BEGIN')
            row = db.execute('SELECT payload FROM agent_runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            run = json.loads(row[0])
            db.lock_case(run['tracker_id'], shared=True)
            row = db.execute('SELECT payload FROM agent_runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            run = json.loads(row[0])
            return _projection(db, run)

    def start(self, tracker_id, event_id):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock_case(tracker_id)
            row = db.execute('SELECT payload FROM trackers WHERE id=?', (tracker_id,)).fetchone()
            if row is None:
                raise KeyError(tracker_id)
            run = wake(db, json.loads(row[0]), 'start:' + event_id, 'start_requested')
        return self.get(run['run_id'])

    def summaries(self):
        with self.store.connect() as db:
            return [_projection(db, json.loads(r[0])) for r in db.execute('SELECT payload FROM agent_runs ORDER BY rowid DESC').fetchall()]

    def claim(self, owner, lease_seconds=120):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            clock = db.clock()
            rows = db.execute('''SELECT j.id,j.run_id,j.generation,j.attempts,j.payload,r.tracker_id FROM agent_jobs j
                JOIN agent_runs r ON r.id=j.run_id
                WHERE ((status='QUEUED' AND available_at<=?) OR (status='RUNNING' AND lease_until<=?))
                  AND NOT EXISTS(SELECT 1 FROM agent_jobs a WHERE a.run_id=j.run_id AND a.id<>j.id
                                 AND a.status='RUNNING' AND a.lease_until>?)
                ORDER BY j.rowid LIMIT 64''', (clock, clock, clock)).fetchall()
            for job_id, run_id, generation, attempts, payload, tracker_id in rows:
                from ..purchase_pipeline import case_id
                if db.execute('SELECT 1 FROM research_cases WHERE id=?', (case_id(tracker_id),)).fetchone():
                    db.execute("UPDATE agent_jobs SET status='CANCELLED',lease_until=0 WHERE id=?", (job_id,))
                    continue
                # Acquire the case before a job row, matching lifecycle/publish
                # lock order. Busy cases do not block unrelated purchases.
                if not db.lock_case(tracker_id, wait=False):
                    continue
                fresh = db.execute(db.for_update('''SELECT generation,attempts,payload FROM agent_jobs
                    WHERE id=? AND ((status='QUEUED' AND available_at<=?) OR (status='RUNNING' AND lease_until<=?))''',
                    skip_locked=True), (job_id, clock, clock)).fetchone()
                if fresh is None:
                    continue
                if db.execute("SELECT 1 FROM agent_jobs WHERE run_id=? AND id<>? AND status='RUNNING' AND lease_until>?",
                              (run_id, job_id, clock)).fetchone():
                    continue
                generation, attempts, payload = fresh
                run = json.loads(db.execute('SELECT payload FROM agent_runs WHERE id=?', (run_id,)).fetchone()[0])
                if run['lifecycle'] in TERMINAL or attempts >= 3:
                    db.execute('UPDATE agent_jobs SET status=? WHERE id=?', ('CANCELLED' if run['lifecycle'] in TERMINAL else 'FAILED', job_id))
                    if attempts:
                        _end_attempt(db, {'execution_id': job_id, 'generation': generation}, 'EXPIRED')
                        db.execute("UPDATE agent_audit SET status='INTERRUPTED' WHERE execution_id=? AND status='STARTED'", (job_id,))
                    if attempts >= 3 and run['lifecycle'] not in TERMINAL:
                        run.update(phase='NEEDS_RETRY', last_error='execution_attempt_limit', updated_at=now())
                        _save(db, run)
                    continue
                generation += 1
                if attempts:
                    _end_attempt(db, {'execution_id': job_id, 'generation': generation - 1}, 'EXPIRED')
                    db.execute("UPDATE agent_audit SET status='INTERRUPTED' WHERE execution_id=? AND status='STARTED'", (job_id,))
                db.execute("UPDATE agent_jobs SET status='RUNNING',owner=?,generation=?,attempts=?,lease_until=? WHERE id=?",
                           (owner, generation, attempts + 1, clock + lease_seconds, job_id))
                # One execution consumes all queued changes currently available for this case.
                db.execute("UPDATE agent_jobs SET status='COALESCED' WHERE run_id=? AND id<>? AND status='QUEUED'",
                           (run_id, job_id))
                run.update(phase='RUNNING', updated_at=now())
                _save(db, run)
                attempt = {'execution_id': job_id, 'generation': generation, 'attempt': attempts + 1,
                           'owner': owner, 'started_at': now(), 'status': 'RUNNING'}
                db.execute('INSERT INTO agent_attempts VALUES(?,?,?,?,?)',
                           (job_id, generation, run_id, 'RUNNING', json.dumps(attempt)))
                return {'execution_id': job_id, 'run_id': run_id, 'owner': owner,
                        'generation': generation, 'attempt': attempts + 1, 'trigger': json.loads(payload)}
        return None

    def heartbeat(self, job, lease_seconds=120):
        with self.store.connect() as db:
            clock = db.clock()
            changed = db.execute("UPDATE agent_jobs SET lease_until=? WHERE id=? AND owner=? AND generation=? AND status='RUNNING' AND lease_until>?",
                                 (clock + lease_seconds, job['execution_id'], job['owner'], job['generation'], clock)).rowcount
        return bool(changed)

    def audit(self, job, tool, inputs, output=None, status='SUCCEEDED'):
        audit_id = 'call_' + uuid4().hex
        value = {'call_id': audit_id, 'at': now(), 'attempt': job['attempt'], 'generation': job['generation'],
                 'logical_call_key': job['execution_id'] + ':' + tool, 'input': inputs, 'output': output}
        packed = self.store.artifacts.pack(value)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not _lock_run(db, job['run_id']):
                return None
            db.execute('INSERT INTO agent_audit VALUES(?,?,?,?,?,?)',
                       (audit_id, job['run_id'], job['execution_id'], tool, status, json.dumps(packed)))
            self.store.artifacts.bind_payload(db, 'audit', audit_id, packed)
        return audit_id

    def reserve_model(self, job, ceiling, messages, metadata=None, *, tool='model.plan', request_key=None):
        intent = self.store.artifacts.pack({'at': now(), 'attempt': job['attempt'], 'generation': job['generation'],
            'messages': messages, 'model_config': metadata or {},
            'logical_call_key': request_key or job['execution_id'] + ':' + tool, 'reserved_ceiling_usd': ceiling})
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not _lock_run(db, job['run_id']):
                return None
            if request_key:
                existing = db.execute('SELECT payload FROM agent_checkpoints WHERE run_id=? AND checkpoint_key=?',
                    (job['run_id'], request_key)).fetchone()
                if existing:
                    return json.loads(existing[0])['call_id'], False
            run = json.loads(db.execute('SELECT payload FROM agent_runs WHERE id=?', (job['run_id'],)).fetchone()[0])
            active = db.execute("SELECT 1 FROM agent_jobs WHERE id=? AND owner=? AND generation=? AND status='RUNNING' AND lease_until>?",
                                (job['execution_id'], job['owner'], job['generation'], db.clock())).fetchone()
            if not active or run['lifecycle'] in TERMINAL or run['model_calls'] >= run['model_call_limit'] or run['reserved_cost_usd'] + ceiling > run['budget_limit_usd']:
                return None
            run['model_calls'] += 1
            # Conservative ceiling remains consumed on a timeout/unknown response.
            run['reserved_cost_usd'] = round(run['reserved_cost_usd'] + ceiling, 6)
            _save(db, run)
            call_id = 'llm_' + uuid4().hex
            db.execute('INSERT INTO agent_audit VALUES(?,?,?,?,?,?)',
                       (call_id, job['run_id'], job['execution_id'], tool, 'STARTED',
                        json.dumps(intent)))
            self.store.artifacts.bind_payload(db, 'audit', call_id, intent)
            if request_key:
                db.execute('INSERT INTO agent_checkpoints VALUES(?,?,?,?,?)',
                    (job['run_id'], request_key, 'model_intent', 'RESERVED', json.dumps({'call_id': call_id})))
        return (call_id, True) if request_key else call_id

    def model_receipt(self, call_id):
        with self.store.connect() as db:
            row = db.execute('SELECT status,payload FROM agent_audit WHERE id=?', (call_id,)).fetchone()
        return {'status': row[0], **self.store.artifacts.unpack(json.loads(row[1]))} if row else None

    def finish_model(self, call_id, output, status):
        with self.store.connect() as db:
            row = db.execute('SELECT payload,run_id FROM agent_audit WHERE id=?', (call_id,)).fetchone()
            if row is None:
                return
        data = self.store.artifacts.unpack(json.loads(row[0]))
        data.update(output=output, finished_at=now())
        packed = self.store.artifacts.pack(data)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not _lock_run(db, row[1]):
                return
            current = db.execute('SELECT status FROM agent_audit WHERE id=?', (call_id,)).fetchone()
            if current is None or (current[0] not in ('STARTED', 'INTERRUPTED')
                    and not (status == 'LATE_RESULT' and current[0] in ('TIMED_OUT', 'UNKNOWN'))):
                return
            final_status = 'LATE_RESULT' if current[0] == 'INTERRUPTED' else status
            db.execute('UPDATE agent_audit SET status=?,payload=? WHERE id=?', (final_status, json.dumps(packed), call_id))
            self.store.artifacts.bind_payload(db, 'audit', call_id, packed)

    def publish(self, job, original, record, result, tasks):
        """Fenced domain commit, result/checkpoint and job completion are atomic."""
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock_case(original['tracker_id'])
            active = db.execute("SELECT 1 FROM agent_jobs WHERE id=? AND owner=? AND generation=? AND status='RUNNING' AND lease_until>?",
                                (job['execution_id'], job['owner'], job['generation'], db.clock())).fetchone()
            row = db.execute('SELECT payload FROM agent_runs WHERE id=?', (job['run_id'],)).fetchone()
            if row is None:
                return False
            run = json.loads(row[0])
            current = db.execute('SELECT revision FROM trackers WHERE id=?', (original['tracker_id'],)).fetchone()
            if not active or run['lifecycle'] in TERMINAL:
                return False
            if current is None or current[0] != original['revision']:
                db.execute("UPDATE agent_jobs SET status='STALE' WHERE id=?", (job['execution_id'],))
                _end_attempt(db, job, 'STALE')
                if current:
                    latest = json.loads(db.execute('SELECT payload FROM trackers WHERE id=?', (original['tracker_id'],)).fetchone()[0])
                    wake(db, latest, 'stale:' + job['execution_id'] + ':' + str(job['generation']), 'rebase_after_change')
                return False
            if record != original:
                record['revision'] = original['revision'] + 1
                record['updated_at'] = now()
                event_id = 'agent:' + job['execution_id'] + ':' + str(job['generation'])
                record['timeline'].append({'event_id': event_id, 'at': now(), 'revision': record['revision'], 'action': 'agent_apply'})
                data = json.dumps(record)
                db.execute('UPDATE trackers SET revision=?,payload=? WHERE id=?', (record['revision'], data, record['tracker_id']))
                db.execute('INSERT INTO revisions VALUES(?,?,?)', (record['tracker_id'], record['revision'], data))
                self.store._bind_images(db, record)
                db.execute('INSERT INTO events VALUES(?,?,?)', (record['tracker_id'], event_id, hashlib.sha256(data.encode()).hexdigest()))
            result_id = 'result_' + uuid4().hex
            result.update(result_id=result_id, run_id=job['run_id'], execution_id=job['execution_id'],
                          tracker_revision=record['revision'], as_of=now())
            db.execute('INSERT INTO agent_results VALUES(?,?,?,?,?)',
                       (result_id, job['run_id'], job['execution_id'], record['revision'], json.dumps(result)))
            old_tasks = {t['task_id']: t for t in run['pending_tasks']}
            task_ids = {t['task_id'] for t in tasks}
            run['task_history'].extend({**t, 'status': 'RESOLVED_OR_OBSOLETE', 'ended_at': now()}
                                       for key, t in old_tasks.items() if key not in task_ids)
            run.update(pending_tasks=tasks, current_result_id=result_id, last_assessed_revision=record['revision'],
                       phase='AWAITING_BUYER_DECISION' if all(t['kind'] == 'purchase_decision' for t in tasks) else 'WAITING',
                       updated_at=now(), revision=run['revision'] + 1)
            run.pop('last_error', None)
            _save(db, run)
            db.execute("UPDATE agent_jobs SET status='SUCCEEDED',lease_until=0 WHERE id=?", (job['execution_id'],))
            _end_attempt(db, job, 'SUCCEEDED')
        return True

    def fail(self, job, reason):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not _lock_run(db, job['run_id']):
                return
            status = 'FAILED' if job['attempt'] >= 3 else 'QUEUED'
            clock = db.clock()
            changed = db.execute('UPDATE agent_jobs SET status=?,available_at=?,lease_until=0 WHERE id=? AND owner=? AND generation=? AND status=? AND lease_until>?',
                                 (status, clock + 2 ** job['attempt'], job['execution_id'], job['owner'], job['generation'], 'RUNNING', clock)).rowcount
            if changed:
                _end_attempt(db, job, 'FAILED')
                run = json.loads(db.execute('SELECT payload FROM agent_runs WHERE id=?', (job['run_id'],)).fetchone()[0])
                run.update(phase='NEEDS_RETRY' if status == 'FAILED' else 'QUEUED', last_error=reason, updated_at=now())
                _save(db, run)

    def lifecycle(self, run_id, event_id, expected_revision, decision):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not _lock_run(db, run_id):
                raise KeyError(run_id)
            row = db.execute('SELECT payload FROM agent_runs WHERE id=?', (run_id,)).fetchone()
            if row is None:
                raise KeyError(run_id)
            run = json.loads(row[0])
            body = {'decision': decision, 'expected_revision': expected_revision}
            key = 'decision:' + event_id
            previous = db.execute('SELECT payload FROM agent_events WHERE run_id=? AND event_id=?', (run_id, key)).fetchone()
            if previous:
                if json.loads(previous[0])['body'] != body:
                    raise Conflict('decision event ID reused with different content')
                return _projection(db, run)
            if run['revision'] != expected_revision:
                raise Conflict('purchase task changed; refresh before deciding')
            if decision == 'reopen':
                db.execute("UPDATE messaging_sessions SET status='ACTIVE',next_poll=0 WHERE id=? AND status='CLOSED'", (run['tracker_id'],))
                if run['lifecycle'] not in TERMINAL:
                    raise ValueError('only a closed purchase task can be reopened')
                run.update(lifecycle='OPEN', phase='QUEUED', revision=run['revision'] + 1)
                _save(db, run)
            else:
                if run['lifecycle'] in TERMINAL:
                    raise ValueError('purchase task is already closed')
                run.update(lifecycle={'purchased': 'PURCHASED', 'declined': 'DECLINED', 'cancelled': 'CANCELLED'}[decision],
                           phase='CLOSED', closed_at=now(), revision=run['revision'] + 1)
                run['task_history'].extend({**t, 'status': 'CANCELLED', 'ended_at': now()} for t in run['pending_tasks'])
                run['pending_tasks'] = []
                _save(db, run)
                db.execute("UPDATE agent_jobs SET status='CANCELLED',generation=generation+1 WHERE run_id=? AND status IN ('QUEUED','RUNNING')", (run_id,))
                for execution_id, generation in db.execute("SELECT execution_id,generation FROM agent_attempts WHERE run_id=? AND status='RUNNING'", (run_id,)):
                    _end_attempt(db, {'execution_id': execution_id, 'generation': generation}, 'CANCELLED')
            db.execute('INSERT INTO agent_events VALUES(?,?,?)', (run_id, key, json.dumps({'body': body, 'at': now()})))
            if decision == 'reopen':
                record = json.loads(db.execute('SELECT payload FROM trackers WHERE id=?', (run['tracker_id'],)).fetchone()[0])
                wake(db, record, 'reopen:' + event_id, 'reopened')
        return self.get(run_id)

    def trace(self, run_id):
        self.get(run_id)
        with self.store.connect() as db:
            events = [json.loads(r[0]) for r in db.execute('SELECT payload FROM agent_events WHERE run_id=? ORDER BY rowid', (run_id,))]
            calls = db.execute('SELECT id,tool,status,payload FROM agent_audit WHERE run_id=? ORDER BY rowid', (run_id,)).fetchall()
            results = [json.loads(r[0]) for r in db.execute('SELECT payload FROM agent_results WHERE run_id=? ORDER BY rowid', (run_id,))]
            attempts = [json.loads(r[0]) for r in db.execute('SELECT payload FROM agent_attempts WHERE run_id=? ORDER BY rowid', (run_id,))]
            checkpoints = db.execute('SELECT checkpoint_key,kind,status,payload FROM agent_checkpoints WHERE run_id=? ORDER BY rowid', (run_id,)).fetchall()
        return {'events': events, 'calls': [{**self.store.artifacts.unpack(json.loads(r[3])), 'call_id': r[0], 'tool': r[1], 'status': r[2]} for r in calls],
                'results': results, 'attempts': attempts,
                'checkpoints': [{**self.store.artifacts.unpack(json.loads(r[3])), 'key': r[0], 'kind': r[1], 'status': r[2]} for r in checkpoints]}
