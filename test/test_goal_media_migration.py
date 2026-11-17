import base64
from contextlib import closing
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from inspectbeforebuy_api.goal_media import GoalMedia
from inspectbeforebuy_api.object_storage import digest
from inspectbeforebuy_api.storage_migration import compare, migrate
from inspectbeforebuy_api.tracking_store import Store
from test.test_goal_media import inspected, photo, words


class GoalMediaMigrationTests(unittest.TestCase):
    def check_migration(self, **target_options):
        with tempfile.TemporaryDirectory() as folder:
            source = Store(Path(folder) / 'source')
            target = Store(Path(folder) / 'target', **target_options)
            raw = photo()
            entry = {'data_base64': base64.b64encode(raw).decode()}
            media = GoalMedia(source, inspector=lambda *args, **kwargs: inspected(raw, words()))
            media.process('alice', 'goal', 'candidate', 'item', 'first', [entry])
            media.process('alice', 'goal', 'candidate', 'item', 'second', [entry], text='another phone')
            with source.connect() as db:
                before = db.execute('SELECT message_id,sha256,payload FROM purchase_goal_message_images ORDER BY message_id').fetchall()
            source_hash = digest(source.path.read_bytes())
            report = migrate(source.root, target)
            self.assertEqual(report['tables']['purchase_goal_image_cache']['rows'], 1)
            self.assertEqual(report['tables']['purchase_goal_message_images']['rows'], 2)
            self.assertTrue(compare(source.root, target)['matches'])
            with target.connect() as db:
                after = db.execute('SELECT message_id,sha256,payload FROM purchase_goal_message_images ORDER BY message_id').fetchall()
                references = db.execute("SELECT COUNT(*) FROM artifact_references WHERE owner_kind='goal_message_media'").fetchone()[0]
            normalize = lambda rows: [(row[0], row[1], json.loads(row[2])) for row in rows]
            self.assertEqual(normalize(before), normalize(after))
            self.assertEqual(references, 2)
            self.assertEqual(target.artifacts.read(after[0][1]), raw)
            self.assertIsNone(json.loads(after[1][2])['reading'])
            def reject_reprocessing(*args, **kwargs):
                self.fail('migrated image must use its saved OCR result')
            cached = GoalMedia(target, inspector=reject_reprocessing).inspect(entry)
            self.assertTrue(cached['cache_hit'])
            self.assertEqual(cached['reading']['value'], 95)
            self.assertTrue(migrate(source.root, target)['replayed'])
            self.assertEqual(digest(source.path.read_bytes()), source_hash)

    def test_sqlite_migration_preserves_originals_ocr_and_message_bindings(self):
        self.check_migration()

    @unittest.skipUnless(os.getenv('IBB_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL test database')
    def test_postgres_migration_preserves_originals_ocr_and_message_bindings(self):
        import psycopg2
        url = os.environ['IBB_TEST_POSTGRES_URL']
        schema = 'media_migration_' + uuid4().hex
        try:
            self.check_migration(database_url=url, database_schema=schema)
        finally:
            with closing(psycopg2.connect(url)) as db:
                db.autocommit = True
                db.cursor().execute('DROP SCHEMA IF EXISTS "' + schema + '" CASCADE')

    def test_existing_image_cache_prevents_import_into_nonempty_target(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Store(Path(folder) / 'source')
            target = Store(Path(folder) / 'target')
            raw = photo()
            media = GoalMedia(target, inspector=lambda *args, **kwargs: inspected(raw, words()))
            media.inspect({'data_base64': base64.b64encode(raw).decode()})
            with self.assertRaisesRegex(ValueError, 'migration_target_must_have_empty_domain_tables'):
                migrate(source.root, target)
