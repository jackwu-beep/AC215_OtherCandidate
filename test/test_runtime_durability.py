from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from inspectbeforebuy_api.runtime_history import put, get
from inspectbeforebuy_api.runtime_maintenance import atomic, backup, verify, restore, retention, tick, health, status, POLICY
from inspectbeforebuy_api.tracking_store import Store
from test import test_investigator as fixtures


class HistoryTests(unittest.TestCase):
    setUp = fixtures.InvestigatorTests.setUp
    tearDown = fixtures.InvestigatorTests.tearDown
    create = fixtures.InvestigatorTests.create
    current = fixtures.InvestigatorTests.current

    def test_every_distinct_saved_state_has_an_immutable_snapshot_even_at_same_revision(self):
        self.create()
        first = self.current()
        with self.engine.repo.store.connect() as db:
            modified = {**first, 'status': 'NEEDS_REVIEW'}
            self.engine.repo._write(db, modified)
            self.engine.repo._write(db, modified)
        history = self.engine.repo.snapshots(first['case_id'])
        self.assertEqual(len(history), 2)
        self.assertEqual(self.engine.repo.snapshots(first['case_id'], 1)['state'], first)
        self.assertEqual(self.engine.repo.snapshots(first['case_id'], 2)['state'], modified)
        self.assertEqual(history[0]['revision'], history[1]['revision'])

    def test_transaction_rollback_cannot_leave_a_snapshot_of_uncommitted_state(self):
        self.create(); before = self.current()
        with self.assertRaises(RuntimeError):
            with self.engine.repo.store.connect() as db:
                self.engine.repo._write(db, {**before, 'status': 'BROKEN'})
                raise RuntimeError('rollback')
        self.assertEqual(self.current(), before)
        self.assertEqual(len(self.engine.repo.snapshots(before['case_id'])), 1)

    def test_history_get_is_readonly_and_does_not_invoke_model(self):
        self.create(); identity = self.current()['case_id']
        with patch.object(self.engine.model, 'complete', side_effect=AssertionError('no_model')):
            result = self.client.get('/investigations/' + identity + '/snapshots').json()
            response = self.client.get('/investigations/' + identity + '/snapshots/1')
        self.assertEqual(len(result), 1)
        self.assertEqual(response.json()['state'], self.current())

    def test_upgrade_baselines_existing_state_without_fabricating_old_versions(self):
        self.create(); identity = self.current()['case_id']
        with self.app.state.store.connect() as db:
            db.execute('DELETE FROM research_snapshots WHERE case_id=?', (identity,))
        from inspectbeforebuy_api.investigation_store import InvestigationRepository
        for _ in range(2):
            InvestigationRepository(self.app.state.store)
        history = self.engine.repo.snapshots(identity)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['reason'], 'baseline_on_upgrade')

    def test_identical_context_is_shared_and_restores_exact_json_types(self):
        with self.app.state.store.connect() as db:
            shared = {'text': 'exact context ' * 3000, 'null': None, 'flag': False, 'values': [1, '1', True]}
            values = [{'context': shared, 'turn': n} for n in range(8)]
            keys = [put(db, row) for row in values]
            self.assertEqual([get(db, key) for key in keys], values)
            stored = db.execute('SELECT SUM(length(payload)) FROM research_payloads').fetchone()[0]
        self.assertLess(stored, len(json.dumps(values)) / 2)

    def test_content_hash_corruption_fails_closed(self):
        with self.app.state.store.connect() as db:
            key = put(db, {'original': 1})
            db.execute('UPDATE research_payloads SET payload=? WHERE id=?', ('{"type":"literal","value":2}', key))
            with self.assertRaisesRegex(ValueError, 'integrity'):
                get(db, key)

    def test_model_input_is_referenced_in_storage_and_expanded_in_trace(self):
        self.create(); identity = self.current()['case_id']; self.engine.run_once()
        trace = self.engine.repo.trace(identity)
        self.assertTrue(trace['model_requests'])
        with self.app.state.store.connect() as db:
            payloads = [json.loads(r[0]) for r in db.execute('SELECT payload FROM research_requests WHERE run_id=?', (identity,))]
        self.assertTrue(all('input_ref' in p and 'messages' not in p for p in payloads))
        self.assertTrue(all('messages' in p and 'config' in p for p in trace['model_requests']))
        self.assertEqual([p['messages'] for p in trace['model_requests']], self.engine.model.calls)

    def test_legacy_inline_request_still_reads_without_rewriting(self):
        self.create(); identity = self.current()['case_id']
        row = {'messages': [{'role': 'user', 'content': 'legacy'}], 'config': {}}
        with self.app.state.store.connect() as db:
            db.execute('INSERT INTO research_requests VALUES(?,?,?,?)', (identity, 'legacy', 'SUCCEEDED', json.dumps(row)))
        self.assertEqual(self.engine.repo.trace(identity)['model_requests'][0]['messages'], row['messages'])

    def test_restore_hold_prevents_all_model_and_message_execution(self):
        self.create(); root = self.app.state.store.root
        (root / 'RECOVERY_HOLD').write_text('{}')
        worker = self.app.state.purchase_agent
        with patch.object(worker.pipeline, 'sync_existing', side_effect=AssertionError('no_execution')):
            self.assertFalse(worker.run_once())

    def test_backup_and_restore_preserve_all_history_and_expanded_model_receipts(self):
        self.create(); self.engine.run_once(); identity = self.current()['case_id']
        expected = [self.engine.repo.snapshots(identity, row['sequence']) for row in self.engine.repo.snapshots(identity)]
        folder = self.app.state.store.root.parent / ('backups-' + identity)
        saved = folder / backup(self.app.state.store.root, folder)['backup']
        destination = self.app.state.store.root.parent / ('restored-' + identity)
        try:
            restore(saved, destination)
            from inspectbeforebuy_api.investigation_store import InvestigationRepository
            restored = InvestigationRepository(Store(destination))
            self.assertEqual(restored.trace(identity), self.engine.repo.trace(identity))
            self.assertEqual([restored.snapshots(identity, row['sequence']) for row in restored.snapshots(identity)], expected)
        finally:
            import shutil
            shutil.rmtree(folder, ignore_errors=True); shutil.rmtree(destination, ignore_errors=True)


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.base = Path(self.directory.name)
        self.root, self.backups = self.base / 'runtime', self.base / 'backups'
        self.env = patch.dict(os.environ, {'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': ''})
        self.env.start()
        self.store = Store(self.root)
        self.clock = time.time()

    def tearDown(self):
        self.env.stop(); self.directory.cleanup()

    def make_backup(self, age=0):
        return self.backups / backup(self.root, self.backups, now=self.clock - age)['backup']

    def heartbeat(self, instance='one', status='running', epoch=None):
        atomic(self.root / 'health/worker.json', {'instance': instance, 'status': status, 'epoch': self.clock if epoch is None else epoch})

    def test_online_wal_backup_restores_exact_rows_originals_budgets_and_private_tokens(self):
        raw = b'original evidence'; sha = hashlib.sha256(raw).hexdigest()
        self.store.artifacts.put(raw)
        (self.root / '.ebay-buyer-oauth.json').write_text('{"refresh_token":"private_fixture"}')
        with closing(sqlite3.connect(self.root / 'trial-provider-budget.sqlite3')) as db:
            db.execute('CREATE TABLE budget(value INTEGER)'); db.execute('INSERT INTO budget VALUES(6)'); db.commit()
        with self.store.connect() as db:
            db.execute('INSERT INTO ebay_previews VALUES(?,?)', ('test', '{"value":12}'))
        folder = self.make_backup(); manifest = verify(folder)
        restored = self.base / 'restored'
        self.assertTrue(restore(folder, restored)['recovery_hold'])
        self.assertEqual((restored / 'attachments' / sha).read_bytes(), raw)
        with closing(sqlite3.connect(restored / 'tracking.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT payload FROM ebay_previews').fetchone()[0], '{"value":12}')
        self.assertIn('trial-provider-budget.sqlite3', manifest['files'])
        self.assertEqual((restored / '.ebay-buyer-oauth.json').stat().st_mode & 0o777, 0o600)

    def test_corrupt_backup_cannot_restore_or_overwrite_any_existing_directory(self):
        folder = self.make_backup(); target = self.base / 'existing'; target.mkdir()
        with self.assertRaisesRegex(ValueError, 'new_directory'):
            restore(folder, target)
        (folder / 'tracking.sqlite3').write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            restore(folder, self.base / 'new')
        self.assertFalse((self.base / 'new').exists())

    def test_online_backup_excludes_an_uncommitted_writer_and_keeps_wal_consistent(self):
        with closing(sqlite3.connect(self.root / 'tracking.sqlite3')) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('INSERT INTO ebay_previews VALUES(?,?)', ('uncommitted', '{}'))
            folder = self.make_backup()
            with closing(sqlite3.connect(folder / 'tracking.sqlite3')) as saved:
                self.assertEqual(saved.execute('SELECT COUNT(*) FROM ebay_previews').fetchone()[0], 0)
                self.assertEqual(saved.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            writer.rollback()

    def test_partial_copy_failure_never_commits_or_deletes_source(self):
        reference = self.store.artifacts.put(b'evidence')
        with patch('inspectbeforebuy_api.runtime_maintenance.shutil.copyfile', side_effect=OSError('disk_full')):
            with self.assertRaises(OSError):
                self.make_backup()
        self.assertEqual(list(self.backups.glob('backup-*')), [])
        self.assertEqual(list(self.backups.glob('.pending-*')), [])
        self.assertEqual(self.store.artifacts.read(reference['sha256']), b'evidence')

    def test_backup_rejects_dangling_snapshot_references(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO research_snapshots VALUES(?,?,?)', ('case', 1, json.dumps({'state_ref': 'f' * 64})))
        with self.assertRaisesRegex(ValueError, 'integrity'):
            self.make_backup()

    def test_old_backup_is_not_pruned_until_at_least_three_verified_newer_backups_exist(self):
        oldest = self.make_backup(age=30 * 86400)
        for _ in range(2):
            self.make_backup()
        self.assertEqual(retention(self.backups, apply=True, now=self.clock)['deleted'], 0)
        self.make_backup()
        self.assertEqual(retention(self.backups, apply=True, now=self.clock)['deleted'], 1)
        self.assertFalse(oldest.exists())

    def test_bad_or_missing_original_never_commits_a_complete_backup(self):
        reference = self.store.artifacts.put(b'evidence')
        (self.root / 'attachments' / reference['sha256']).unlink()
        with self.assertRaisesRegex(ValueError, 'attachment_missing'):
            self.make_backup()
        self.assertEqual(list(self.backups.glob('backup-*')), [])
        self.assertTrue((self.root / 'tracking.sqlite3').exists())

    def test_symlinks_and_backup_inside_runtime_are_rejected(self):
        (self.root / 'attachments' / ('a' * 64)).symlink_to(self.root / 'tracking.sqlite3')
        with self.assertRaisesRegex(ValueError, 'attachment_invalid'):
            self.make_backup()
        with self.assertRaisesRegex(ValueError, 'outside_runtime'):
            backup(self.root, self.root / 'backups')

    def test_parallel_backups_are_unique_complete_and_verified(self):
        with ThreadPoolExecutor(3) as pool:
            folders = list(pool.map(lambda _: self.make_backup(), range(3)))
        self.assertEqual(len(set(folders)), 3)
        self.assertTrue(all(verify(f)['files'] for f in folders))

    def test_retention_preserves_newest_three_pins_invalid_backups_and_acceptance_files(self):
        folders = [self.make_backup(age=(20 + n) * 86400) for n in range(6)]
        (folders[-1] / 'PINNED').write_text('retain')
        invalid = self.backups / 'backup-invalid'; invalid.mkdir()
        evidence = self.backups / 'acceptance'; evidence.mkdir(); (evidence / 'report.json').write_text('{}')
        preview = retention(self.backups, now=self.clock)
        self.assertEqual(len(preview['candidates']), 2)
        self.assertTrue(all(f.exists() for f in folders))
        result = retention(self.backups, apply=True, now=self.clock)
        self.assertEqual(result['deleted'], 2)
        self.assertTrue(all(f.exists() for f in folders[:3]))
        self.assertTrue(folders[-1].exists() and invalid.exists() and evidence.exists())

    def test_automatic_backup_does_not_repeat_on_every_poll(self):
        self.heartbeat()
        for offset in (0, 5, 10):
            tick(self.root, self.backups, now=self.clock + offset)
        self.assertEqual(len(list(self.backups.glob('backup-*'))), 1)

    def test_worker_failure_recovery_and_restart_have_persistent_deduplicated_alerts(self):
        self.heartbeat(); tick(self.root, self.backups, now=self.clock)
        for offset in (80, 90):
            tick(self.root, self.backups, now=self.clock + offset)
        self.heartbeat(instance='two', epoch=self.clock + 95)
        tick(self.root, self.backups, now=self.clock + 95)
        self.heartbeat(instance='three', epoch=self.clock + 96)
        tick(self.root, self.backups, now=self.clock + 96)
        rows = [json.loads(line) for line in (self.root / 'health/alerts.jsonl').read_text().splitlines()]
        self.assertEqual([r['event'] for r in rows].count('worker.unavailable'), 1)
        self.assertEqual(rows[-2]['event'], 'worker.recovered')
        self.assertEqual(rows[-1]['event'], 'worker.restarted')

    def test_backup_failure_is_visible_and_recovers_without_leaking_exception_text(self):
        self.heartbeat()
        with patch('inspectbeforebuy_api.runtime_maintenance.backup', side_effect=OSError('SECRET')):
            value = tick(self.root, self.backups, now=self.clock)
        self.assertEqual(value['backup_error'], 'OSError')
        self.assertNotIn('SECRET', (self.root / 'health/alerts.jsonl').read_text())
        self.assertFalse(status(self.root)['backup_healthy'])
        value = tick(self.root, self.backups, now=self.clock + 301)
        self.assertIsNone(value['backup_error'])

    def test_future_heartbeat_and_stopped_worker_are_not_healthy(self):
        self.heartbeat(epoch=self.clock + 100)
        self.assertFalse(health(self.root, now=self.clock)['healthy'])
        self.heartbeat(status='stopped')
        self.assertFalse(health(self.root, now=self.clock)['healthy'])

    def test_log_rotation_bounds_local_alert_files(self):
        from inspectbeforebuy_api.runtime_maintenance import alert
        with patch.dict(POLICY, {'alert_max_bytes': 150, 'alert_backup_count': 2}):
            for _ in range(10):
                alert(self.root, 'worker.unavailable')
        self.assertLessEqual(len(list((self.root / 'health').glob('alerts.jsonl*'))), 3)

    def test_trial_launcher_builds_maintenance_and_prepares_both_private_volumes(self):
        from scripts import trial
        from types import SimpleNamespace
        calls = []
        def execute(parts, **kwargs):
            calls.append(parts)
            return SimpleNamespace(returncode=0)
        def output(parts, **kwargs):
            return 'fixture-ref' if parts[0] == 'git' else ''
        with patch('sys.argv', ['trial.py', 'start']), patch.object(trial, 'runtime_env', return_value={}), patch.object(trial.subprocess, 'run', side_effect=execute), patch.object(trial.subprocess, 'check_output', side_effect=output):
            trial.main()
        built = next(c for c in calls if 'build' in c)
        self.assertIn('runtime-maintenance', built)
        self.assertTrue(any('inspectbeforebuy_runtime_backups' in c for c in calls))
        self.assertTrue(any('inspectbeforebuy_runtime_backups:/backups' in c for c in calls))
