from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time

from ..cache_usage import cache_fields


NANO = 1_000_000_000
HARD = 10 * NANO
SOFT = 8 * NANO
SMOKE = 30_000_000
CACHE_PROBE = 30_000_000
MODEL = 'deepseek-ai/deepseek-v4.1-flash-maas'
PRICES = {'input_nano': 300, 'output_nano': 1200}


class BudgetError(ValueError):
    pass


def utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


class EvalBudget:
    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = Path(path).resolve(), clock

    @contextmanager
    def connect(self):
        if not self.path.is_file():
            raise BudgetError('evaluation_campaign_not_initialized')
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=20)
        try:
            with db:
                db.executescript('''
                    CREATE TABLE IF NOT EXISTS campaign(id INTEGER PRIMARY KEY CHECK(id=1),
                        created REAL NOT NULL,not_before REAL NOT NULL,formal_enabled INTEGER NOT NULL DEFAULT 0,
                        halted INTEGER NOT NULL DEFAULT 0,policy TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY,phase TEXT NOT NULL,label TEXT NOT NULL,
                        status TEXT NOT NULL,ceiling INTEGER NOT NULL,charged INTEGER,created REAL NOT NULL,
                        finished REAL,request_id TEXT,usage TEXT,error TEXT);
                    CREATE TABLE IF NOT EXISTS reviews(identity TEXT PRIMARY KEY,verdict TEXT NOT NULL,note TEXT NOT NULL,updated REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS results(identity TEXT PRIMARY KEY,task_id TEXT NOT NULL,phase TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS images(identity TEXT PRIMARY KEY,sha256 TEXT NOT NULL,path TEXT NOT NULL,
                        verdict TEXT NOT NULL DEFAULT 'pending',note TEXT NOT NULL DEFAULT '',updated REAL NOT NULL);
                ''')
                if 'screening_enabled' not in {r[1] for r in db.execute('PRAGMA table_info(campaign)')}:
                    db.execute('ALTER TABLE campaign ADD COLUMN screening_enabled INTEGER NOT NULL DEFAULT 0')
                    db.commit()
                db.execute('BEGIN IMMEDIATE')
                policy = json.dumps({'hard_nano': HARD, 'soft_nano': SOFT, 'smoke_nano': SMOKE,
                    'smoke_calls': 3, 'provider': 'vertex', 'model': MODEL, **PRICES}, sort_keys=True)
                row = db.execute('SELECT policy FROM campaign WHERE id=1').fetchone()
                if row and row[0] != policy:
                    raise BudgetError('evaluation_budget_policy_changed')
                if not row:
                    now = self.clock()
                    db.execute('INSERT INTO campaign(id,created,not_before,policy) VALUES(1,?,?,?)',
                        (now, now + 10 * 3600, policy))
        finally:
            db.close()
        return self.status()

    def _campaign(self, db):
        row = db.execute('SELECT * FROM campaign WHERE id=1').fetchone()
        expected = {'hard_nano': HARD, 'soft_nano': SOFT, 'smoke_nano': SMOKE,
            'smoke_calls': 3, 'provider': 'vertex', 'model': MODEL, **PRICES}
        if not row or json.loads(row['policy']) != expected:
            raise BudgetError('evaluation_budget_policy_changed')
        return row

    def status(self):
        with self.connect() as db:
            campaign = self._campaign(db)
            rows = [dict(r) for r in db.execute('SELECT * FROM requests ORDER BY id')]
        charged = sum(r['charged'] or 0 for r in rows)
        held = sum(r['ceiling'] for r in rows if r['charged'] is None)
        return {'hard_limit_usd': 10, 'automatic_stop_usd': 8, 'smoke_limit_usd': .03,
            'charged_usd': charged / NANO, 'reserved_usd': held / NANO,
            'committed_usd': (charged + held) / NANO, 'remaining_usd': max(0, HARD - charged - held) / NANO,
            'created_at': utc(campaign['created']), 'formal_not_before': utc(campaign['not_before']),
            'formal_enabled': bool(campaign['formal_enabled']), 'halted': bool(campaign['halted']),
            'screening_enabled': bool(campaign['screening_enabled']) if 'screening_enabled' in campaign.keys() else False,
            'requests': [{**r, 'usage': json.loads(r['usage']) if r['usage'] else None} for r in rows]}

    def arm(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            campaign = self._campaign(db)
            if self.clock() < campaign['not_before']:
                raise BudgetError('formal_evaluation_ten_hour_hold')
            if campaign['halted']:
                raise BudgetError('evaluation_campaign_halted')
            db.execute('UPDATE campaign SET formal_enabled=1 WHERE id=1')

    def allow_screening(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            campaign = self._campaign(db)
            if self.clock() < campaign['not_before'] or campaign['halted']:
                raise BudgetError('screening_evaluation_locked')
            db.execute('UPDATE campaign SET screening_enabled=1 WHERE id=1')

    def reserve(self, settings, messages, phase, label):
        if settings.provider != 'vertex' or settings.model != MODEL or settings.base_url != settings.vertex_base():
            raise BudgetError('evaluation_model_or_route_not_allowed')
        if phase not in ('smoke', 'screening', 'cache_probe', 'development_finish', 'development', 'baseline', 'formal', 'edge'):
            raise BudgetError('evaluation_phase_invalid')
        if not isinstance(messages, list) or not messages or any(
                not isinstance(m, dict) or set(m) != {'role', 'content'} or m['role'] not in ('system', 'user', 'assistant')
                or not isinstance(m['content'], str) for m in messages):
            raise BudgetError('evaluation_text_messages_required')
        raw = json.dumps(messages, ensure_ascii=False).encode()
        if len(raw) > 160000 or type(settings.max_output_tokens) is not int or not 1 <= settings.max_output_tokens <= 4096:
            raise BudgetError('evaluation_request_too_large')
        upper_input = len(raw) + 4096 + 256 * len(messages)
        ceiling = upper_input * PRICES['input_nano'] + settings.max_output_tokens * PRICES['output_nano']
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            campaign = self._campaign(db)
            if campaign['halted']:
                raise BudgetError('evaluation_campaign_halted')
            rows = list(db.execute('SELECT phase,ceiling,charged FROM requests'))
            committed = sum(r['ceiling'] if r['charged'] is None else r['charged'] for r in rows)
            if committed + ceiling > min(HARD, SOFT):
                raise BudgetError('evaluation_budget_exhausted')
            if phase == 'smoke':
                smoke = [r for r in rows if r['phase'] == 'smoke']
                if len(smoke) >= 3 or sum(r['ceiling'] if r['charged'] is None else r['charged'] for r in smoke) + ceiling > SMOKE:
                    raise BudgetError('evaluation_smoke_budget_exhausted')
            elif phase == 'screening':
                partial = [r for r in rows if r['phase'] == 'screening']
                if (not campaign['screening_enabled'] or self.clock() < campaign['not_before']):
                    raise BudgetError('screening_evaluation_locked')
                if len(partial) >= 48 or sum(r['ceiling'] if r['charged'] is None else r['charged'] for r in partial) + ceiling > 500_000_000:
                    raise BudgetError('screening_evaluation_budget_exhausted')
            elif phase == 'cache_probe':
                probes = [r for r in rows if r['phase'] == 'cache_probe']
                if self.clock() < campaign['not_before']:
                    raise BudgetError('cache_probe_ten_hour_hold')
                if len(probes) >= 4 or sum(r['ceiling'] if r['charged'] is None else r['charged'] for r in probes) + ceiling > CACHE_PROBE:
                    raise BudgetError('cache_probe_budget_exhausted')
            elif phase == 'development_finish':
                development = [r for r in rows if r['phase'] == 'development_finish']
                if self.clock() < campaign['not_before']:
                    raise BudgetError('development_finish_ten_hour_hold')
                if len(development) >= 64 or sum(r['ceiling'] if r['charged'] is None else r['charged'] for r in development) + ceiling > 500_000_000:
                    raise BudgetError('development_finish_budget_exhausted')
            elif not campaign['formal_enabled'] or self.clock() < campaign['not_before']:
                raise BudgetError('formal_evaluation_locked')
            cursor = db.execute('INSERT INTO requests(phase,label,status,ceiling,created) VALUES(?,?,?,?,?)',
                (phase, label[:160], 'RESERVED', ceiling, self.clock()))
            return cursor.lastrowid

    def settle(self, identity, *, usage=None, request_id=None, error=None, dispatched=True):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._campaign(db)
            row = db.execute('SELECT * FROM requests WHERE id=?', (identity,)).fetchone()
            if not row or row['status'] != 'RESERVED':
                raise BudgetError('evaluation_reservation_already_settled')
            usage = usage if isinstance(usage, dict) else {}
            inp, out = usage.get('prompt_tokens'), usage.get('completion_tokens')
            valid = type(inp) is int and inp >= 0 and type(out) is int and out >= 0
            charge = inp * PRICES['input_nano'] + out * PRICES['output_nano'] if valid else None
            if not dispatched and not valid:
                charge = 0
            if charge is not None and charge > row['ceiling']:
                db.execute('UPDATE campaign SET halted=1 WHERE id=1')
            db.execute('UPDATE requests SET status=?,charged=?,finished=?,request_id=?,usage=?,error=? WHERE id=?',
                ('SETTLED' if charge is not None else 'UNKNOWN', charge, self.clock(), request_id,
                    json.dumps({'prompt_tokens': inp, 'completion_tokens': out,
                        **cache_fields(usage)}) if valid else None,
                    str(error)[:120] if error else None, identity))

    def complete(self, model, operation, messages, phase, label):
        identity = self.reserve(model.settings, messages, phase, label)
        try:
            result = operation(messages)
        except Exception as error:
            receipt = getattr(error, 'receipt', {})
            self.settle(identity, usage=receipt.get('usage'), request_id=receipt.get('provider_request_id'),
                error=type(error).__name__ + ':' + str(error).split(':')[0], dispatched=receipt.get('dispatched', True))
            raise
        self.settle(identity, usage=result.usage, request_id=result.request_id)
        return result
