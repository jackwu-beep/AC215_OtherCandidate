import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import logging
import math
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
from uuid import uuid4


POLICY = {'backup_interval_seconds': 3600, 'backup_retention_days': 14, 'backup_minimum_count': 3,
    'alert_max_bytes': 5242880, 'alert_backup_count': 4, 'worker_stale_seconds': 75,
    'original_evidence': 'preserve', 'model_responses': 'preserve', 'snapshots': 'preserve',
    'historical_acceptance_reports': 'excluded', 'prune_scope': 'verified_managed_backups_only'}


def stamp():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.pending-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def locked(folder):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder / '.maintenance.lock', 'a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def checksum(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            value.update(block)
    return value.hexdigest()


def verify(folder):
    folder = Path(folder)
    if folder.is_symlink():
        raise ValueError('backup_symlink_rejected')
    manifest = json.loads((folder / 'manifest.json').read_text())
    if not isinstance(manifest, dict):
        raise ValueError('backup_manifest_invalid')
    if (manifest['schema_version'] != 'ibb-managed-backup-v1' or not isinstance(manifest['files'], dict) or not manifest['files']
            or type(manifest.get('created_epoch')) not in (int, float) or not math.isfinite(manifest['created_epoch']) or manifest['created_epoch'] < 0):
        raise ValueError('backup_manifest_invalid')
    for name, sha in manifest['files'].items():
        relative = Path(name)
        file = folder / relative
        if relative.is_absolute() or '..' in relative.parts or not file.is_file() or any((folder / Path(*relative.parts[:n])).is_symlink() for n in range(1, len(relative.parts) + 1)):
            raise ValueError('backup_path_invalid')
        if checksum(file) != sha:
            raise ValueError('backup_checksum_mismatch')
        if file.suffix == '.sqlite3':
            with closing(sqlite3.connect(file.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('backup_database_corrupt')
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if 'artifact_objects' in tables:
                    for (payload,) in db.execute('SELECT payload FROM artifact_objects'):
                        reference = json.loads(payload)
                        if reference['backend'] == 'local' and 'attachments/' + reference['sha256'] not in manifest['files']:
                            raise ValueError('backup_referenced_attachment_missing')
                if 'research_payloads' in tables:
                    from .runtime_history import get
                    for table, field in (('research_snapshots', 'state_ref'), ('research_requests', 'input_ref')):
                        if table in tables:
                            for (payload,) in db.execute('SELECT payload FROM ' + table):
                                reference = json.loads(payload).get(field)
                                if reference:
                                    get(db, reference)
    if 'tracking.sqlite3' not in manifest['files']:
        raise ValueError('backup_tracking_database_missing')
    return manifest


def backup(root, destination, *, code_ref='unknown', now=None):
    root, destination = Path(root).resolve(), Path(destination).resolve()
    if destination == root or root in destination.parents:
        raise ValueError('backup_destination_must_be_outside_runtime')
    if not (root / 'tracking.sqlite3').is_file():
        raise ValueError('backup_source_missing')
    if os.getenv('IBB_DATABASE_URL'):
        raise ValueError('automatic_backup_requires_sqlite_use_pg_native_backup_for_postgres')
    with locked(destination):
        pending = destination / ('.pending-' + uuid4().hex)
        pending.mkdir(mode=0o700)
        try:
            for source in root.glob('*.sqlite3'):
                if source.is_symlink():
                    raise ValueError('backup_symlink_rejected')
                with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)) as src:
                    with closing(sqlite3.connect(pending / source.name)) as dst:
                        src.backup(dst, pages=256)
                        dst.execute('PRAGMA journal_mode=DELETE')
            attachments = root / 'attachments'
            (pending / 'attachments').mkdir()
            if attachments.exists():
                for source in attachments.iterdir():
                    if source.is_symlink() or not source.is_file():
                        raise ValueError('backup_attachment_invalid')
                    if len(source.name) != 64 or checksum(source) != source.name:
                        raise ValueError('backup_attachment_hash_mismatch')
                    shutil.copyfile(source, pending / 'attachments' / source.name)
            private = root / '.ebay-buyer-oauth.json'
            if private.exists():
                if private.is_symlink():
                    raise ValueError('backup_symlink_rejected')
                shutil.copyfile(private, pending / private.name)
            files = {str(f.relative_to(pending)): checksum(f) for f in pending.rglob('*') if f.is_file()}
            for file in pending.rglob('*'):
                os.chmod(file, 0o700 if file.is_dir() else 0o600)
            created = time.time() if now is None else now
            manifest = {'schema_version': 'ibb-managed-backup-v1', 'created_epoch': created, 'created_at': stamp(),
                'code_ref': code_ref, 'contains_private_data': True, 'files': files,
                'consistency': 'SQLite online backup per database; not a cross-database distributed transaction',
                'restore_policy': 'fresh_directory_with_recovery_hold'}
            atomic(pending / 'manifest.json', manifest)
            verify(pending)
            final = destination / ('backup-' + datetime.fromtimestamp(created, timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid4().hex[:8])
            pending.rename(final)
            return {'backup': final.name, 'files': len(files), 'created_epoch': created}
        except BaseException:
            shutil.rmtree(pending)
            raise


def restore(folder, destination):
    folder, destination = Path(folder).resolve(), Path(destination)
    manifest = verify(folder)
    if destination.exists():
        raise ValueError('restore_requires_new_directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_name('.restore-' + uuid4().hex)
    pending.mkdir(mode=0o700)
    try:
        for name in manifest['files']:
            target = pending / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(folder / name, target)
            os.chmod(target, 0o600)
        atomic(pending / 'RECOVERY_HOLD', {'reason': 'Review restored budgets, tasks and message outcomes before enabling execution',
            'source_backup': folder.name, 'restored_at': stamp(), 'code_ref': manifest['code_ref']})
        pending.rename(destination)
    except BaseException:
        shutil.rmtree(pending)
        raise
    return {'restored': True, 'recovery_hold': True, 'files': len(manifest['files'])}


def retention(destination, *, apply=False, now=None):
    destination = Path(destination)
    clock = time.time() if now is None else now
    with locked(destination):
        valid, protected = [], []
        for folder in destination.glob('backup-*'):
            if not folder.is_dir() or folder.is_symlink():
                continue
            try:
                manifest = verify(folder)
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                protected.append(folder.name)
                continue
            valid.append((manifest['created_epoch'], folder))
        valid.sort(key=lambda row: row[0], reverse=True)
        candidates = [folder for created, folder in valid[POLICY['backup_minimum_count']:]
            if created < clock - POLICY['backup_retention_days'] * 86400 and not (folder / 'PINNED').exists()]
        if apply:
            for folder in candidates:
                shutil.rmtree(folder)
        return {'dry_run': not apply, 'candidates': [p.name for p in candidates], 'protected_invalid': protected,
            'deleted': len(candidates) if apply else 0}


def health(root, *, now=None):
    clock = time.time() if now is None else now
    root = Path(root)
    try:
        worker = json.loads((root / 'health/worker.json').read_text())
        age = clock - worker['epoch']
        healthy = 0 <= age < POLICY['worker_stale_seconds'] and worker['status'] == 'running'
        return {'healthy': healthy, 'instance': worker['instance'], 'reason': 'running' if healthy else worker['status'] if worker['status'] != 'running' else 'heartbeat_stale',
            'heartbeat_age_seconds': max(0, age)}
    except (OSError, ValueError, KeyError, TypeError):
        return {'healthy': False, 'instance': None, 'reason': 'heartbeat_missing'}


def alert(root, event, severity='ERROR'):
    folder = Path(root) / 'health'
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(folder / 'alerts.jsonl', maxBytes=POLICY['alert_max_bytes'], backupCount=POLICY['alert_backup_count'])
    try:
        record = logging.LogRecord('maintenance', logging.INFO, '', 0, json.dumps({'at': stamp(), 'severity': severity, 'event': event}), (), None)
        handler.emit(record)
        os.chmod(folder / 'alerts.jsonl', 0o600)
    finally:
        handler.close()
    print(json.dumps({'timestamp': stamp(), 'severity': severity, 'event': event}), flush=True)


def tick(root, destination, *, code_ref='unknown', now=None, prune=False):
    root, destination = Path(root), Path(destination)
    clock = time.time() if now is None else now
    state_path = root / 'health/maintenance.json'
    try:
        previous = json.loads(state_path.read_text())
    except (OSError, ValueError):
        previous = {}
    if not isinstance(previous, dict):
        previous = {}
    worker = health(root, now=clock)
    prior_worker = previous.get('worker', {})
    if worker['healthy'] != prior_worker.get('healthy'):
        alert(root, 'worker.recovered' if worker['healthy'] else 'worker.unavailable', 'INFO' if worker['healthy'] else 'ERROR')
    elif worker['healthy'] and worker['instance'] != prior_worker.get('instance'):
        alert(root, 'worker.restarted', 'WARNING')
    state = {**previous, 'epoch': clock, 'worker': worker, 'policy': POLICY}
    retry_interval = 300 if state.get('backup_error') else POLICY['backup_interval_seconds']
    if clock - state.get('backup_attempt_epoch', 0) >= retry_interval:
        state['backup_attempt_epoch'] = clock
        try:
            state['last_backup'] = backup(root, destination, code_ref=code_ref, now=clock)
            state.update(backup_epoch=clock, backup_error=None)
            if previous.get('backup_error'):
                alert(root, 'backup.recovered', 'INFO')
            state['retention'] = retention(destination, apply=prune, now=clock)
        except (OSError, ValueError, sqlite3.Error) as error:
            if previous.get('backup_error') != type(error).__name__:
                alert(root, 'backup.failed')
            state['backup_error'] = type(error).__name__
    atomic(state_path, state)
    return state


def status(root):
    root = Path(root)
    worker = health(root)
    try:
        state = json.loads((root / 'health/maintenance.json').read_text())
        fresh = 0 <= time.time() - state['epoch'] < 120
    except (OSError, ValueError, KeyError, TypeError):
        state, fresh = {}, False
    return {'worker': worker, 'maintenance_healthy': fresh,
        'backup_healthy': bool(fresh and state.get('backup_epoch') and not state.get('backup_error')
            and time.time() - state['backup_epoch'] < POLICY['backup_interval_seconds'] * 2),
        'last_backup_at': state.get('backup_epoch'), 'recovery_hold': (root / 'RECOVERY_HOLD').exists()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('serve', 'once', 'backup', 'verify', 'restore', 'retention'))
    parser.add_argument('--root', type=Path, default=Path(os.getenv('TRACKING_ROOT', '/app/runtime')))
    parser.add_argument('--backups', type=Path, default=Path(os.getenv('IBB_BACKUP_ROOT', '/app/backups')))
    parser.add_argument('--source', type=Path)
    parser.add_argument('--destination', type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.command == 'verify':
        result = verify(args.source)
        print(json.dumps({'verified': True, 'files': len(result['files'])}))
    elif args.command == 'restore':
        print(json.dumps(restore(args.source, args.destination)))
    elif args.command == 'retention':
        print(json.dumps(retention(args.backups, apply=args.apply)))
    elif args.command == 'backup':
        print(json.dumps(backup(args.root, args.backups, code_ref=os.getenv('IBB_CODE_REF', 'unknown'))))
    else:
        while True:
            tick(args.root, args.backups, code_ref=os.getenv('IBB_CODE_REF', 'unknown'), prune=os.getenv('IBB_BACKUP_PRUNE') == '1')
            if args.command == 'once':
                return
            time.sleep(5)


if __name__ == '__main__':
    main()
