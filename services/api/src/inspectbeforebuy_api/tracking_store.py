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


class DemoRemovalForbidden(ValueError):
    pass


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'tracking.sqlite3'
        with self.connect() as db:
            db.executescript('CREATE TABLE IF NOT EXISTS trackers(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL); CREATE TABLE IF NOT EXISTS revisions(id TEXT, revision INTEGER, payload TEXT NOT NULL, PRIMARY KEY(id,revision)); CREATE TABLE IF NOT EXISTS events(id TEXT, event_id TEXT, digest TEXT NOT NULL, PRIMARY KEY(id,event_id));')
            # Add profile tables without rewriting any existing tracker payload or history.
            db.executescript('''
                CREATE TABLE IF NOT EXISTS buyer_profiles(
                    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS buyer_profile_revisions(
                    id TEXT, revision INTEGER, payload TEXT NOT NULL, PRIMARY KEY(id,revision));
                CREATE TABLE IF NOT EXISTS buyer_profile_events(
                    id TEXT, event_id TEXT, digest TEXT NOT NULL, result_revision INTEGER NOT NULL,
                    PRIMARY KEY(id,event_id));
            ''')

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

    def remove_demo(self, tracker_id, expected_revision):
        """Permanently remove one confirmed demo's tracker data atomically.

        Attachments are shared by content hash and remain available to other
        trackers and historical revisions. Reusable buyer profiles also remain.
        """
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision,payload FROM trackers WHERE id=?', (tracker_id,)).fetchone()
            if row is None:
                raise KeyError(tracker_id)
            if json.loads(row[1]).get('is_simulated') is not True:
                raise DemoRemovalForbidden('only simulated/demo listings can be removed')
            if row[0] != expected_revision:
                raise Conflict('revision changed; refresh before removing this demo')
            db.execute('DELETE FROM revisions WHERE id=?', (tracker_id,))
            db.execute('DELETE FROM events WHERE id=?', (tracker_id,))
            db.execute('DELETE FROM trackers WHERE id=?', (tracker_id,))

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

    def create_buyer_profile(self, name, requirements):
        timestamp = now()
        record = {'schema_version': '2.0', 'profile_id': 'buyer_' + uuid4().hex,
                  'revision': 1, 'name': name, 'requirements': requirements,
                  'created_at': timestamp, 'updated_at': timestamp}
        data = json.dumps(record)
        with self.connect() as db:
            db.execute('INSERT INTO buyer_profiles VALUES(?,?,?)', (record['profile_id'], 1, data))
            db.execute('INSERT INTO buyer_profile_revisions VALUES(?,?,?)', (record['profile_id'], 1, data))
        return record

    def get_buyer_profile(self, profile_id, revision=None):
        with self.connect() as db:
            if revision is None:
                row = db.execute('SELECT payload FROM buyer_profiles WHERE id=?', (profile_id,)).fetchone()
            else:
                row = db.execute('SELECT payload FROM buyer_profile_revisions WHERE id=? AND revision=?',
                                 (profile_id, revision)).fetchone()
        if row is None:
            raise KeyError(profile_id)
        return json.loads(row[0])

    def list_buyer_profiles(self):
        with self.connect() as db:
            rows = db.execute('SELECT payload FROM buyer_profiles ORDER BY rowid DESC').fetchall()
        return [json.loads(row[0]) for row in rows]

    def buyer_profile_history(self, profile_id):
        self.get_buyer_profile(profile_id)
        with self.connect() as db:
            rows = db.execute('SELECT payload FROM buyer_profile_revisions WHERE id=? ORDER BY revision',
                              (profile_id,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def update_buyer_profile(self, profile_id, event_id, expected_revision, body):
        """Replace a profile atomically; replay returns the original event result."""
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision,payload FROM buyer_profiles WHERE id=?', (profile_id,)).fetchone()
            if row is None:
                raise KeyError(profile_id)
            seen = db.execute('SELECT digest,result_revision FROM buyer_profile_events WHERE id=? AND event_id=?',
                              (profile_id, event_id)).fetchone()
            if seen:
                if seen[0] != digest:
                    raise Conflict('event ID reused with different content')
                previous = db.execute('SELECT payload FROM buyer_profile_revisions WHERE id=? AND revision=?',
                                      (profile_id, seen[1])).fetchone()
                return json.loads(previous[0])
            if row[0] != expected_revision:
                raise Conflict('profile revision changed; refresh before submitting')
            record = json.loads(row[1])
            record.update(name=body['name'], requirements=body['requirements'],
                          revision=row[0] + 1, updated_at=now())
            data = json.dumps(record)
            db.execute('UPDATE buyer_profiles SET revision=?,payload=? WHERE id=?',
                       (record['revision'], data, profile_id))
            db.execute('INSERT INTO buyer_profile_revisions VALUES(?,?,?)',
                       (profile_id, record['revision'], data))
            db.execute('INSERT INTO buyer_profile_events VALUES(?,?,?,?)',
                       (profile_id, event_id, digest, record['revision']))
        return record
