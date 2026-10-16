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
                CREATE TABLE IF NOT EXISTS ebay_previews(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ebay_imports(
                    environment TEXT, marketplace TEXT, item_id TEXT, tracker_id TEXT NOT NULL,
                    PRIMARY KEY(environment,marketplace,item_id));
                CREATE TABLE IF NOT EXISTS tracker_submissions(creation_id TEXT PRIMARY KEY, digest TEXT NOT NULL, tracker_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS inspections(id TEXT PRIMARY KEY, request_key TEXT UNIQUE,
                    tracker_id TEXT, status TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS inspection_cache(cache_key TEXT PRIMARY KEY,payload TEXT NOT NULL);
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

    def create(self, record, creation_id=None, digest=None):
        record.update(tracker_id='trk_' + uuid4().hex, revision=1, created_at=now(), updated_at=now())
        data = json.dumps(record)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if creation_id:
                row = db.execute('SELECT digest,tracker_id FROM tracker_submissions WHERE creation_id=?',(creation_id,)).fetchone()
                if row:
                    if row[0] != digest: raise Conflict('creation ID reused with different content')
                    return json.loads(db.execute('SELECT payload FROM trackers WHERE id=?',(row[1],)).fetchone()[0])
                db.execute('INSERT INTO tracker_submissions VALUES(?,?,?)',(creation_id,digest,record['tracker_id']))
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
        # Compatibility helper for old internal callers; public removal covers all sources.
        if self.get(tracker_id).get('is_simulated') is not True:
            raise DemoRemovalForbidden('only simulated/demo listings can be removed')
        return self.remove_listing(tracker_id, expected_revision)

    def remove_listing(self, tracker_id, expected_revision):
        """Permanently remove one confirmed listing's tracker data atomically.

        Attachments are shared by content hash and remain available to other
        trackers and historical revisions. Reusable buyer profiles also remain.
        """
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision,payload FROM trackers WHERE id=?', (tracker_id,)).fetchone()
            if row is None:
                raise KeyError(tracker_id)
            if row[0] != expected_revision:
                raise Conflict('revision changed; refresh before removing this listing')
            db.execute('DELETE FROM revisions WHERE id=?', (tracker_id,))
            db.execute('DELETE FROM events WHERE id=?', (tracker_id,))
            db.execute('DELETE FROM ebay_imports WHERE tracker_id=?', (tracker_id,))
            db.execute('DELETE FROM trackers WHERE id=?', (tracker_id,))
            db.execute('DELETE FROM tracker_submissions WHERE tracker_id=?',(tracker_id,))
            for run_id, data in db.execute("SELECT id,payload FROM inspections WHERE tracker_id=?", (tracker_id,)).fetchall():
                run = json.loads(data)
                run.update(status='cancelled', images=[], failures=[], updated_at=now(), message='Listing removed; inspection cancelled.')
                db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?', ('cancelled',json.dumps(run),run_id))

    def save_inspection(self, run, request_key):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT payload FROM inspections WHERE request_key=?', (request_key,)).fetchone()
            if old:
                return json.loads(old[0]), False
            if run.get('tracker_id') and not db.execute('SELECT 1 FROM trackers WHERE id=?',(run['tracker_id'],)).fetchone():
                raise KeyError(run['tracker_id'])
            db.execute('INSERT INTO inspections VALUES(?,?,?,?,?)',
                       (run['run_id'],request_key,run.get('tracker_id'),run['status'],json.dumps(run)))
        return run, True

    def inspection(self, run_id):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM inspections WHERE id=?',(run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return json.loads(row[0])

    def update_inspection(self, run_id, **changes):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload,status FROM inspections WHERE id=?',(run_id,)).fetchone()
            if not row:
                raise KeyError(run_id)
            run = json.loads(row[0])
            if row[1] in ('queued','running'):
                run.update(changes, updated_at=now())
                db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?',(run['status'],json.dumps(run),run_id))
        return run

    def interrupt_inspections(self):
        with self.connect() as db:
            for run_id, payload in db.execute("SELECT id,payload FROM inspections WHERE status IN ('queued','running')").fetchall():
                run = json.loads(payload)
                run.update(status='interrupted', updated_at=now(), message='API restarted. Retry this inspection.')
                db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?',('interrupted',json.dumps(run),run_id))

    def cached_inspection_image(self, key):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM inspection_cache WHERE cache_key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache_inspection_image(self, key, image):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO inspection_cache VALUES(?,?)',(key,json.dumps(image)))

    def save_ebay_preview(self, preview):
        preview = {**preview, 'preview_id': 'ebp_' + uuid4().hex}
        with self.connect() as db:
            db.execute('INSERT INTO ebay_previews VALUES(?,?)', (preview['preview_id'], json.dumps(preview)))
        return preview

    def ebay_preview(self, preview_id):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM ebay_previews WHERE id=?', (preview_id,)).fetchone()
        if row is None:
            raise KeyError(preview_id)
        return json.loads(row[0])

    def existing_ebay(self, environment, marketplace, item_id):
        with self.connect() as db:
            row = db.execute('SELECT tracker_id FROM ebay_imports WHERE environment=? AND marketplace=? AND item_id=?',
                             (environment, marketplace, item_id)).fetchone()
        return self.get(row[0]) if row else None

    def create_ebay(self, record, source):
        """Commit tracker/history/unique import together; network work happens before this transaction."""
        identity = (source['environment'], source['marketplace'], source['item_id'])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT tracker_id FROM ebay_imports WHERE environment=? AND marketplace=? AND item_id=?', identity).fetchone()
            if row:
                existing = db.execute('SELECT payload FROM trackers WHERE id=?', (row[0],)).fetchone()
                return json.loads(existing[0]), False
            record = {**record, 'ebay_source': source, 'tracker_id': 'trk_' + uuid4().hex,
                      'revision': 1, 'created_at': now(), 'updated_at': now()}
            data = json.dumps(record)
            db.execute('INSERT INTO trackers VALUES(?,?,?)', (record['tracker_id'], 1, data))
            db.execute('INSERT INTO revisions VALUES(?,?,?)', (record['tracker_id'], 1, data))
            db.execute('INSERT INTO ebay_imports VALUES(?,?,?,?)', (*identity, record['tracker_id']))
        return record, True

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

    def remove_buyer_profile(self, profile_id, expected_revision):
        """Remove the reusable profile atomically; pinned tracker snapshots survive."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT revision FROM buyer_profiles WHERE id=?', (profile_id,)).fetchone()
            if row is None:
                raise KeyError(profile_id)
            if row[0] != expected_revision:
                raise Conflict('profile revision changed; refresh before removing this profile')
            db.execute('DELETE FROM buyer_profile_events WHERE id=?', (profile_id,))
            db.execute('DELETE FROM buyer_profile_revisions WHERE id=?', (profile_id,))
            db.execute('DELETE FROM buyer_profiles WHERE id=?', (profile_id,))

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
