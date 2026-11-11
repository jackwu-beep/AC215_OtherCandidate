"""Run with the locked tools/vertex environment; compilation makes no cloud calls."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts.vertex_pipeline import compile_pipeline

ROOT = Path(__file__).resolve().parents[1]


class VertexPipelineTests(unittest.TestCase):
    def test_graph_has_managed_training_and_no_cached_steps(self):
        config = json.loads((ROOT / 'config/vertex.json').read_text())
        image = 'us-east1-docker.pkg.dev/ac215-507917/inspectbeforebuy/training@sha256:' + '1' * 64
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pipeline.json'
            compile_pipeline(image, config, path)
            spec = json.loads(path.read_text())
        tasks = spec['root']['dag']['tasks']
        self.assertEqual(len(tasks), 3)
        self.assertTrue(all(not t.get('cachingOptions', {}).get('enableCache', False) for t in tasks.values()))
        raw = json.dumps(spec)
        for value in ('CustomJob', 'n1-standard-4', '7200s', config['training_account'], image):
            self.assertIn(value, raw)
        self.assertNotIn('WANDB_API_KEY', raw)

    def test_mutable_image_tag_rejected(self):
        with self.assertRaises(ValueError):
            compile_pipeline('image:latest', {}, '/tmp/not-written.json')

    def test_ambiguous_submission_cannot_create_second_job(self):
        from scripts import vertex
        class MemoryBlob:
            objects = {}
            def __init__(self, uri):
                self.uri = uri
            def upload_from_string(self, value, *, if_generation_match):
                if if_generation_match != 0 or self.uri in self.objects:
                    raise ValueError('create-only conflict')
                self.objects[self.uri] = value
        config = json.loads((ROOT / 'config/vertex.json').read_text())
        receipt = {'config_sha256': vertex.sha256(ROOT / 'config/vertex.json'),
                   'image': 'image@sha256:' + '1' * 64, 'input': {'uri': 'gs://bucket/input', 'sha256': 'x'}}
        MemoryBlob.objects = {}
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / 'pipeline.json'
            template.write_text('{}')
            with patch.object(vertex, 'preflight', return_value={'ready': True}), \
                 patch.object(vertex, 'gs_blob', MemoryBlob), \
                 patch('google.cloud.aiplatform.init'), patch('google.cloud.aiplatform.PipelineJob') as job:
                job.return_value.submit.side_effect = TimeoutError('unknown remote outcome')
                with self.assertRaises(TimeoutError):
                    vertex.submit(config, 'duplicate-test', receipt, template)
                with self.assertRaisesRegex(ValueError, 'create-only'):
                    vertex.submit(config, 'duplicate-test', receipt, template)
                self.assertEqual(job.return_value.submit.call_count, 1)
