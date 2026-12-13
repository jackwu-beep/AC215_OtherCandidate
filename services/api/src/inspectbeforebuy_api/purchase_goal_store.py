import json
import os
from contextlib import contextmanager
from datetime import datetime

from contracts.purchase_goals import CreateGoal

from .agent.tools import digest
from .tracking_store import Conflict, now


def active_goal_limit():
    return max(1,min(20,int(os.getenv('IBB_GOAL_MAX_ACTIVE','3'))))


class GoalRepository:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.lock('schema', 'purchase-goals-v1')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS purchase_goals(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,requirements_revision INTEGER NOT NULL,status TEXT NOT NULL,
                    next_due REAL NOT NULL,last_dispatched REAL NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_events(goal_id TEXT,event_id TEXT,digest TEXT NOT NULL,
                    payload TEXT NOT NULL,PRIMARY KEY(goal_id,event_id));
                CREATE TABLE IF NOT EXISTS purchase_goal_candidates(id TEXT PRIMARY KEY,goal_id TEXT NOT NULL,
                    case_id TEXT,requirements_revision INTEGER NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_jobs(id TEXT PRIMARY KEY,goal_id TEXT NOT NULL,
                    candidate_id TEXT,kind TEXT NOT NULL,status TEXT NOT NULL,generation INTEGER NOT NULL,
                    owner TEXT,lease_until REAL NOT NULL,requirements_revision INTEGER NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_requests(id TEXT PRIMARY KEY,goal_id TEXT NOT NULL,
                    status TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_owners(owner_id TEXT PRIMARY KEY,last_dispatched REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_preferences(owner_id TEXT,category TEXT,
                    revision INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(owner_id,category));
                CREATE TABLE IF NOT EXISTS purchase_goal_notices(id TEXT PRIMARY KEY,goal_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_preference_events(owner_id TEXT,category TEXT,event_id TEXT,
                    digest TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(owner_id,category,event_id));
                CREATE TABLE IF NOT EXISTS purchase_goal_drafts(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_workers(id TEXT PRIMARY KEY,seen REAL NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_provider_backoff(id TEXT PRIMARY KEY,until_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_experiences(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,goal_id TEXT NOT NULL,version INTEGER NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_experience_events(owner_id TEXT NOT NULL,event_id TEXT NOT NULL,digest TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(owner_id,event_id));
                CREATE TABLE IF NOT EXISTS purchase_goal_contexts(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,goal_id TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_handoffs(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,goal_id TEXT NOT NULL,candidate_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS purchase_goal_navigation_events(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,goal_id TEXT NOT NULL,candidate_id TEXT NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL);
            ''')

    @contextmanager
    def locked_goal(self, identity):
        # Only lock acquisition can restart. Never replay the caller's transaction.
        for attempt in range(2):
            acquired = False
            try:
                with self.store.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.lock('purchase-goal', identity)
                    acquired = True
                    yield db
                return
            except Exception as error:
                if acquired or attempt or getattr(error, 'pgcode', None) != '55P03':
                    raise

    def get(self, owner, identity, db=None):
        if db is None:
            with self.store.connect() as conn:
                return self.get(owner, identity, conn)
        row = db.execute('SELECT payload FROM purchase_goals WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
        if row is None:
            raise KeyError('purchase_goal_not_found')
        return json.loads(row[0])

    def list(self, owner):
        with self.store.connect() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goals WHERE owner_id=? ORDER BY rowid DESC', (owner,))]

    def write(self, db, goal):
        db.execute('UPDATE purchase_goals SET revision=?,requirements_revision=?,status=?,next_due=?,payload=? WHERE id=? AND owner_id=?',
            (goal['revision'], goal['requirements_revision'], goal['lifecycle'], goal['next_due'], json.dumps(goal), goal['goal_id'], goal['owner_id']))

    def event(self, db, goal, event_id, body):
        old = db.execute('SELECT digest FROM purchase_goal_events WHERE goal_id=? AND event_id=?', (goal['goal_id'], event_id)).fetchone()
        if old:
            if old[0] != digest(body):
                raise Conflict('goal_event_content_changed')
            return False
        db.execute('INSERT INTO purchase_goal_events VALUES(?,?,?,?)', (goal['goal_id'], event_id, digest(body), json.dumps({'at': now(), 'body': body})))
        return True

    def enqueue(self, db, goal, kind, key, *, candidate_id=None, payload=None):
        # A queued ranking reads the full current goal when it runs. Never fold work
        # into a running job, which may already have read its inputs.
        if kind == 'RANK' and candidate_id is None and not payload:
            pending = db.execute(
                "SELECT id FROM purchase_goal_jobs WHERE goal_id=? AND requirements_revision=? "
                "AND kind='RANK' AND status='QUEUED' AND candidate_id IS NULL LIMIT 1",
                (goal['goal_id'], goal['requirements_revision'])).fetchone()
            if pending:
                return pending[0]
        identity = 'gj_' + digest([goal['goal_id'], goal['requirements_revision'], kind, key])[:32]
        payload = dict(payload or {})
        payload.setdefault('_queued_at', db.clock())
        if kind in ('PLAN', 'SEARCH','REFINE'):
            payload['_strategy_revision'] = goal.get('strategy_revision', 1)
        db.execute('INSERT INTO purchase_goal_jobs VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING',
            (identity, goal['goal_id'], candidate_id, kind, 'QUEUED', 0, None, 0, goal['requirements_revision'], json.dumps(payload)))
        return identity

    def notice(self, db, goal, reason, text):
        identity = digest([goal['goal_id'], goal['requirements_revision'], reason, text])
        db.execute('INSERT INTO purchase_goal_notices VALUES(?,?,?,?) ON CONFLICT(id) DO NOTHING',
            (identity, goal['goal_id'], goal['owner_id'], json.dumps({'reason': reason, 'text': text, 'at': now()})))

    def create(self, owner, data):
        data = CreateGoal.model_validate(data).model_dump()
        identity = 'pg_' + digest([owner, data['event_id']])[:32]
        with self.locked_goal(identity) as db:
            old = db.execute('SELECT payload FROM purchase_goals WHERE id=?', (identity,)).fetchone()
            if old:
                goal = json.loads(old[0])
                if goal['creation_digest'] != digest(data):
                    event = db.execute('SELECT payload FROM purchase_goal_events WHERE goal_id=? AND event_id=?', (identity, data['event_id'])).fetchone()
                    if not event or CreateGoal.model_validate(json.loads(event[0])['body']).model_dump() != data:
                        raise Conflict('goal_event_content_changed')
                return goal
            db.lock('goal-owner', owner)
            if db.execute("SELECT COUNT(*) FROM purchase_goals WHERE owner_id=? AND status IN ('OPEN','PAUSED')", (owner,)).fetchone()[0] >= active_goal_limit():
                raise ValueError('active_goal_limit_reached')
            goal = {**data, 'goal_id': identity, 'owner_id': owner, 'revision': 1, 'requirements_revision': 1,
                'creation_digest': digest(data), 'created_at': now(), 'lifecycle': 'OPEN', 'phase': 'PLANNING',
                'plan': None, 'next_due': 0, 'last_progress_at': now(), 'search_count': 0, 'detail_count': 0,
                'last_error': None, 'recommendations': [], 'is_simulated': data['is_simulated']}
            from .goal_freshness import deadline_policy
            goal['freshness_policy'] = deadline_policy(goal, db.clock())
            goal.update(strategy_revision=1, strategy_history=[], plan_strategy_revision=0)
            goal['preference_context'] = self.preference_context(db, owner, data)
            from .goal_memory import GoalMemory
            goal['experience_context'] = GoalMemory(self).context(owner, goal, db=db)
            goal['experience_context_initialized'] = goal['category'] != 'unknown'
            db.execute('INSERT INTO purchase_goals VALUES(?,?,?,?,?,?,?,?)',
                (identity, owner, 1, 1, 'OPEN', 0, 0, json.dumps(goal)))
            db.execute('INSERT INTO purchase_goal_owners VALUES(?,?) ON CONFLICT(owner_id) DO NOTHING', (owner, 0))
            self.event(db, goal, data['event_id'], data)
            self.enqueue(db, goal, 'PLAN', 'initial')
        return goal

    def mutate(self, owner, identity, event_id, revision, body, transform):
        with self.locked_goal(identity) as db:
            goal = self.get(owner, identity, db)
            if not self.event(db, goal, event_id, body):
                return goal
            if goal['revision'] != revision:
                raise Conflict('purchase_goal_changed')
            transform(db, goal)
            goal['revision'] += 1
            self.write(db, goal)
        return goal

    def change(self, owner, identity, event_id, revision, request, requirements, *, changes=None):
        from contracts.investigation import Intent
        intent = Intent(use=request[:1500], requirements=requirements)
        body = {'request': request, 'requirements': intent.model_dump()['requirements']}
        if changes:
            if not set(changes) <= {'soft_preferences', 'deadline_at', 'beneficiary', 'beneficiary_id', 'budget_scope', 'delivery_postal_code', 'search_query','conditions_confirmed','purchase_notes','category'}:
                raise ValueError('unsupported_goal_input_change')
            body['changes'] = changes
        def transform(db, goal):
            if goal['lifecycle'] not in ('OPEN','PAUSED'):
                raise Conflict('purchase_goal_closed')
            from .goal_scope import search_key
            reuse=bool(changes and changes.get('conditions_confirmed') and search_key(changes.get('search_query'))==search_key(goal.get('search_query')))
            goal.update(previous_category=goal['category'], request=request, requirements=body['requirements'], requirements_revision=goal['requirements_revision'] + 1,
                plan=None, intent=None, recommendations=[], phase='PLANNING', last_error=None)
            if changes:
                goal.update(changes)
                if 'deadline_at' in changes:
                    from .goal_freshness import deadline_policy
                    goal['freshness_policy'] = deadline_policy(goal, db.clock())
            db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE goal_id=? AND status IN ('QUEUED','RUNNING')", (identity,))
            if goal['lifecycle']=='OPEN':
                self.enqueue(db, goal, 'PLAN', event_id,payload={'reuse_discovery':reuse})
            else:
                goal['phase']='PAUSED'
        return self.mutate(owner, identity, event_id, revision, body, transform)

    def candidates(self, owner, identity):
        self.get(owner, identity)
        with self.store.connect() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=? ORDER BY rowid', (identity,))]

    def candidate(self, owner, identity, candidate_id):
        self.get(owner, identity)
        with self.store.connect() as db:
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=? AND goal_id=?', (candidate_id, identity)).fetchone()
        if not row:
            raise KeyError('goal_candidate_not_found')
        return json.loads(row[0])

    def admitted(self, db, goal):
        return [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (goal['goal_id'],))
            if (c := json.loads(r[0])).get('admitted') or c.get('case_id')]

    def admit(self, db, goal, candidate):
        if candidate.get('admitted') or candidate.get('case_id'):
            return
        if len(self.admitted(db, goal)) >= goal['limits']['investigations']:
            raise ValueError('goal_investigation_budget_exhausted')
        candidate.update(admitted=True, admitted_at=now())

    def expand(self, owner, identity, event_id, revision, limits):
        from contracts.purchase_goals import GoalLimits
        limits = GoalLimits.model_validate(limits).model_dump()
        def apply(db, goal):
            if goal['lifecycle'] != 'OPEN':
                raise Conflict('purchase_goal_closed')
            current = GoalLimits.model_validate(goal['limits']).model_dump()
            if any(limits[k] < current[k] for k in limits):
                raise ValueError('goal_allowance_cannot_decrease')
            goal.update(limits=limits, last_error=None, phase='INVESTIGATING')
            self.enqueue(db, goal, 'RANK', ['allowance', event_id])
        return self.mutate(owner, identity, event_id, revision, {'limits': limits}, apply)

    def replan(self, db, goal, reason, event_id):
        history = goal.setdefault('strategy_history', [])
        if len(history) >= goal['limits'].get('strategy_changes', 2):
            raise ValueError('goal_strategy_budget_exhausted')
        if goal['lifecycle'] != 'OPEN' or goal['phase'] == 'NEEDS_INPUT':
            raise Conflict('goal_strategy_not_actionable')
        for status, payload in db.execute('SELECT status,payload FROM purchase_goal_requests WHERE goal_id=?', (goal['goal_id'],)):
            config = json.loads(payload)['config']
            if status in ('STARTED', 'UNKNOWN') and config.get('role') == 'goal':
                raise Conflict('goal_prior_model_outcome_unknown')
        previous = goal.get('plan')
        history.append({'strategy_revision': goal.get('strategy_revision', 1), 'requirements_revision': goal['requirements_revision'],
            'reason': reason, 'at': now(), 'queries': (previous or {}).get('queries', [])})
        goal.update(previous_plan=previous, plan=None, strategy_revision=goal.get('strategy_revision', 1) + 1,
            strategy_reason=reason, phase='PLANNING', last_error=None)
        db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE goal_id=? AND kind IN ('PLAN','SEARCH','REFINE','RANK') AND status IN ('QUEUED','RUNNING')", (goal['goal_id'],))
        self.enqueue(db, goal, 'PLAN', ['strategy', event_id, goal['strategy_revision']])

    def claim(self, worker, *, job_id=None, max_active=4, per_owner=2, lease_seconds=120, provider_configs=None, include_simulated=True):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('goal-admission', 'global')
            clock = db.clock()
            active = db.execute("SELECT j.goal_id,g.owner_id,j.candidate_id,j.kind FROM purchase_goal_jobs j JOIN purchase_goals g ON j.goal_id=g.id WHERE j.status='RUNNING' AND j.lease_until>?", (clock,)).fetchall()
            if len(active) >= max_active:
                return None
            rows = db.execute("SELECT j.id,j.goal_id,j.candidate_id,j.kind,j.generation,j.requirements_revision,j.payload,g.owner_id FROM purchase_goal_jobs j JOIN purchase_goals g ON j.goal_id=g.id JOIN purchase_goal_owners o ON o.owner_id=g.owner_id WHERE (j.status='QUEUED' OR (j.status='RUNNING' AND j.lease_until<=?)) AND g.status='OPEN' "
                + ('AND j.id=? ' if job_id else '') + 'ORDER BY o.last_dispatched,g.last_dispatched,j.rowid', (clock, job_id) if job_id else (clock,)).fetchall()
            for identity, goal_id, candidate_id, kind, generation, version, raw, owner in rows:
                goal = self.get(owner, goal_id, db)
                if not include_simulated and goal.get('is_simulated'):
                    continue
                roles = ('goal',) if kind in ('PLAN','REFINE') else ('planner', 'reviewer') if kind == 'INVESTIGATE' else ()
                if provider_configs and any(self.backoff_until(db, provider_configs[r]) > clock for r in roles):
                    continue
                if goal.get('deadline_at') and datetime.fromisoformat(goal['deadline_at'].replace('Z', '+00:00')).timestamp() <= clock:
                    from .goal_supervision import summary
                    candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (goal_id,))]
                    goal['final_summary'] = summary(goal, candidates, clock, 'final')
                    goal.update(lifecycle='EXPIRED', phase='CLOSED', recommendations=[], revision=goal['revision'] + 1)
                    self.write(db, goal)
                    db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE goal_id=? AND status IN ('QUEUED','RUNNING')", (goal_id,))
                    self.notice(db, goal, 'deadline', 'The decision deadline has arrived. No further automatic work will start.')
                    continue
                if goal['requirements_revision'] != version:
                    db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED' WHERE id=?", (identity,))
                    continue
                if sum(a[1] == owner for a in active) >= per_owner or sum(a[0] == goal_id for a in active) >= 2:
                    continue
                if kind == 'INVESTIGATE' and sum(a[0] == goal_id and a[3] == 'INVESTIGATE' for a in active) >= goal['limits'].get('parallel_investigations', 2):
                    continue
                if candidate_id and any(a[2] == candidate_id for a in active):
                    continue
                db.execute("UPDATE purchase_goal_jobs SET status='RUNNING',owner=?,generation=?,lease_until=? WHERE id=?",
                    (worker, generation + 1, clock + lease_seconds, identity))
                db.execute('UPDATE purchase_goal_owners SET last_dispatched=? WHERE owner_id=?', (clock, owner))
                db.execute('UPDATE purchase_goals SET last_dispatched=? WHERE id=?', (clock, goal_id))
                return {'job_id': identity, 'goal_id': goal_id, 'candidate_id': candidate_id, 'kind': kind, 'owner': worker,
                    'owner_id': owner, 'generation': generation + 1, 'requirements_revision': version, 'payload': json.loads(raw),
                    'strategy_revision': json.loads(raw).get('_strategy_revision', 1),
                    'candidate_version': json.loads(db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (candidate_id,)).fetchone()[0])['version'] if candidate_id else None}
        return None

    def live(self, db, job):
        current = bool(db.execute("SELECT 1 FROM purchase_goal_jobs j JOIN purchase_goals g ON g.id=j.goal_id WHERE j.id=? AND j.owner=? AND j.generation=? AND j.status='RUNNING' AND j.lease_until>? AND g.status='OPEN' AND g.requirements_revision=?",
            (job['job_id'], job['owner'], job['generation'], db.clock(), job['requirements_revision'])).fetchone())
        if current and job.get('candidate_version') is not None:
            row = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (job['candidate_id'],)).fetchone()
            current = bool(row and json.loads(row[0])['version'] == job['candidate_version'])
        if current:
            goal = self.get(job['owner_id'], job['goal_id'], db)
            current = not goal.get('deadline_at') or datetime.fromisoformat(goal['deadline_at'].replace('Z', '+00:00')).timestamp() > db.clock()
            if job['kind'] in ('PLAN', 'SEARCH','REFINE'):
                current = current and job.get('strategy_revision', 1) == goal.get('strategy_revision', 1)
        return current

    def abandon(self, job):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT lease_until FROM purchase_goal_jobs WHERE id=? AND owner=? AND generation=? AND status='RUNNING'",
                (job['job_id'], job['owner'], job['generation'])).fetchone()
            if not row:
                return
            goal = self.get(job['owner_id'], job['goal_id'], db)
            valid = goal['lifecycle'] == 'OPEN' and goal['requirements_revision'] == job['requirements_revision']
            valid = valid and (not goal.get('deadline_at') or datetime.fromisoformat(goal['deadline_at'].replace('Z', '+00:00')).timestamp() > db.clock())
            if job['kind'] in ('PLAN', 'SEARCH','REFINE'):
                valid = valid and job.get('strategy_revision', 1) == goal.get('strategy_revision', 1)
            if job.get('candidate_version') is not None:
                candidate = db.execute('SELECT payload FROM purchase_goal_candidates WHERE id=?', (job['candidate_id'],)).fetchone()
                valid = valid and bool(candidate and json.loads(candidate[0])['version'] == job['candidate_version'])
            if row[0] <= db.clock() and valid:
                return
            db.execute("UPDATE purchase_goal_jobs SET status='CANCELLED',lease_until=0 WHERE id=? AND owner=? AND generation=? AND status='RUNNING'",
                (job['job_id'], job['owner'], job['generation']))

    def is_live(self, job):
        with self.store.connect() as db:
            return self.live(db, job)

    def heartbeat(self, job):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self.live(db, job):
                return False
            db.execute('UPDATE purchase_goal_jobs SET lease_until=? WHERE id=?', (db.clock() + 120, job['job_id']))
            return True

    def finish(self, job, transform=None):
        with self.locked_goal(job['goal_id']) as db:
            if not self.live(db, job):
                return False
            goal = self.get(job['owner_id'], job['goal_id'], db)
            def progress():
                candidates = [json.loads(row[0]) for row in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=? ORDER BY rowid', (goal['goal_id'],))]
                return digest([goal.get('plan'), goal.get('intent'), goal['recommendations'],
                    [{k: c.get(k) for k in ('candidate_id', 'version', 'status', 'result', 'result_invalidated')} for c in candidates]])
            before = progress()
            previous_attention = (goal.get('phase'), goal.get('last_error'))
            if transform:
                transform(db, goal)
            goal['revision'] += 1
            if before != progress():
                goal['last_progress_at'] = now()
            self.write(db, goal)
            db.execute("UPDATE purchase_goal_jobs SET status='SUCCEEDED',lease_until=0 WHERE id=?", (job['job_id'],))
        from .traceroot_monitor import capture
        phase = goal.get('phase')
        needs_attention = phase == 'NEEDS_ATTENTION' and (phase, goal.get('last_error')) != previous_attention
        capture('monitor.goal_result', 'INFO', {'case_status': phase if needs_attention else None,
                                               'error_code': goal.get('last_error'),
                                               'status': phase, 'recommendations': len(goal.get('recommendations') or ())})
        return True

    def reserve_request(self, job, slot, messages, config):
        identity = 'gr_' + digest([job['goal_id'], slot])
        with self.locked_goal(job['goal_id']) as db:
            if not self.live(db, job):
                raise Conflict('stale_goal_job')
            old = db.execute('SELECT status,payload FROM purchase_goal_requests WHERE id=?', (identity,)).fetchone()
            if old:
                return identity, {'status': old[0], **json.loads(old[1])}
            db.lock('goal-provider', self.provider_key(config))
            if self.backoff_until(db, config) > db.clock():
                from .llm import ModelError
                raise ModelError('model_provider_backoff')
            goal = self.get(job['owner_id'], job['goal_id'], db)
            count = db.execute('SELECT COUNT(*) FROM purchase_goal_requests WHERE goal_id=?', (job['goal_id'],)).fetchone()[0]
            if count >= goal['limits']['model_requests']:
                raise ValueError('goal_model_budget_exhausted')
            if config.get('role') == 'planner':
                previous = [json.loads(r[0])['config'] for r in db.execute('SELECT payload FROM purchase_goal_requests WHERE goal_id=?', (job['goal_id'],))]
                outstanding = {r.get('candidate_id') for r in previous if r.get('role') == 'planner'
                    and r.get('requirements_revision') == goal['requirements_revision'] and r.get('candidate_id')}
                candidates = [json.loads(r[0]) for r in db.execute('SELECT payload FROM purchase_goal_candidates WHERE goal_id=?', (job['goal_id'],))]
                outstanding -= {c['candidate_id'] for c in candidates if c['requirements_revision'] == goal['requirements_revision']
                    and not c.get('result_invalidated') and c.get('result_fresh') and ((c.get('result') or {}).get('coverage_reviewed')
                        or c.get('status') in ('COMPLETE', 'EXHAUSTED') and (c.get('result') or {}).get('suitability') == 'UNSUITABLE')}
                outstanding.add(job.get('candidate_id') or job['job_id'])
                if goal['limits']['model_requests'] - count - 1 < len(outstanding):
                    raise ValueError('goal_review_request_reserved')
            db.lock('goal-daily-budget', 'provider')
            from .goal_quota import daily_remaining
            if not daily_remaining(db,job['owner_id'],db.clock()):
                raise ValueError('daily_goal_model_budget_exhausted')
            db.execute('INSERT INTO purchase_goal_requests VALUES(?,?,?,?)',
                (identity, job['goal_id'], 'STARTED', json.dumps({'messages': messages, 'config': config, 'reserved_at': now()})))
        return identity, None

    @staticmethod
    def provider_key(config):
        return digest([config.get(k) for k in ('provider', 'base_url', 'model')])

    def backoff_until(self, db, config):
        row = db.execute('SELECT until_at FROM purchase_goal_provider_backoff WHERE id=?', (self.provider_key(config),)).fetchone()
        return row[0] if row else 0

    def defer_provider(self, config, seconds=300):
        key = self.provider_key(config)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE'); db.lock('goal-provider', key)
            until = max(self.backoff_until(db, config), db.clock() + seconds)
            db.execute('INSERT INTO purchase_goal_provider_backoff VALUES(?,?) ON CONFLICT(id) DO UPDATE SET until_at=excluded.until_at', (key, until))
        return until

    def receipt(self, identity, status, value):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('goal-request', identity)
            row = db.execute('SELECT status,payload FROM purchase_goal_requests WHERE id=?', (identity,)).fetchone()
            if row and row[0] == 'STARTED':
                payload = {**json.loads(row[1]), 'output': value, 'finished_at': now()}
                db.execute('UPDATE purchase_goal_requests SET status=?,payload=? WHERE id=?', (status, json.dumps(payload), identity))

    def requests(self, owner, identity):
        self.get(owner, identity)
        with self.store.connect() as db:
            return [{'request_id': r[0], 'status': r[1], **json.loads(r[2])} for r in db.execute('SELECT id,status,payload FROM purchase_goal_requests WHERE goal_id=? ORDER BY rowid', (identity,))]

    def preferences(self, owner, category=None):
        with self.store.connect() as db:
            rows = db.execute('SELECT category,revision,payload FROM purchase_goal_preferences WHERE owner_id=?', (owner,)).fetchall()
        values = [{'category': c, 'revision': v, **json.loads(p)} for c, v, p in rows]
        return [v for v in values if category is None or v['category'] == category]

    def preference_context(self, db, owner, goal):
        values = []
        for key, revision, payload in db.execute('SELECT category,revision,payload FROM purchase_goal_preferences WHERE owner_id=?', (owner,)):
            value = json.loads(payload)
            category = value.get('category', key)
            person = value.get('beneficiary_id')
            scope = goal['beneficiary'] == 'self' and person is None or goal['beneficiary'] == 'other' and goal.get('beneficiary_id') and person == goal['beneficiary_id']
            if scope and value['text'].strip() and goal['category'] in ('unknown', category):
                values.append({'category': category, 'revision': revision, 'text': value['text'], 'beneficiary_id': person,
                    'source_quote': value.get('source_quote'), 'source': 'explicit_user_edit'})
        return values

    def preference(self, owner, category, revision, text, event_id, *, beneficiary_id=None, source_quote=None):
        key = category + '__' + digest(beneficiary_id)[:16] if beneficiary_id else category
        signature = digest([text, beneficiary_id, source_quote])
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('goal-preference', digest([owner, key]))
            event = db.execute('SELECT digest,payload FROM purchase_goal_preference_events WHERE owner_id=? AND category=? AND event_id=?', (owner, key, event_id)).fetchone()
            if event:
                if event[0] != signature:
                    raise Conflict('preference_event_content_changed')
                return json.loads(event[1])
            row = db.execute('SELECT revision,payload FROM purchase_goal_preferences WHERE owner_id=? AND category=?', (owner, key)).fetchone()
            old = json.loads(row[1]) if row else {}
            if old.get('event_id') == event_id:
                if old['text'] != text:
                    raise Conflict('preference_event_content_changed')
                return {'category': category, 'revision': row[0], **old}
            if (row[0] if row else 0) != revision:
                raise Conflict('preference_changed')
            value = {'text': text, 'event_id': event_id, 'updated_at': now(), 'source': 'explicit_user_edit',
                'category': category, 'beneficiary_id': beneficiary_id, 'source_quote': source_quote,
                'history': [*old.get('history', []), {'revision': row[0], 'text': old['text']}] if row else []}
            db.execute('INSERT INTO purchase_goal_preferences VALUES(?,?,?,?) ON CONFLICT(owner_id,category) DO UPDATE SET revision=excluded.revision,payload=excluded.payload',
                (owner, key, revision + 1, json.dumps(value)))
            result = {'category': category, 'revision': revision + 1, **value}
            db.execute('INSERT INTO purchase_goal_preference_events VALUES(?,?,?,?,?)', (owner, key, event_id, signature, json.dumps(result)))
        return result

    def notices(self, owner):
        with self.store.connect() as db:
            return [{'id': i, 'goal_id': g, **json.loads(p)} for i, g, p in db.execute('SELECT id,goal_id,payload FROM purchase_goal_notices WHERE owner_id=? ORDER BY rowid DESC', (owner,))]
