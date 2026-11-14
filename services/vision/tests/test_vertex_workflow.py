"""Integrity and transport checks; no external credentials or paid calls."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps

from inspectbeforebuy_vision import vertex_workflow as workflow
from inspectbeforebuy_vision.preparation import sha256, write_json


class MemoryBlob:
    objects = {}
    def __init__(self, uri):
        self.uri = uri
    def upload_from_filename(self, path, *, if_generation_match):
        self.upload_from_string(Path(path).read_bytes(), if_generation_match=if_generation_match)
    def upload_from_string(self, value, *, if_generation_match, **kwargs):
        if if_generation_match != 0 or self.uri in self.objects:
            raise ValueError('create-only conflict')
        self.objects[self.uri] = value.encode() if isinstance(value, str) else value
    def download_as_bytes(self):
        return self.objects[self.uri]
    def download_to_filename(self, path):
        Path(path).write_bytes(self.download_as_bytes())


class VertexIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def fixture(self):
        samples, original = [], []
        for index, part in enumerate(('train', 'train', 'val', 'test')):
            path = self.root / f'raw/{index}.png'
            path.parent.mkdir(exist_ok=True)
            image = Image.new('RGB', (70 + index, 80), (index * 40, 60, 120))
            image.save(path)
            buffer = io.BytesIO()
            ImageOps.grayscale(image).convert('RGB').save(buffer, format='PNG')
            row = {'sample_id': str(index), 'group_id': str(index), 'split': part,
                   'label': 'crack' if index % 2 else 'no_crack', 'source_path': f'raw/{index}.png',
                   'source_sha256': sha256(path), 'source_pixel_sha256': str(index),
                   'path': f'gray/{index}.png', 'sha256': hashlib.sha256(buffer.getvalue()).hexdigest()}
            target = self.root / row['path']
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(buffer.getvalue())
            samples.append(row)
            original.append({**row, 'sha256': row['source_sha256']})
        write_json(self.root / workflow.SPLIT, {'samples': samples})
        write_json(self.root / workflow.ORIGINAL_SPLIT, {'samples': original})
        write_json(self.root / workflow.CONFIG, {'preprocessing': {
            'size': 224, 'padding_rgb': [123, 116, 103], 'color_mode': 'grayscale_rgb'}})
        for name in (workflow.BACKBONE, workflow.INITIAL + '/classifier_head.pt'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
        write_json(self.root / workflow.INITIAL / 'manifest.json', {
            'backbone_sha256': sha256(self.root / workflow.BACKBONE),
            'head_sha256': sha256(self.root / workflow.INITIAL / 'classifier_head.pt')})
        return samples

    def test_prepare_exact_gray_and_letterbox(self):
        rows = self.fixture()
        with patch.object(workflow, 'COUNTS', {'train': 2, 'val': 1, 'test': 1}):
            result = workflow.prepare(self.root)
            self.assertEqual(len(result['images']), 4)
            for row in rows:
                self.assertEqual(sha256(self.root / row['path']), row['sha256'])
                with Image.open(self.root / 'data/processed/vertex224' / (row['sample_id'] + '.png')) as image:
                    self.assertEqual(image.size, (224, 224))
            self.assertEqual(workflow.prepare(self.root), result)

    def test_encoding_only_difference_preserves_frozen_bytes(self):
        rows = self.fixture()
        target = self.root / rows[0]['path']
        with Image.open(target) as im:
            im.save(target, compress_level=0)
        rows[0]['sha256'] = sha256(target)
        write_json(self.root / workflow.SPLIT, {'samples': rows})
        with patch.object(workflow, 'COUNTS', {'train': 2, 'val': 1, 'test': 1}):
            report = workflow.prepare(self.root)
        self.assertFalse(report['images'][0]['encoding_identical'])
        self.assertTrue(report['images'][0]['pixels_identical'])
        self.assertEqual(sha256(target), rows[0]['sha256'])

    def test_changed_frozen_bytes_and_pixels_rejected(self):
        rows = self.fixture()
        target = self.root / rows[0]['path']
        Image.new('RGB', (70, 80), (255, 255, 255)).save(target)
        with patch.object(workflow, 'COUNTS', {'train': 2, 'val': 1, 'test': 1}):
            with self.assertRaisesRegex(ValueError, 'missing or changed'):
                workflow.prepare(self.root)
            rows[0]['sha256'] = sha256(target)
            write_json(self.root / workflow.SPLIT, {'samples': rows})
            with self.assertRaisesRegex(ValueError, 'pixels differ'):
                workflow.prepare(self.root)

    def test_corrupted_source_rejected(self):
        rows = self.fixture()
        (self.root / rows[0]['source_path']).write_bytes(b'changed')
        with patch.object(workflow, 'COUNTS', {'train': 2, 'val': 1, 'test': 1}):
            with self.assertRaisesRegex(ValueError, 'source image changed'):
                workflow.prepare(self.root)

    def test_split_membership_rejected(self):
        rows = self.fixture()
        rows[0]['split'], rows[2]['split'] = 'val', 'train'
        write_json(self.root / workflow.SPLIT, {'samples': rows})
        with patch.object(workflow, 'COUNTS', {'train': 2, 'val': 1, 'test': 1}):
            with self.assertRaisesRegex(ValueError, 'membership'):
                workflow.verify_split(self.root)

    def test_duplicate_sample_rejected(self):
        rows = self.fixture()
        rows[1]['sample_id'] = rows[0]['sample_id']
        write_json(self.root / workflow.SPLIT, {'samples': rows})
        with self.assertRaisesRegex(ValueError, 'identity'):
            workflow.verify_split(self.root)

    def test_group_leakage_rejected(self):
        rows = self.fixture()
        original = workflow.read_json(self.root / workflow.ORIGINAL_SPLIT)
        rows[2]['group_id'] = rows[0]['group_id']
        original['samples'][2]['group_id'] = rows[0]['group_id']
        write_json(self.root / workflow.SPLIT, {'samples': rows})
        write_json(self.root / workflow.ORIGINAL_SPLIT, original)
        with patch.object(workflow, 'COUNTS', {'train': 2, 'val': 1, 'test': 1}):
            with self.assertRaisesRegex(ValueError, 'cross-split'):
                workflow.verify_split(self.root)

    def test_archive_roundtrip_and_duplicate_publication(self):
        MemoryBlob.objects = {}
        source = self.root / 'source'
        source.mkdir()
        (source / 'weights.bin').write_bytes(b'checkpoint')
        (source / 'alias').symlink_to(source / 'weights.bin')
        with patch.object(workflow, 'gs_blob', MemoryBlob):
            descriptor = workflow.publish(source, 'gs://test/run')
            target = self.root / 'restored'
            target.mkdir()
            report = workflow.restore(descriptor, target)
            self.assertEqual(report['file_count'], 1)
            self.assertEqual((target / 'weights.bin').read_bytes(), b'checkpoint')
            with self.assertRaisesRegex(ValueError, 'create-only'):
                workflow.publish(source, 'gs://test/run')
            MemoryBlob.objects['gs://test/run/bundle.tar.gz'] = b'corrupt'
            with self.assertRaisesRegex(ValueError, 'archive checksum'):
                workflow.restore(descriptor, self.root / 'bad')

    def test_manifest_corruption_and_path_traversal(self):
        MemoryBlob.objects = {'gs://test/manifest': b'{}'}
        with patch.object(workflow, 'gs_blob', MemoryBlob):
            with self.assertRaisesRegex(ValueError, 'manifest checksum'):
                workflow.restore({'uri': 'gs://test/manifest', 'sha256': 'bad'}, self.root)
        for value in ('../escape', '/etc/passwd'):
            with self.assertRaises(ValueError):
                workflow.safe_path(self.root, value)

    def test_run_identifier(self):
        for value in ('../bad', '', 'UPPER', 'x' * 49):
            with self.assertRaises(ValueError):
                workflow.run_id(value)
        self.assertEqual(workflow.run_id('ms3-test-1'), 'ms3-test-1')


if __name__ == '__main__':
    unittest.main()
