"""Object bytes precede DB references; interrupted writes are reconcilable."""
from datetime import datetime, timezone
import json
import os

from .object_storage import ArtifactError, GCSObjects, LocalObjects, digest, install_local, validate_digest, verified


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS artifact_objects(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS artifact_references(owner_kind TEXT,owner_id TEXT,artifact_id TEXT,
            payload TEXT NOT NULL,PRIMARY KEY(owner_kind,owner_id,artifact_id));
        CREATE INDEX IF NOT EXISTS artifact_reference_digest ON artifact_references(artifact_id);
        CREATE TABLE IF NOT EXISTS storage_migrations(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
    ''')


def configured_object_store(root):
    bucket = os.getenv('IBB_GCS_BUCKET')
    return GCSObjects(bucket, os.getenv('IBB_GCS_PREFIX', 'inspectbeforebuy/runtime')) if bucket else LocalObjects(root / 'attachments')


class ArtifactRepository:
    def __init__(self, store, objects):
        self.store, self.objects = store, objects

    def put(self, raw):
        # Network/object work is deliberately outside the database transaction.
        reference = self.objects.put(raw)
        self.register(reference)
        return reference

    def register(self, reference):
        sha = validate_digest(reference['sha256'])
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('artifact', sha)
            old = db.execute('SELECT payload FROM artifact_objects WHERE id=?', (sha,)).fetchone()
            if old:
                if json.loads(old[0]) != reference:
                    raise ArtifactError('artifact_generation_or_backend_changed')
                return
            db.execute('INSERT INTO artifact_objects VALUES(?,?)', (sha, json.dumps(reference)))

    def reference(self, sha):
        validate_digest(sha)
        with self.store.connect() as db:
            row = db.execute('SELECT payload FROM artifact_objects WHERE id=?', (sha,)).fetchone()
        if row:
            return json.loads(row[0])
        # Legacy local records can be registered lazily, with exact byte checks.
        if self.objects.backend == 'local':
            path = self.store.root / 'attachments' / sha
            raw = path.read_bytes()
            if digest(raw) != sha:
                raise ArtifactError('legacy_attachment_integrity_mismatch')
            return self.put(raw)
        raise ArtifactError('artifact_reference_missing')

    def read(self, sha):
        return self.objects.read(self.reference(sha))

    def materialize(self, sha):
        reference = self.reference(sha)
        path = self.store.root / 'attachments' / validate_digest(sha)
        if path.exists():
            verified(path.read_bytes(), reference)
        else:
            install_local(path, self.objects.read(reference))
        return path

    def bind(self, db, kind, owner_id, sha):
        validate_digest(sha)
        row = db.execute('SELECT payload FROM artifact_objects WHERE id=?', (sha,)).fetchone()
        if not row:
            if self.objects.backend == 'local' and self.store.dialect == 'sqlite':
                # Existing SQLite metadata-only fixtures remain readable. New
                # API image ingestion registers bytes before any domain write.
                return
            raise ArtifactError('artifact_must_be_saved_before_domain_commit')
        db.execute('INSERT INTO artifact_references VALUES(?,?,?,?) ON CONFLICT(owner_kind,owner_id,artifact_id) DO NOTHING',
                   (kind, owner_id, sha, row[0]))

    def unbind_tracker(self, db, tracker_id):
        rows = db.execute('SELECT owner_kind,owner_id,artifact_id FROM artifact_references').fetchall()
        # IDs are application-generated; compare in Python rather than a LIKE
        # pattern that could interpret caller-supplied wildcard characters.
        for kind, owner, sha in rows:
            if kind == 'tracker_revision' and owner.startswith(tracker_id + ':'):
                db.execute('DELETE FROM artifact_references WHERE owner_kind=? AND owner_id=? AND artifact_id=?',
                           (kind, owner, sha))

    def pack(self, value, *, threshold=65536):
        raw = json.dumps(value, ensure_ascii=False).encode()
        if len(raw) <= threshold:
            return value
        reference = self.put(raw)
        return {'_artifact_json_v2': reference['sha256']}

    def unpack(self, value):
        if isinstance(value, dict) and set(value) == {'_artifact_json_v2'}:
            return json.loads(self.read(value['_artifact_json_v2']))
        return value

    def bind_payload(self, db, kind, owner, value):
        if isinstance(value, dict) and set(value) == {'_artifact_json_v2'}:
            self.bind(db, kind, owner, value['_artifact_json_v2'])

    def reconcile(self, *, grace_seconds=86400):
        if grace_seconds < 0:
            raise ValueError('grace_seconds must be nonnegative')
        with self.store.connect() as db:
            registered = {r[0]: json.loads(r[1]) for r in db.execute('SELECT id,payload FROM artifact_objects')}
            linked = {r[0] for r in db.execute('SELECT DISTINCT artifact_id FROM artifact_references')}
        inventory = {item['sha256']: item for item in self.objects.list()}
        now = datetime.now(timezone.utc).timestamp()
        orphaned = []
        for sha, item in inventory.items():
            if sha in linked:
                continue
            created = item.get('created_epoch')
            if created is None:
                created = datetime.fromisoformat(item['created_at'].replace('Z', '+00:00')).timestamp()
            orphaned.append({'sha256': sha, 'registered': sha in registered,
                             'past_grace_period': now - created >= grace_seconds,
                             'generation': item['generation']})
        return {'objects': len(inventory), 'registered': len(registered), 'linked': len(linked),
                'missing_objects': sorted(set(registered) - set(inventory)),
                'generation_changes': sorted(sha for sha in set(registered) & set(inventory)
                    if registered[sha]['generation'] != inventory[sha]['generation']),
                'orphans': orphaned, 'deleted_objects': 0,
                'policy': 'report_only_preserve_originals'}

    def recover_orphan(self, sha):
        validate_digest(sha)
        reference = next((item for item in self.objects.list() if item['sha256'] == sha), None)
        if reference is None:
            raise ArtifactError('orphan_not_found')
        reference = {key: value for key, value in reference.items() if key not in ('created_at', 'created_epoch')}
        self.objects.read(reference)
        self.register(reference)
        return reference
