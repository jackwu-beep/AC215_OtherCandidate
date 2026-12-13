"""Offline, restartable SQLite -> PostgreSQL migration and read-only comparison.

An immutable SQLite backup is read first. Bytes are verified/uploaded before one
target transaction imports domain state, compares every copied row, fences old
leases and records completion. Source data is never modified.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from .object_storage import ArtifactError, GCSObjects, digest, validate_digest
from .tracking_store import now

# Explicit allowlist prevents a source file from supplying SQL identifiers.
TABLES = ('buyer_profiles', 'buyer_profile_revisions', 'buyer_profile_events',
    'ebay_previews', 'trackers', 'revisions', 'events', 'ebay_imports', 'tracker_submissions',
    'inspections', 'inspection_cache', 'agent_runs', 'agent_events', 'agent_jobs',
    'agent_results', 'agent_audit', 'agent_attempts', 'agent_checkpoints',
    'messaging_sessions', 'messaging_outbox', 'messaging_inbox', 'messaging_events', 'messaging_mock_provider',
    'research_cases', 'research_events', 'research_jobs', 'research_audit', 'research_checkpoints', 'research_requests',
    'research_message_sessions', 'research_outbox', 'research_inbox', 'research_simulated_provider',
    'research_payloads', 'research_snapshots', 'purchase_goals', 'purchase_goal_events', 'purchase_goal_candidates',
    'purchase_goal_jobs', 'purchase_goal_requests', 'purchase_goal_owners', 'purchase_goal_preferences', 'purchase_goal_notices', 'purchase_goal_audio',
    'purchase_goal_preference_events', 'purchase_goal_drafts', 'purchase_goal_workers',
    'purchase_goal_experiences', 'purchase_goal_experience_events', 'purchase_goal_contexts', 'purchase_goal_accounts', 'purchase_goal_outbox', 'purchase_goal_inbox', 'purchase_goal_provider_backoff', 'purchase_goal_handoffs', 'purchase_goal_navigation_events',
    'purchase_goal_image_cache', 'purchase_goal_message_images')
CORE = tuple(t for t in TABLES if t not in ('inspections', 'agent_runs', 'agent_events', 'agent_jobs', 'agent_attempts', 'agent_audit', 'messaging_sessions', 'research_jobs', 'research_message_sessions', 'purchase_goal_jobs'))


def canonical(rows, columns):
    normalized = []
    for row in rows:
        normalized.append([json.loads(v) if columns[n] == 'payload' else v for n, v in enumerate(row)])
    values = sorted(json.dumps(row, sort_keys=True, separators=(',', ':'), ensure_ascii=False) for row in normalized)
    return {'rows': len(rows), 'sha256': hashlib.sha256('\n'.join(values).encode()).hexdigest()}


@contextmanager
def snapshot(source_root):
    source_root = Path(source_root)
    source = source_root / 'tracking.sqlite3'
    if not source.is_file():
        raise ValueError('source_tracking_database_missing')
    with tempfile.TemporaryDirectory(prefix='ibb-migration-snapshot-') as temporary:
        dest = Path(temporary) / 'source.sqlite3'
        original = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)
        try:
            copy = sqlite3.connect(dest)
            try:
                original.backup(copy)
            finally:
                copy.close()
        finally:
            original.close()
        with sqlite3.connect(dest) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('source_integrity_check_failed')
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            unexpected = names - set(TABLES) - {'artifact_objects', 'artifact_references', 'storage_migrations'}
            if unexpected:
                raise ValueError('unsupported_source_tables:' + ','.join(sorted(unexpected)))
            tables = {}
            for table in TABLES:
                if table in names:
                    columns = [r[1] for r in db.execute('PRAGMA table_info(' + table + ')')]
                    if any(not c.replace('_', '').isalnum() for c in columns):
                        raise ValueError('unsupported_source_column')
                    rows = db.execute('SELECT ' + ','.join('"' + c + '"' for c in columns) + ' FROM ' + table + ' ORDER BY rowid').fetchall()
                    tables[table] = {'columns': columns, 'rows': rows, 'sha256': canonical(rows, columns)['sha256']}
            objects = {r[0]: json.loads(r[1]) for r in db.execute('SELECT id,payload FROM artifact_objects')} if 'artifact_objects' in names else {}
            references = db.execute('SELECT owner_kind,owner_id,artifact_id FROM artifact_references').fetchall() if 'artifact_references' in names else []
        # Fingerprint logical state, independent of SQLite page/WAL layout.
        manifest = {name: {'columns': value['columns'], 'rows': len(value['rows']), 'sha256': value['sha256']}
                    for name, value in tables.items()}
        fingerprint = digest(json.dumps(manifest, sort_keys=True).encode())
        yield {'tables': tables, 'objects': objects, 'references': references,
               'manifest': manifest, 'fingerprint': fingerprint, 'root': source_root}


def images(value):
    if isinstance(value, dict):
        if 'image_id' in value and 'sha256' in value:
            yield validate_digest(value['sha256'])
        for child in value.values():
            yield from images(child)
    elif isinstance(value, list):
        for child in value:
            yield from images(child)


def _source_bytes(source, sha, target):
    path = source['root'] / 'attachments' / sha
    if path.is_file():
        raw = path.read_bytes()
    else:
        ref = source['objects'].get(sha)
        if not ref or ref['backend'] != 'gcs':
            raise ArtifactError('migration_original_bytes_missing:' + sha)
        prefix = ref['key'].split('/sha256/')[0]
        configured = target.artifacts.objects
        objects = GCSObjects(ref['bucket'], prefix, token_provider=getattr(configured, 'token_provider', None),
                             transport=getattr(configured, 'transport', None))
        raw = objects.read(ref)
    if digest(raw) != sha:
        raise ArtifactError('migration_original_hash_mismatch:' + sha)
    return raw


def compare(source_root, target):
    """Read-only comparison for the handoff window before new target writes."""
    with snapshot(source_root) as source:
        mismatches = []
        with target.connect() as db:
            for name in CORE:
                if name not in source['tables']:
                    continue
                table = source['tables'][name]
                rows = db.execute('SELECT ' + ','.join(table['columns']) + ' FROM ' + name).fetchall()
                if canonical(rows, table['columns']) != {'rows': len(table['rows']), 'sha256': table['sha256']}:
                    mismatches.append(name)
        return {'matches': not mismatches, 'mismatched_tables': mismatches,
                'source_fingerprint': source['fingerprint'], 'scope': 'domain_and_history_before_new_target_writes'}


def migrate(source_root, target):
    from .purchase_goal_store import GoalRepository
    from .goal_speech import GoalSpeech
    GoalRepository(target)
    GoalSpeech(target)
    from .goal_accounts import GoalAccounts
    from .goal_messages import initialize as initialize_goal_messages
    from .goal_media import initialize as initialize_goal_media
    GoalAccounts(target)
    with target.connect() as db:
        initialize_goal_messages(db)
        initialize_goal_media(db)
    with snapshot(source_root) as source:
        migration_id = source['fingerprint']
        with target.connect() as db:
            old = db.execute('SELECT payload FROM storage_migrations WHERE id=?', (migration_id,)).fetchone()
            if old:
                return {**json.loads(old[0]), 'replayed': True}
            if any(db.execute('SELECT 1 FROM ' + table + ' LIMIT 1').fetchone() for table in TABLES):
                raise ValueError('migration_target_must_have_empty_domain_tables')

        needed = set(source['objects'])
        for table in source['tables'].values():
            if 'payload' in table['columns']:
                index = table['columns'].index('payload')
                for row in table['rows']:
                    needed.update(images(json.loads(row[index])))
        # Preserve known local originals even when no current row references them.
        folder = source['root'] / 'attachments'
        if folder.exists():
            for path in folder.iterdir():
                if path.is_file() and len(path.name) == 64:
                    needed.add(validate_digest(path.name))
        for sha in sorted(needed):
            target.artifacts.put(_source_bytes(source, sha, target))

        report = {'migration_id': migration_id, 'source_fingerprint': source['fingerprint'],
            'verified_before_recovery': True, 'source_unchanged': True, 'objects_verified': len(needed),
            'tables': source['manifest'], 'fenced_executions': 0, 'replayed': False,
            'completed_at': now(), 'database': target.dialect, 'artifacts': target.artifacts.objects.backend}
        with target.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('migration', 'sqlite-cutover')
            db.lock_tables_for_migration(TABLES)
            old = db.execute('SELECT payload FROM storage_migrations WHERE id=?', (migration_id,)).fetchone()
            if old:
                return {**json.loads(old[0]), 'replayed': True}
            if any(db.execute('SELECT 1 FROM ' + table + ' LIMIT 1').fetchone() for table in TABLES):
                raise ValueError('migration_target_changed_during_object_upload')
            for name, table in source['tables'].items():
                columns = table['columns']
                if any(not c.replace('_', '').isalnum() for c in columns):
                    raise ValueError('unsupported_source_column')
                query = 'INSERT INTO ' + name + '(' + ','.join(columns) + ') VALUES(' + ','.join('?' for _ in columns) + ')'
                for row in table['rows']:
                    db.execute(query, row)
                actual = db.execute('SELECT ' + ','.join(columns) + ' FROM ' + name).fetchall()
                if canonical(actual, columns) != {'rows': len(table['rows']), 'sha256': table['sha256']}:
                    raise ValueError('migration_readback_mismatch:' + name)

            for name in ('trackers', 'revisions'):
                for (data,) in db.execute('SELECT payload FROM ' + name):
                    target._bind_images(db, json.loads(data))
            for kind, owner, sha in source['references']:
                target.artifacts.bind(db, kind, owner, sha)
            for (call_id, payload) in db.execute('SELECT id,payload FROM agent_audit'):
                target.artifacts.bind_payload(db, 'audit', call_id, json.loads(payload))
            for run_id, payload in db.execute('SELECT id,payload FROM inspections').fetchall():
                run = json.loads(payload)
                for sha in images(run):
                    target.artifacts.bind(db, 'inspection', run_id, sha)
                if run['status'] in ('queued', 'running'):
                    run.update(status='interrupted', updated_at=now(), message='Storage migrated. Retry this inspection.')
                    db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?', ('interrupted', json.dumps(run), run_id))
            for key, payload in db.execute('SELECT cache_key,payload FROM inspection_cache'):
                for sha in images(json.loads(payload)):
                    target.artifacts.bind(db, 'inspection_cache', key, sha)

            db.execute('UPDATE messaging_sessions SET lease_until=0,owner=NULL,next_poll=0')
            db.execute('UPDATE research_message_sessions SET lease_until=0,owner=NULL,next_poll=0')
            db.execute("UPDATE research_jobs SET status='QUEUED',owner=NULL,generation=generation+1,lease_until=0 WHERE status='RUNNING'")
            db.execute("UPDATE purchase_goal_jobs SET status='QUEUED',owner=NULL,generation=generation+1,lease_until=0 WHERE status='RUNNING'")
            for job_id, run_id, generation in db.execute("SELECT id,run_id,generation FROM agent_jobs WHERE status='RUNNING'").fetchall():
                db.execute("UPDATE agent_jobs SET status='QUEUED',owner=NULL,generation=generation+1,lease_until=0,available_at=0 WHERE id=?", (job_id,))
                db.execute("UPDATE agent_audit SET status='INTERRUPTED' WHERE execution_id=? AND status='STARTED'", (job_id,))
                from .agent.repository import _end_attempt
                _end_attempt(db, {'execution_id': job_id, 'generation': generation}, 'INTERRUPTED')
                row = db.execute('SELECT payload FROM agent_runs WHERE id=?', (run_id,)).fetchone()
                if row:
                    run = json.loads(row[0])
                    run.update(phase='QUEUED', updated_at=now())
                    db.execute('UPDATE agent_runs SET payload=? WHERE id=?', (json.dumps(run), run_id))
                report['fenced_executions'] += 1
            db.execute('INSERT INTO storage_migrations VALUES(?,?)', (migration_id, json.dumps(report)))
        return report
