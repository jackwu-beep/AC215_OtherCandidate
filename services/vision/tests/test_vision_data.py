import hashlib
import io
import json
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/vision/src')]

from inspectbeforebuy_vision.data_audit import audit
from inspectbeforebuy_vision.dataset import install


def package(entries: list) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buffer.getvalue()


def source(content: bytes) -> dict:
    return {'dataset_version': 'screen_crack_v1', 'size_bytes': len(content),
            'sha256': hashlib.sha256(content).hexdigest(), 'md5': hashlib.md5(content).hexdigest(),
            'download_url': 'https://example.invalid/dataset.zip'}


class VisionDataTests(unittest.TestCase):
    def test_download_install_and_idempotent_reuse(self):
        content = package([('project_data/train/cracked/sample.txt', b'original')])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch('urllib.request.urlopen', return_value=io.BytesIO(content)) as request:
                first = install(root, source(content))
                second = install(root, source(content))
            self.assertFalse(first['cached'])
            self.assertTrue(second['cached'])
            request.assert_called_once()

    def test_checksum_failure_cleans_partial_download(self):
        content = package([('sample.txt', b'original')])
        pin = source(content)
        pin['sha256'] = '0' * 64
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch('urllib.request.urlopen', return_value=io.BytesIO(content)):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    install(root, pin)
            self.assertEqual(list((root / 'data/raw').iterdir()), [])

    def test_modified_install_is_rejected_without_overwrite(self):
        content = package([('sample.txt', b'original')])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data/raw').mkdir(parents=True)
            (root / 'data/raw/screen_crack_v1.zip').write_bytes(content)
            install(root, source(content))
            target = root / 'data/raw/screen_crack_v1/sample.txt'
            target.write_bytes(b'modified')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                install(root, source(content))
            self.assertEqual(target.read_bytes(), b'modified')

    def test_unsafe_archive_members_never_escape(self):
        for name in ('../outside.txt', '/outside.txt', 'C:/outside.txt', 'folder\\outside.txt'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'data/raw').mkdir(parents=True)
                content = package([(name, b'unsafe')])
                (root / 'data/raw/screen_crack_v1.zip').write_bytes(content)
                with self.assertRaisesRegex(ValueError, 'unsafe'):
                    install(root, source(content))
                self.assertFalse((root / 'data/raw/screen_crack_v1').exists())
                self.assertFalse((root / 'data/outside.txt').exists())
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            entry = zipfile.ZipInfo('link')
            entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(entry, '../outside.txt')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data/raw').mkdir(parents=True)
            content = buffer.getvalue()
            (root / 'data/raw/screen_crack_v1.zip').write_bytes(content)
            with self.assertRaisesRegex(ValueError, 'unsafe'):
                install(root, source(content))

    def test_duplicate_audit_bad_images_and_repeatability(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data/manifests').mkdir(parents=True)
            data = root / 'data/raw/screen_crack_v1/project_data'
            for name, color in (('train/cracked/a.png', 'black'), ('valid/cracked/b.png', 'black'),
                                ('test/not_cracked/c.png', 'white')):
                path = data / name
                path.parent.mkdir(parents=True, exist_ok=True)
                Image.new('RGB', (32, 48), color).save(path)
            (data / 'train/cracked/broken.jpg').write_bytes(b'not an image')
            (data / '.DS_Store').write_bytes(b'metadata')
            first = audit(root, {'dataset_version': 'screen_crack_v1', 'sha256': 'a' * 64})
            manifest = (root / 'data/manifests/vision_raw_v1.json').read_bytes()
            second = audit(root, {'dataset_version': 'screen_crack_v1', 'sha256': 'a' * 64})
            self.assertEqual(first, second)
            self.assertEqual(manifest, (root / 'data/manifests/vision_raw_v1.json').read_bytes())
            self.assertEqual(first['valid_images'], 3)
            self.assertEqual(len(first['rejected_images']), 1)
            self.assertEqual(first['metadata_files_ignored'], 1)
            self.assertEqual(first['cross_split_exact_groups'], 1)
            self.assertEqual(first['cross_split_pixel_groups'], 1)
            self.assertFalse(first['training_ready'])
            self.assertFalse(first['publisher_split_accepted'])
            records = json.loads(manifest)['samples']
            duplicates = [r for r in records if r['label'] == 'crack']
            self.assertEqual(duplicates[0]['candidate_group_id'], duplicates[1]['candidate_group_id'])


if __name__ == '__main__':
    unittest.main()
