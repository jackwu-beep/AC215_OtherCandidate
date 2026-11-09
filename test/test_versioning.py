"""Real SQLite recovery plus malformed/tampered release boundary checks; no cloud calls."""
import json
import sqlite3
import tempfile
import unittest
import sys
import types
from pathlib import Path
from unittest.mock import patch

from scripts.versioning_common import digest, identifier, inside, read, seal, verify, write
from scripts.data_versioning import reject_credentials, restore_assets
from scripts.runtime_backup import backup_local, restore_local, verify_backup, cloud_bucket, transfer_backup
from scripts.model_smoke import check_policy


class IntegrityTests(unittest.TestCase):
    def test_inventory_detects_missing_changed_and_extra_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            asset=root/'image.png'
            asset.write_bytes(b'original')
            seal(root,{'schema_version':'example-v1'})
            verify(root,'example-v1')
            asset.write_bytes(b'changed')
            with self.assertRaises(ValueError): verify(root)
            asset.write_bytes(b'original')
            (root/'partial.download').write_bytes(b'partial')
            with self.assertRaises(ValueError): verify(root)
            (root/'partial.download').unlink()
            asset.unlink()
            with self.assertRaises(ValueError): verify(root)

    def test_path_traversal_and_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for value in ('../secret','/etc/passwd'):
                with self.assertRaises(ValueError): inside(root,value)
            (root/'link').symlink_to('/etc')
            with self.assertRaises(ValueError): inside(root,'link/passwd')
            with self.assertRaises(ValueError): identifier('../unsafe')

    def test_manifest_cannot_escape_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            write(root/'manifest.json',{'files':{'../secret':{'sha256':'x','bytes':1}}})
            with self.assertRaises(ValueError): verify(root)

    def test_public_listing_rejects_nested_credentials(self):
        reject_credentials({'raw':[{'title':'Public listing'}]})
        with self.assertRaises(ValueError): reject_credentials({'raw':[{'Authorization':'Bearer secret'}]})

    def test_activation_requires_api_provenance_compatibility(self):
        root=Path(__file__).resolve().parents[1]
        model=read(root/'artifacts/vision/resnet18-head-v2/manifest.json')
        policy={key:model[key] for key in ('model_version','dataset_version','head_sha256','backbone_sha256')}
        policy.update(preprocessing_version=model['config']['preprocessing']['version'],
                      threshold=model['confidence_threshold'],execution_mode='live')
        check_policy(model,policy)
        check_policy(model, {model['model_version']: policy})
        with self.assertRaisesRegex(ValueError,'not approve'): check_policy(model,{**policy,'model_version':'another-run'})
        release=read(root/'artifacts/vision/resnet18-layer4-gray-v1/manifest.json')
        release_policy={key:release[key] for key in ('model_version','dataset_version','head_sha256','backbone_sha256')}
        release_policy.update(preprocessing_version=release['config']['preprocessing']['version'],
                              threshold=release['confidence_threshold'],execution_mode='live')
        approved={model['model_version']: policy, release['model_version']: release_policy}
        check_policy(release, approved)
        with self.assertRaisesRegex(ValueError,'not approve'):
            check_policy({**release,'head_sha256':'0'*64}, approved)


class RecoveryTests(unittest.TestCase):
    def source(self, root):
        source=root/'source'
        source.mkdir()
        (source/'attachments').mkdir()
        image=source/'attachments/image'
        image.write_bytes(b'original image bytes')
        sha=digest(image)
        image.rename(image.with_name(sha))
        payload=json.dumps({'images':[{'image_id':'img_one','sha256':sha}],
                            'buyer_profile':{'profile':{'name':'Historical requirements'}}})
        with sqlite3.connect(source/'tracking.sqlite3') as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''CREATE TABLE trackers(id TEXT,revision INTEGER,payload TEXT);
             CREATE TABLE revisions(id TEXT,revision INTEGER,payload TEXT);
             CREATE TABLE ebay_imports(tracker_id TEXT);
             CREATE TABLE inspections(id TEXT,status TEXT,payload TEXT);''')
            db.execute('INSERT INTO trackers VALUES(?,?,?)',('one',2,payload))
            db.execute('INSERT INTO revisions VALUES(?,?,?)',('one',1,payload))
            db.execute('INSERT INTO revisions VALUES(?,?,?)',('one',2,payload))
            db.execute('INSERT INTO ebay_imports VALUES(?)',('one',))
            db.execute('INSERT INTO inspections VALUES(?,?,?)',('run','running',json.dumps({'status':'running'})))
        return source,sha

    def test_corruption_recovery_preserves_history_images_and_interrupts_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source,sha=self.source(root)
            backup=root/'backup'
            backup_local(source,backup,'example','revision-a')
            self.assertFalse(any(name.endswith(('-wal','-shm')) for name in read(backup/'manifest.json')['files']))
            (source/'tracking.sqlite3').write_bytes(b'corrupted')
            restore=root/'restored'
            result=restore_local(backup,restore,'revision-a')
            self.assertEqual(result['tables']['revisions'],2)
            self.assertEqual(digest(restore/'attachments'/sha),sha)
            with sqlite3.connect(restore/'tracking.sqlite3') as db:
                self.assertEqual(db.execute('SELECT status FROM inspections').fetchone()[0],'interrupted')
                self.assertIn('Historical requirements',db.execute('SELECT payload FROM trackers').fetchone()[0])
            with self.assertRaises(ValueError): restore_local(backup,restore,'revision-a')
            with self.assertRaises(ValueError): restore_local(backup,root/'wrong','revision-b')

    def test_corrupt_backup_and_missing_attachment_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source,sha=self.source(root)
            backup=root/'backup'
            backup_local(source,backup,'example','revision-a')
            (backup/'attachments'/sha).unlink()
            with self.assertRaises(ValueError): verify_backup(backup)
            with self.assertRaises(ValueError): restore_local(backup,root/'dest','revision-a')
            self.assertFalse((root/'dest').exists())

    def test_orphaned_revision_prevents_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source,_=self.source(root)
            with sqlite3.connect(source/'tracking.sqlite3') as db: db.execute('DELETE FROM revisions')
            with self.assertRaises(ValueError): backup_local(source,root/'backup','example','revision-a')
            self.assertFalse((root/'backup').exists())

    def test_failed_cloud_upload_has_no_completion_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source,_=self.source(root)
            backup=root/'backup'
            backup_local(source,backup,'example','revision-a')
            from unittest.mock import Mock
            bucket=Mock()
            commit=Mock()
            commit.exists.return_value=False
            blob=Mock()
            blob.upload_from_filename.side_effect=OSError('simulated interrupted upload')
            bucket.blob.side_effect=lambda name: commit if name.endswith('/manifest.json') else blob
            with patch('scripts.runtime_backup.cloud_bucket',return_value=(bucket,'private')):
                with self.assertRaises(OSError): transfer_backup(backup,'example')
            commit.upload_from_filename.assert_not_called()


class CloudPrivacyTests(unittest.TestCase):
    def check_bucket(self,pap='enforced',members=(),permissions=None):
        from unittest.mock import Mock
        bucket=Mock()
        bucket.iam_configuration.public_access_prevention=pap
        bucket.get_iam_policy.return_value=types.SimpleNamespace(bindings=[{'members':set(members)}])
        bucket.test_iam_permissions.return_value=permissions if permissions is not None else [
            'storage.objects.create','storage.objects.get','storage.objects.list']
        storage=types.SimpleNamespace(Client=lambda:types.SimpleNamespace(bucket=lambda name:bucket))
        google=types.ModuleType('google')
        cloud=types.ModuleType('google.cloud')
        cloud.storage=storage
        google.cloud=cloud
        with patch.dict(sys.modules,{'google':google,'google.cloud':cloud}), patch(
            'scripts.runtime_backup.read',return_value={'gcs_base_url':'gs://private-bucket/releases'}):
            return cloud_bucket()

    def test_private_bucket_with_required_permissions_passes(self):
        _,prefix=self.check_bucket()
        self.assertEqual(prefix,'releases')

    def test_public_prevention_must_be_enforced(self):
        with self.assertRaisesRegex(ValueError,'public access prevention'): self.check_bucket(pap='inherited')

    def test_public_iam_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'public principals'): self.check_bucket(members=['allUsers'])

    def test_missing_object_permissions_rejected(self):
        with self.assertRaisesRegex(ValueError,'required object permissions'): self.check_bucket(permissions=['storage.objects.get'])


if __name__=='__main__': unittest.main()
