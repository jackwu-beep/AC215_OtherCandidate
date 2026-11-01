import json
from pathlib import Path
import sqlite3
import time


class ProviderBudget:
    def __init__(self, path, *, limit=None):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS provider_requests(id INTEGER PRIMARY KEY,round_id INTEGER NOT NULL,label TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS provider_budget_policy(id INTEGER PRIMARY KEY,total_limit INTEGER NOT NULL,round_limit INTEGER NOT NULL)')
            db.execute('BEGIN IMMEDIATE')
            policy = db.execute('SELECT total_limit,round_limit FROM provider_budget_policy WHERE id=1').fetchone()
            if not policy:
                prior = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
                total = 6 if prior else 6 if limit is None else limit
                if type(total) is not int or not 1 <= total <= 1000:
                    raise ValueError('provider_budget_limit_invalid')
                db.execute('INSERT INTO provider_budget_policy VALUES(1,?,3)', (total,))
                policy = (total, 3)
            if limit is not None and limit != policy[0]:
                raise ValueError('provider_budget_policy_immutable')
            self.limit, self.round_limit = policy

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    @property
    def remaining(self):
        with self.connect() as db:
            return max(0, self.limit - db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0])

    def reserve(self, round_id, label):
        if round_id is not None and (type(round_id) is not int or not 1 <= round_id <= (self.limit + 2) // 3):
            raise ValueError('provider_budget_round_invalid')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            count = db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]
            if round_id is None:
                round_id = count // 3 + 1
            if (count >= self.limit
                    or db.execute('SELECT COUNT(*) FROM provider_requests WHERE round_id=?', (round_id,)).fetchone()[0] >= self.round_limit):
                from .llm import ModelError
                raise ModelError('architecture_provider_budget_exhausted')
            cursor = db.execute('INSERT INTO provider_requests(round_id,label,status,payload) VALUES(?,?,?,?)',
                (round_id, label, 'STARTED', json.dumps({'reserved_at': time.time()})))
            return cursor.lastrowid

    def complete(self, operation, messages, round_id, label):
        from .observability import correlation, emit
        request = self.reserve(round_id, label)
        value = {'status': 'UNKNOWN', 'correlation': correlation()}
        emit('budget.reserved', budget_request_id=str(request), remaining=self.remaining)
        started = time.monotonic()
        try:
            result = operation(messages)
            value.update(status='SUCCEEDED', provider_request_id=result.request_id, usage=result.usage)
            value.update(getattr(result, 'telemetry', {}))
            return result
        except Exception as error:
            code = str(error) if type(error).__name__ == 'ModelError' else type(error).__name__
            value.update(status='UNKNOWN' if code in ('model_timeout', 'model_connection_failed') else 'FAILED', reason_code=code)
            receipt = getattr(error, 'receipt', {})
            value.update({key: receipt[key] for key in ('provider_request_id', 'usage', 'model_call_id',
                'dispatched', 'origin', 'provider', 'model', 'finish_reason') if key in receipt})
            raise
        finally:
            value['seconds'] = time.monotonic() - started
            with self.connect() as db:
                db.execute('UPDATE provider_requests SET status=?,payload=? WHERE id=?', (value['status'], json.dumps(value), request))
            emit('budget.settled', budget_request_id=str(request), status=value['status'], remaining=self.remaining)
