import json
from pathlib import Path
import sqlite3
import time


class ProviderBudget:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS provider_requests(id INTEGER PRIMARY KEY,round_id INTEGER NOT NULL,label TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL)')

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def reserve(self, round_id, label):
        if type(round_id) is not int or round_id not in (1, 2):
            raise ValueError('provider_budget_round_invalid')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if (db.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0] >= 6
                    or db.execute('SELECT COUNT(*) FROM provider_requests WHERE round_id=?', (round_id,)).fetchone()[0] >= 3):
                from .llm import ModelError
                raise ModelError('architecture_provider_budget_exhausted')
            cursor = db.execute('INSERT INTO provider_requests(round_id,label,status,payload) VALUES(?,?,?,?)',
                (round_id, label, 'STARTED', json.dumps({'reserved_at': time.time()})))
            return cursor.lastrowid

    def complete(self, operation, messages, round_id, label):
        request = self.reserve(round_id, label)
        value = {'status': 'UNKNOWN'}
        started = time.monotonic()
        try:
            result = operation(messages)
            value.update(status='SUCCEEDED', provider_request_id=result.request_id, usage=result.usage)
            return result
        except Exception as error:
            code = str(error) if type(error).__name__ == 'ModelError' else type(error).__name__
            value.update(status='UNKNOWN' if code in ('model_timeout', 'model_connection_failed') else 'FAILED', reason_code=code)
            raise
        finally:
            value['seconds'] = time.monotonic() - started
            with self.connect() as db:
                db.execute('UPDATE provider_requests SET status=?,payload=? WHERE id=?', (value['status'], json.dumps(value), request))
