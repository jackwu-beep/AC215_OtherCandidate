from contextlib import contextmanager

import hashlib
import json
import os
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
    def __init__(self, root, *, database_url=None, database_schema=None, connect_factory=None, object_store=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'tracking.sqlite3'
        self.database_url = database_url if database_url is not None else os.getenv('IBB_DATABASE_URL')
        self.dialect = 'postgres' if self.database_url else 'sqlite'
        self.database_schema = database_schema or os.getenv('IBB_DATABASE_SCHEMA', 'inspectbeforebuy')
        self.connect_factory = connect_factory
        with self.connect(initialize=True) as db:
            db.lock('schema', 'inspectbeforebuy-v2')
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
            from .agent.repository import initialize
            initialize(db)
            from .messaging import initialize as initialize_messaging
            initialize_messaging(db)
            from .artifacts import initialize as initialize_artifacts
            initialize_artifacts(db)
        from .artifacts import ArtifactRepository, configured_object_store
        self.artifacts = ArtifactRepository(self, object_store or configured_object_store(self.root))
        from .investigation_store import InvestigationRepository
        self.investigations = InvestigationRepository(self)

    @contextmanager
    def connect(self, *, initialize=False):
        from .database import connection
        with connection(self.path, self.database_url, connect_factory=self.connect_factory,
                        schema=self.database_schema, initialize=initialize) as db:
            yield db

    def persist_image(self, image):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM artifact_objects WHERE id=?', (image['sha256'],)).fetchone()
        if row:
            reference = json.loads(row[0])
            if self.artifacts.objects.backend == 'local':
                self.artifacts.objects.read(reference)
            return reference
        return self.artifacts.put((self.root / 'attachments' / image['sha256']).read_bytes())

    def image_bytes(self, digest):
        return self.artifacts.read(digest)

    def image_path(self, digest):
        return self.artifacts.materialize(digest)

    def _bind_images(self, db, record):
        for image in record.get('images', []):
            self.artifacts.bind(db, 'tracker_revision', record['tracker_id'] + ':' + str(record['revision']), image['sha256'])

    def create(self, record, creation_id=None, digest=None):
        record.update(tracker_id='trk_' + uuid4().hex, revision=1, created_at=now(), updated_at=now())
        data = json.dumps(record)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if creation_id:
                db.lock('tracker-submission', creation_id)
                row = db.execute('SELECT digest,tracker_id FROM tracker_submissions WHERE creation_id=?',(creation_id,)).fetchone()
                if row:
                    if row[0] != digest: raise Conflict('creation ID reused with different content')
                    return json.loads(db.execute('SELECT payload FROM trackers WHERE id=?',(row[1],)).fetchone()[0])
                db.execute('INSERT INTO tracker_submissions VALUES(?,?,?)',(creation_id,digest,record['tracker_id']))
            db.execute('INSERT INTO trackers VALUES(?,?,?)', (record['tracker_id'], 1, data))
            db.execute('INSERT INTO revisions VALUES(?,?,?)', (record['tracker_id'], 1, data))
            self._bind_images(db, record)
            from .agent.repository import wake
            wake(db, record, 'created', 'listing_created')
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
            db.lock_case(tracker_id)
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
            for table in ('messaging_outbox', 'messaging_inbox', 'messaging_events', 'messaging_mock_provider'):
                db.execute('DELETE FROM ' + table + ' WHERE tracker_id=?', (tracker_id,))
            db.execute('DELETE FROM messaging_sessions WHERE id=?', (tracker_id,))
            run = db.execute('SELECT id FROM agent_runs WHERE tracker_id=?', (tracker_id,)).fetchone()
            if run:
                for (call_id,) in db.execute('SELECT id FROM agent_audit WHERE run_id=?', (run[0],)).fetchall():
                    db.execute("DELETE FROM artifact_references WHERE owner_kind='audit' AND owner_id=?", (call_id,))
                for table in ('agent_events', 'agent_attempts', 'agent_jobs', 'agent_results', 'agent_audit'):
                    db.execute('DELETE FROM ' + table + ' WHERE run_id=?', (run[0],))
                db.execute('DELETE FROM agent_runs WHERE id=?', (run[0],))
            self.artifacts.unbind_tracker(db, tracker_id)
            for run_id, data in db.execute("SELECT id,payload FROM inspections WHERE tracker_id=?", (tracker_id,)).fetchall():
                run = json.loads(data)
                run.update(status='cancelled', images=[], failures=[], updated_at=now(), message='Listing removed; inspection cancelled.')
                db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?', ('cancelled',json.dumps(run),run_id))

    def save_inspection(self, run, request_key):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('inspection-request', request_key)
            if run.get('tracker_id'):
                db.lock_case(run['tracker_id'])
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
            db.lock('inspection', run_id)
            row = db.execute('SELECT payload,status FROM inspections WHERE id=?',(run_id,)).fetchone()
            if not row:
                raise KeyError(run_id)
            run = json.loads(row[0])
            if row[1] in ('queued','running'):
                run.update(changes, updated_at=now())
                db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?',(run['status'],json.dumps(run),run_id))
                for image in run.get('images', []):
                    self.artifacts.bind(db, 'inspection', run_id, image['sha256'])
        return run

    def interrupt_inspections(self, *, older_than=None):
        with self.connect() as db:
            for run_id, payload in db.execute("SELECT id,payload FROM inspections WHERE status IN ('queued','running')").fetchall():
                run = json.loads(payload)
                if older_than is not None and datetime.fromisoformat(run['updated_at']).timestamp() >= older_than:
                    continue
                run.update(status='interrupted', updated_at=now(), message='API restarted. Retry this inspection.')
                db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?',('interrupted',json.dumps(run),run_id))

    def cached_inspection_image(self, key):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM inspection_cache WHERE cache_key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache_inspection_image(self, key, image):
        with self.connect() as db:
            db.execute('INSERT INTO inspection_cache VALUES(?,?) ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload',
                       (key,json.dumps(image)))
            self.artifacts.bind(db, 'inspection_cache', key, image['sha256'])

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
            db.lock('ebay-import', '|'.join(identity))
            row = db.execute('SELECT tracker_id FROM ebay_imports WHERE environment=? AND marketplace=? AND item_id=?', identity).fetchone()
            if row:
                existing = db.execute('SELECT payload FROM trackers WHERE id=?', (row[0],)).fetchone()
                return json.loads(existing[0]), False
            record = {**record, 'ebay_source': source, 'tracker_id': 'trk_' + uuid4().hex,
                      'revision': 1, 'created_at': now(), 'updated_at': now()}
            data = json.dumps(record)
            db.execute('INSERT INTO trackers VALUES(?,?,?)', (record['tracker_id'], 1, data))
            db.execute('INSERT INTO revisions VALUES(?,?,?)', (record['tracker_id'], 1, data))
            self._bind_images(db, record)
            db.execute('INSERT INTO ebay_imports VALUES(?,?,?,?)', (*identity, record['tracker_id']))
            from .agent.repository import wake
            wake(db, record, 'created', 'ebay_imported')
        return record, True

    def update(self, tracker_id, event_id, expected_revision, body, transform):
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock_case(tracker_id)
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
            self._bind_images(db, record)
            db.execute('INSERT INTO events VALUES(?,?,?)', (tracker_id, event_id, digest))
            from .agent.repository import wake
            wake(db, record, event_id, body['action'])
            from .purchase_pipeline import PurchasePipeline
            PurchasePipeline(self).sync_record(db, record)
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
            db.lock('buyer-profile', profile_id)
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
            db.lock('buyer-profile', profile_id)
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
