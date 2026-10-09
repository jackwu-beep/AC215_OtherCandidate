from contextlib import contextmanager

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'tracking.sqlite3'
        with self.connect() as db:
            db.executescript('CREATE TABLE IF NOT EXISTS trackers(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL); CREATE TABLE IF NOT EXISTS revisions(id TEXT, revision INTEGER, payload TEXT NOT NULL, PRIMARY KEY(id,revision)); CREATE TABLE IF NOT EXISTS events(id TEXT, event_id TEXT, digest TEXT NOT NULL, PRIMARY KEY(id,event_id));')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute('PRAGMA journal_mode=WAL')
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, record):
        record.update(tracker_id='trk_' + uuid4().hex, revision=1, created_at=now(), updated_at=now())
        data = json.dumps(record)
        with self.connect() as db:
            db.execute('INSERT INTO trackers VALUES(?,?,?)', (record['tracker_id'], 1, data))
            db.execute('INSERT INTO revisions VALUES(?,?,?)', (record['tracker_id'], 1, data))
        return record

    def get(self, tracker_id):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM trackers WHERE id=?', (tracker_id,)).fetchone()
        if row is None:
            raise KeyError(tracker_id)
        return json.loads(row[0])

    def list(self):
        with self.connect() as db:
            rows = db.execute('SELECT payload FROM trackers ORDER BY rowid DESC').fetchall()
        return [json.loads(r[0]) for r in rows]

    def history(self, tracker_id):
        self.get(tracker_id)
        with self.connect() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT payload FROM revisions WHERE id=? ORDER BY revision', (tracker_id,))]

    def replay(self, tracker_id, event_id, body):
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            seen = db.execute('SELECT digest FROM events WHERE id=? AND event_id=?', (tracker_id, event_id)).fetchone()
        if seen:
            if seen[0] != digest:
                raise Conflict('event ID reused with different content')
            return self.get(tracker_id)
        return None

    def update(self, tracker_id, event_id, expected_revision, body, transform):
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision,payload FROM trackers WHERE id=?', (tracker_id,)).fetchone()
            if row is None:
                raise KeyError(tracker_id)
            seen = db.execute('SELECT digest FROM events WHERE id=? AND event_id=?', (tracker_id, event_id)).fetchone()
            if seen:
                if seen[0] != digest:
                    raise Conflict('event ID reused with different content')
                return json.loads(row[1])
            if row[0] != expected_revision:
                raise Conflict('revision changed; refresh before submitting')
            record = transform(json.loads(row[1]))
            record['revision'] += 1
            record['updated_at'] = now()
            record['timeline'].append({'event_id': event_id, 'at': record['updated_at'], 'revision': record['revision'], 'action': body['action']})
            data = json.dumps(record)
            db.execute('UPDATE trackers SET revision=?,payload=? WHERE id=?', (record['revision'], data, tracker_id))
            db.execute('INSERT INTO revisions VALUES(?,?,?)', (tracker_id, record['revision'], data))
            db.execute('INSERT INTO events VALUES(?,?,?)', (tracker_id, event_id, digest))
        return record
