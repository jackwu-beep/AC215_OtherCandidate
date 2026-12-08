import copy
import json
from uuid import uuid4

from contracts.investigation import InvestigationInput
from .agent.tools import digest
from .tracking_store import Conflict, now


class InvestigationRepository:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.lock('schema', 'investigator-v1')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS research_cases(id TEXT PRIMARY KEY,input_revision INTEGER NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_events(case_id TEXT,event_id TEXT,payload TEXT NOT NULL,PRIMARY KEY(case_id,event_id));
                CREATE TABLE IF NOT EXISTS research_jobs(id TEXT PRIMARY KEY,case_id TEXT NOT NULL,status TEXT NOT NULL,
                    owner TEXT,generation INTEGER NOT NULL DEFAULT 0,lease_until REAL NOT NULL DEFAULT 0,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_audit(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,tool TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_checkpoints(run_id TEXT,checkpoint_key TEXT,kind TEXT NOT NULL,status TEXT NOT NULL,
                    payload TEXT NOT NULL,PRIMARY KEY(run_id,checkpoint_key));
                CREATE TABLE IF NOT EXISTS research_requests(run_id TEXT,request_key TEXT,status TEXT NOT NULL,payload TEXT NOT NULL,
                    PRIMARY KEY(run_id,request_key));
                CREATE TABLE IF NOT EXISTS research_message_sessions(id TEXT PRIMARY KEY,status TEXT NOT NULL,next_poll REAL NOT NULL,
                    lease_until REAL NOT NULL,owner TEXT,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_outbox(id TEXT PRIMARY KEY,case_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_inbox(id TEXT PRIMARY KEY,case_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_simulated_provider(id TEXT PRIMARY KEY,case_id TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_payloads(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_snapshots(case_id TEXT,sequence INTEGER,payload TEXT NOT NULL,PRIMARY KEY(case_id,sequence));
            ''')
            db.execute('BEGIN IMMEDIATE')
            db.lock('schema', 'research-history-v1')
            from .runtime_history import snapshot
            for identity, payload in db.execute('SELECT id,payload FROM research_cases').fetchall():
                if not db.execute('SELECT 1 FROM research_snapshots WHERE case_id=?', (identity,)).fetchone():
                    snapshot(db, json.loads(payload), now(), 'baseline_on_upgrade')

    def create(self, data, event_id, *, limits=None, metadata=None):
        data = InvestigationInput.model_validate(data).model_dump()
        limits = limits or {'model_requests': 6, 'search_requests': 4, 'read_requests': 6, 'turns': 8}
        if (set(limits) != {'model_requests', 'search_requests', 'read_requests', 'turns'}
                or any(type(v) is not int or v < 1 for v in limits.values()) or limits['model_requests'] > (60 if (metadata or {}).get('purchase_goal_id') else 20)
                or limits['search_requests'] > 8 or limits['read_requests'] > 12 or limits['turns'] > 12):
            raise ValueError('investigation_limits_invalid')
        identity = 'inv_' + digest(event_id)[:32]
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if metadata and metadata.get('legacy_source'):
                source = metadata['legacy_source']
                db.lock_case(source['tracker_id'])
                revision = db.execute('SELECT revision FROM trackers WHERE id=?', (source['tracker_id'],)).fetchone()
                if not revision or revision[0] != source['revision']:
                    raise Conflict('tracker_changed_during_purchase_migration')
            db.lock('research-case', identity)
            known = db.execute('SELECT payload FROM research_cases WHERE id=?', (identity,)).fetchone()
            if known:
                old = json.loads(known[0])
                if old['creation_digest'] != digest([data, limits]):
                    raise Conflict('investigation_event_reused')
                return old
            record = {**data, 'case_id': identity, 'tracker_id': identity, 'revision': 1,
                'input_fingerprint': digest(data), 'creation_digest': digest([data, limits]), 'created_at': now(),
                'status': 'QUEUED', 'lifecycle': 'OPEN', 'checks': {}, 'sources': {}, 'assertions': [],
                'assumptions': {}, 'pending_tasks': [], 'result': None, 'result_fresh': False,
                'limits': limits, 'counters': {'search_requests': 0, 'read_requests': 0},
                'turn': 0, 'images': [], 'replies': [], 'observations': [], 'last_error': None, **(metadata or {})}
            if metadata and metadata.get('legacy_source'):
                previous = db.execute('SELECT id,payload FROM agent_runs WHERE tracker_id=?', (source['tracker_id'],)).fetchone()
                if previous:
                    lifecycle = json.loads(previous[1])['lifecycle']
                    if lifecycle in ('PURCHASED', 'DECLINED', 'CANCELLED'):
                        record.update(lifecycle=lifecycle, status='CLOSED')
                    db.execute("UPDATE agent_jobs SET status='CANCELLED',generation=generation+1,lease_until=0 WHERE run_id=? AND status IN ('QUEUED','RUNNING')", (previous[0],))
            self._write(db, record)
            if record['lifecycle'] == 'OPEN':
                self._queue(db, record, event_id)
            return record

    def _write(self, db, record):
        from .runtime_history import snapshot
        db.execute('INSERT INTO research_cases VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET input_revision=excluded.input_revision,payload=excluded.payload',
            (record['case_id'], record['revision'], json.dumps(record)))
        snapshot(db, record, now())
        for source in record.get('sources', {}).values():
            for field in ('artifact_sha256', 'raw_artifact_sha256'):
                if source.get(field):
                    self.store.artifacts.bind(db, 'research_source', record['case_id'] + ':' + source['source_id'] + ':' + field, source[field])
        for search in record.get('web_retrieval', []):
            sha = search.get('receipt', {}).get('raw_artifact_sha256')
            if sha:
                self.store.artifacts.bind(db, 'research_search', record['case_id'] + ':' + sha, sha)

    def _queue(self, db, record, event_id):
        from .observability import correlation
        key = 'research_' + digest([record['case_id'], event_id])[:32]
        db.execute('INSERT INTO research_jobs(id,case_id,status,payload) VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING',
            (key, record['case_id'], 'QUEUED', json.dumps({'event_id': event_id, 'revision': record['revision'],
                'correlation': correlation(), 'queued_at': now()})))

    def get(self, identity, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.get(identity, connection)
        row = db.execute('SELECT payload FROM research_cases WHERE id=?', (identity,)).fetchone()
        if not row:
            raise KeyError(identity)
        return self.store.artifacts.unpack(json.loads(row[0]))

    def list(self):
        with self.store.connect() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT payload FROM research_cases ORDER BY rowid DESC')]

    def evidence(self, identity, expected_revision, event_id, entries, context=None, *, db=None):
        from contracts.investigation import Evidence
        entries = [Evidence.model_validate(e).model_dump() for e in entries]
        if db is not None:
            return self._evidence(db, identity, expected_revision, event_id, entries, context)
        with self.store.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            return self._evidence(connection, identity, expected_revision, event_id, entries, context)

    def _evidence(self, db, identity, expected_revision, event_id, entries, context):
        from contracts.investigation import Context
        body = {'evidence': entries, 'context': context}
        db.lock('research-case', identity)
        record = self.get(identity, db)
        old = db.execute('SELECT payload FROM research_events WHERE case_id=? AND event_id=?', (identity, event_id)).fetchone()
        if old:
            if json.loads(old[0])['digest'] != digest(body):
                raise Conflict('research_event_content_changed')
            return record
        if record['revision'] != expected_revision or record['lifecycle'] != 'OPEN':
            raise Conflict('investigation_changed_or_closed')
        from .investigation_reconciliation import check_scope
        scope = record.get('plan_scope', {})
        reusable = bool(entries) and context is None and scope.get('model_planned') and scope.get('input_fingerprint') == record['input_fingerprint']
        reusable = reusable and scope.get('checks') == check_scope(record) and not record.get('action_feedback') and not record.get('reconciliation_blockers')
        reusable = reusable and all(e['kind'] in ('observation', 'buyer_confirmation') and e['subject'] == record['product']['subject']
            and e['time'] == 'current' and e['certainty'] == 'asserted'
            and e['attribute'] in {c['attribute'] for c in record['checks'].values()} for e in entries)
        prior_scope = {'base_input_fingerprint': record['input_fingerprint'], 'checks': check_scope(record),
            'source_backend_fingerprint': record.get('source_backend_fingerprint')}
        from .investigation_questions import archive_questions
        archive_questions(record)
        from .purchase_workflow import merge_evidence
        record['evidence'] = merge_evidence(record['evidence'], entries)
        if context is not None:
            record['context'] = Context.model_validate(context).model_dump()
        contacts = {c['task_id']: c for c in record.get('goal_contacts', [])}
        for task in record['pending_tasks']:
            if task['status'] == 'AWAITING_REPLY' and task.get('goal_signature'):
                contacts[task['task_id']] = {k: task[k] for k in ('task_id', 'goal_signature', 'source_fingerprint')}
        record['goal_contacts'] = list(contacts.values())
        record.update(revision=record['revision'] + 1, turn=0, status='QUEUED', result_fresh=False, last_error=None, review_pending=False)
        record.pop('evidence_review_candidate', None)
        record.pop('evidence_review_transition', None)
        if reusable:
            record['evidence_review_candidate'] = prior_scope
        record['input_fingerprint'] = digest({k: record[k] for k in ('intent', 'product', 'evidence', 'context')})
        record['pending_tasks'] = []
        record['assertions'] = []
        self._write(db, record)
        db.execute('INSERT INTO research_events VALUES(?,?,?)', (identity, event_id, json.dumps({'digest': digest(body), 'at': now()})))
        self._queue(db, record, event_id)
        return record

    def resume(self, identity, revision, event_id, *, retry_not_dispatched=False):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', identity)
            record = self.get(identity)
            if record['revision'] != revision or record['lifecycle'] != 'OPEN' or record.get('paused'):
                raise Conflict('investigation_changed_or_closed')
            key = 'research_' + digest([record['case_id'], 'resume:' + event_id])[:32]
            if db.execute('SELECT 1 FROM research_jobs WHERE id=?', (key,)).fetchone():
                return record
            if retry_not_dispatched:
                safe = ('goal_model_budget_exhausted', 'goal_review_request_reserved', 'daily_goal_model_budget_exhausted', 'model_provider_backoff', 'architecture_provider_budget_exhausted')
                if record.get('last_error') not in safe or db.execute("SELECT 1 FROM research_requests WHERE run_id=? AND status IN ('STARTED','UNKNOWN','LATE_RESULT')", (identity,)).fetchone():
                    raise Conflict('prior_model_outcome_requires_reconciliation')
            uncertain=db.execute("SELECT 1 FROM research_requests WHERE run_id=? AND status IN ('STARTED','UNKNOWN','LATE_RESULT')",(identity,)).fetchone()
            from .investigation_questions import invalid_seller_drafts
            repair_question = record.get('purchase_goal_id') and not uncertain and (
                record.get('last_error') == 'seller_message_text_limit' or invalid_seller_drafts(record))
            if repair_question:
                record['seller_question_recovery'] = record['input_fingerprint']
            elif (record['status'] in ('RESPONSE_INCOMPLETE','NEEDS_REVIEW') or retry_not_dispatched) and not uncertain:
                from .runtime_history import expand_request
                from .investigation_reconciliation import parse_plan
                from .investigator import Investigator
                latest = db.execute('SELECT status,payload FROM research_requests WHERE run_id=? ORDER BY rowid DESC LIMIT 1', (identity,)).fetchone()
                prior = expand_request(db, json.loads(latest[1])) if latest else {}
                config = prior.get('config', {})
                revalidate = False
                if (latest and latest[0] in ('SUCCEEDED', 'REJECTED') and config.get('role') == 'planner'
                        and config.get('state_hash_version') == 2 and config.get('state_fingerprint') == Investigator.state_fingerprint(record)
                        and config.get('input_revision') == record['revision'] and config.get('turn') == record['turn']):
                    try:
                        _, repairs = parse_plan(prior.get('output', {}).get('data'), record)
                        revalidate = any(r['origin'] == 'unambiguous_parameter_nesting' for r in repairs)
                    except (ValueError, TypeError, KeyError):
                        pass
                if not revalidate:
                    count = db.execute('SELECT COUNT(*) FROM research_requests WHERE run_id=?', (identity,)).fetchone()[0]
                    required = 1 if record.get('review_pending') else 2
                    if count + required > record['limits']['model_requests']:
                        raise ValueError('investigation_model_budget_exhausted')
                    record['response_attempt'] = record.get('response_attempt', 0) + 1
                    if record.get('last_error'):
                        record['validation_feedback']=record['last_error']
            record.update(status='QUEUED', result_fresh=False, last_error=None)
            self._write(db, record)
            self._queue(db, record, 'resume:' + event_id)
        return record

    def pause(self, identity, revision, paused):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', identity)
            record = self.get(identity)
            if record['revision'] != revision or record['lifecycle'] != 'OPEN':
                raise Conflict('investigation_changed_or_closed')
            record.update(paused=paused, revision=revision + 1, result_fresh=False,
                status='PAUSED' if paused else 'QUEUED')
            self._write(db, record)
            db.execute("UPDATE research_jobs SET status='CANCELLED',lease_until=0 WHERE case_id=? AND status IN ('QUEUED','RUNNING')", (identity,))
            if not paused:
                self._queue(db, record, 'unpause:' + str(record['revision']))
        return record

    def claim(self, owner, lease_seconds=120, *, only_case=None):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            clock = db.clock()
            rows = db.execute("SELECT id,case_id,payload FROM research_jobs WHERE status='QUEUED' OR (status='RUNNING' AND lease_until<=?) ORDER BY rowid", (clock,)).fetchall()
            for identity, case_id, payload in rows:
                if only_case is not None and case_id != only_case:
                    continue
                if not db.lock('research-case', case_id, wait=False):
                    continue
                record = self.get(case_id)
                if record['lifecycle'] != 'OPEN' or record.get('paused'):
                    db.execute("UPDATE research_jobs SET status='CANCELLED' WHERE id=?", (identity,))
                    continue
                if db.execute("SELECT 1 FROM research_jobs WHERE case_id=? AND id<>? AND status='RUNNING' AND lease_until>?", (case_id, identity, clock)).fetchone():
                    continue
                row = db.execute(db.for_update('SELECT status,generation,lease_until FROM research_jobs WHERE id=?', skip_locked=True), (identity,)).fetchone()
                if not row or row[0] not in ('QUEUED', 'RUNNING') or row[0] == 'RUNNING' and row[2] > clock:
                    continue
                generation = row[1] + 1
                metadata = {**json.loads(payload), 'started_at': now()}
                db.execute("UPDATE research_jobs SET status='RUNNING',owner=?,generation=?,lease_until=?,payload=? WHERE id=?", (owner, generation, clock + lease_seconds, json.dumps(metadata), identity))
                db.execute("UPDATE research_jobs SET status='COALESCED' WHERE case_id=? AND id<>? AND status='QUEUED'", (case_id, identity))
                return {'execution_id': identity, 'run_id': case_id, 'owner': owner, 'generation': generation,
                    'revision': record['revision'], 'correlation': metadata.get('correlation', {}), 'queued_at': metadata.get('queued_at'),
                    'lease_recovery': metadata.get('lease_recovery')}
        return None

    def workflow_live(self, job, revision, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.workflow_live(job, revision, connection)
        return bool(db.execute("SELECT 1 FROM research_jobs j JOIN research_cases c ON c.id=j.case_id WHERE j.id=? AND j.owner=? AND j.generation=? AND j.status='RUNNING' AND j.lease_until>? AND c.input_revision=?",
            (job['execution_id'], job['owner'], job['generation'], db.clock(), revision)).fetchone())

    def heartbeat(self, job):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', job['run_id'])
            if not self.workflow_live(job, job['revision'], db):
                return False
            db.execute('UPDATE research_jobs SET lease_until=? WHERE id=?', (db.clock() + 120, job['execution_id']))
            return True

    def save(self, job, record, *, done=False):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', job['run_id'])
            if not self.workflow_live(job, record['revision'], db):
                return False
            self._write(db, record)
            if done:
                row = db.execute('SELECT payload FROM research_jobs WHERE id=?', (job['execution_id'],)).fetchone()
                metadata = {**json.loads(row[0]), 'finished_at': now(), 'case_status': record['status']}
                db.execute("UPDATE research_jobs SET status='SUCCEEDED',lease_until=0,payload=? WHERE id=?", (json.dumps(metadata), job['execution_id']))
        if done:
            from .traceroot_monitor import investigation_result
            investigation_result(record)
        return True

    def abandon(self, job):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', job['run_id'])
            row = db.execute("SELECT lease_until FROM research_jobs WHERE id=? AND owner=? AND generation=? AND status='RUNNING'",
                (job['execution_id'], job['owner'], job['generation'])).fetchone()
            if not row:
                return
            record = self.get(job['run_id'])
            valid = record['lifecycle'] == 'OPEN' and not record.get('paused') and record['revision'] == job['revision']
            if record.get('purchase_goal_id'):
                parent = db.execute('SELECT payload FROM purchase_goals WHERE id=?', (record['purchase_goal_id'],)).fetchone()
                parent = json.loads(parent[0]) if parent else {}
                valid = valid and parent.get('lifecycle') == 'OPEN' and parent.get('requirements_revision') == record.get('purchase_goal_requirements_revision')
            if row[0] <= db.clock() and valid:
                payload = json.loads(db.execute('SELECT payload FROM research_jobs WHERE id=?', (job['execution_id'],)).fetchone()[0])
                payload['lease_recovery'] = {'input_revision': record['revision'], 'input_fingerprint': record['input_fingerprint']}
                db.execute('UPDATE research_jobs SET payload=? WHERE id=? AND owner=? AND generation=?',
                    (json.dumps(payload), job['execution_id'], job['owner'], job['generation']))
                return
            db.execute("UPDATE research_jobs SET status='STALE',lease_until=0 WHERE id=? AND owner=? AND generation=? AND status='RUNNING'",
                (job['execution_id'], job['owner'], job['generation']))

    def workflow_get(self, run_id, key):
        with self.store.connect() as db:
            row = db.execute('SELECT status,payload FROM research_checkpoints WHERE run_id=? AND checkpoint_key=?', (run_id, key)).fetchone()
        return {**self.store.artifacts.unpack(json.loads(row[1])), 'status': row[0]} if row else None

    def workflow_put(self, job, revision, key, kind, status, payload, *, published=False):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', job['run_id'])
            if not self.workflow_live(job, revision, db):
                return False
            db.execute('INSERT INTO research_checkpoints VALUES(?,?,?,?,?) ON CONFLICT(run_id,checkpoint_key) DO UPDATE SET kind=excluded.kind,status=excluded.status,payload=excluded.payload',
                (job['run_id'], key, kind, status, json.dumps(payload)))
        return True

    def audit(self, job, tool, inputs, output=None, status='STARTED'):
        from .observability import correlation, emit
        identity = 'research_call_' + uuid4().hex
        with self.store.connect() as db:
            db.execute('INSERT INTO research_audit VALUES(?,?,?,?,?)', (identity, job['run_id'], tool, status,
                json.dumps({'at': now(), 'execution_id': job['execution_id'], 'input': inputs, 'output': output,
                    'correlation': correlation()})))
        emit('audit.recorded', case_id=job['run_id'], job_id=job['execution_id'], tool=tool, status=status,
            source_call_id=identity, generation=job['generation'], revision=job['revision'])
        return identity

    def finish_model(self, identity, output, status):
        from .observability import emit
        with self.store.connect() as db:
            row = db.execute('SELECT payload FROM research_audit WHERE id=?', (identity,)).fetchone()
            if row:
                payload = json.loads(row[0])
                payload.update(output=output, finished_at=now())
                db.execute('UPDATE research_audit SET status=?,payload=? WHERE id=?', (status, json.dumps(payload), identity))
        emit('tool.finished', source_call_id=identity, status=status)

    def reserve(self, job, key, messages, config, *, legacy_keys=()):
        from .runtime_history import put, expand_request
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('research-case', job['run_id'])
            if not self.workflow_live(job, job['revision'], db):
                raise Conflict('stale_investigation_worker')
            matches = []
            for request_key, status, payload in db.execute('SELECT request_key,status,payload FROM research_requests WHERE run_id=? ORDER BY rowid DESC', (job['run_id'],)).fetchall():
                prior = expand_request(db, json.loads(payload))
                if request_key in (key, *legacy_keys) or config.get('slot') and config['slot'] == prior.get('config', {}).get('slot'):
                    matches.append({'request_key': request_key, 'status': status, **prior})
            if matches:
                uncertain = [r for r in matches if r['status'] not in ('SUCCEEDED', 'REJECTED') or not r.get('output', {}).get('data')]
                return False, (uncertain or matches)[0]
            record = self.get(job['run_id'])
            count = db.execute('SELECT COUNT(*) FROM research_requests WHERE run_id=?', (job['run_id'],)).fetchone()[0]
            if count >= record['limits']['model_requests']:
                raise ValueError('investigation_model_budget_exhausted')
            if config.get('role') == 'planner' and count + 1 >= record['limits']['model_requests']:
                raise ValueError('investigation_model_budget_review_reserved')
            from .observability import correlation
            payload = {'input_ref': put(db, {'messages': messages, 'config': config}), 'at': now(), 'correlation': correlation()}
            db.execute('INSERT INTO research_requests VALUES(?,?,?,?)', (job['run_id'], key, 'STARTED', json.dumps(payload)))
            return True, {'request_key': key, **expand_request(db, payload)}

    def receipt(self, job, key, status, output):
        from .observability import emit
        with self.store.connect() as db:
            row = db.execute('SELECT payload FROM research_requests WHERE run_id=? AND request_key=?', (job['run_id'], key)).fetchone()
            payload = json.loads(row[0])
            payload.update(output=output, finished_at=now())
            if not self.workflow_live(job, job['revision'], db):
                status = 'LATE_RESULT'
            db.execute('UPDATE research_requests SET status=?,payload=? WHERE run_id=? AND request_key=?', (status, json.dumps(payload), job['run_id'], key))
        emit('model.receipt_saved', case_id=job['run_id'], job_id=job['execution_id'], status=status,
            source_call_id=key, provider_request_id=output.get('provider_request_id'))

    def trace(self, identity):
        from .runtime_history import expand_request
        self.get(identity)
        with self.store.connect() as db:
            calls = [{'call_id': r[0], 'tool': r[1], 'status': r[2], **json.loads(r[3])} for r in db.execute('SELECT id,tool,status,payload FROM research_audit WHERE run_id=? ORDER BY rowid', (identity,))]
            requests = [{'request_key': r[0], 'status': r[1], **expand_request(db, json.loads(r[2]))} for r in db.execute('SELECT request_key,status,payload FROM research_requests WHERE run_id=? ORDER BY rowid', (identity,))]
            return {'calls': calls, 'model_requests': requests}

    def snapshots(self, identity, sequence=None):
        from .runtime_history import get
        self.get(identity)
        with self.store.connect() as db:
            rows = db.execute('SELECT sequence,payload FROM research_snapshots WHERE case_id=? ORDER BY sequence', (identity,)).fetchall()
            if sequence is None:
                return [{'sequence': row[0], **json.loads(row[1])} for row in rows]
            for seq, payload in rows:
                if seq == sequence:
                    metadata = json.loads(payload)
                    return {'sequence': seq, **metadata, 'state': get(db, metadata['state_ref'])}
        raise KeyError(sequence)
