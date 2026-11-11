"""Orchestration/fencing regressions. No cloud calls or paid jobs."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import cloud_training as cli
from inspectbeforebuy_vision import cloudrun_workflow as worker


class Blob:
    objects = {}
    def __init__(self, uri):
        self.uri = uri
    def upload_from_string(self, value, *, if_generation_match, **kwargs):
        if if_generation_match != 0 or self.uri in self.objects:
            raise ValueError('duplicate claim')
        self.objects[self.uri] = value.encode()
    def download_as_bytes(self):
        return self.objects[self.uri]


class CloudTrainingTests(unittest.TestCase):
    def setUp(self):
        Blob.objects = {}

    def test_sequence_waits_for_each_job_without_retry(self):
        config = {'project': 'test', 'region': 'us-east1'}
        spec = cli.workflow_spec(config, {'job_prefix': 'ibb-test'})
        steps = spec['main']['steps']
        self.assertEqual([next(iter(s)) for s in steps], ['prepare', 'train', 'evaluate', 'complete'])
        for stage, step in zip(worker.STAGES, steps):
            body = step[stage]
            self.assertEqual(body['args']['connector_params']['timeout'], 7500)
            self.assertNotIn('connector_params', body)
            self.assertTrue(body['args']['name'].endswith('ibb-test-' + stage))
            self.assertNotIn('retry', body)
        self.assertNotIn('API_KEY', json.dumps(spec))

    def test_claim_rejects_duplicate_prepare_and_foreign_execution(self):
        with patch.object(worker, 'gs_blob', Blob):
            worker.claim_stage('gs://test/r', 'prepare', 'workflow1', {'input': 'hash'})
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                worker.claim_stage('gs://test/r', 'prepare', 'workflow1', {'input': 'hash'})
            with self.assertRaisesRegex(ValueError, 'different'):
                worker.claim_stage('gs://test/r', 'train', 'workflow2', {'input': 'hash'})
            with self.assertRaisesRegex(ValueError, 'different'):
                worker.claim_stage('gs://test/r', 'train', 'workflow1', {'input': 'changed'})
            worker.claim_stage('gs://test/r', 'train', 'workflow1', {'input': 'hash'})
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                worker.claim_stage('gs://test/r', 'train', 'workflow1', {'input': 'hash'})

    def test_ambiguous_submission_cannot_repeat(self):
        deployment = {'build': {'image': 'pinned', 'input': 'hashed'}, 'workflow': {'name': 'projects/p/locations/r/workflows/w', 'revisionId': '1'}, 'workflow_sha256': 'hash'}
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli, 'gs_blob', Blob), \
             patch.object(cli, 'gcloud', return_value={'revisionId': '1'}), \
             patch.object(cli, 'request', side_effect=TimeoutError('unknown outcome')) as call:
            with self.assertRaises(TimeoutError):
                cli.submit({'prefix': 'gs://test/ms3', 'project': 'p', 'region': 'r'}, 'demo', deployment, Path(tmp))
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                cli.submit({'prefix': 'gs://test/ms3', 'project': 'p', 'region': 'r'}, 'demo', deployment, Path(tmp))
            self.assertEqual(call.call_count, 1)

    def test_execution_resource_must_be_an_execution(self):
        name = 'projects/p/locations/r/jobs/j/executions/e'
        self.assertEqual(cli.execution_resource({'name': name}), name)
        self.assertEqual(cli.execution_resource({'response': {'name': name}}), name)
        with self.assertRaises(ValueError):
            cli.execution_resource({'name': 'projects/p/locations/r/operations/op'})

    def test_one_thread_stage_reuses_training_and_evaluation(self):
        from inspectbeforebuy_vision import vertex_workflow
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'config').mkdir()
            (root / 'config/vertex.json').write_text(json.dumps({'wandb_entity': 'team', 'wandb_project': 'project'}))
            (root / 'train-context.json').write_text('{}')
            with patch.object(vertex_workflow, 'train') as train, patch.object(vertex_workflow, 'evaluate') as evaluate:
                worker.local_stage('train', root, 'test')
                worker.local_stage('evaluate', root, 'test')
                self.assertEqual(train.call_args.kwargs['threads'], 1)
                self.assertEqual(evaluate.call_args.kwargs['threads'], 1)
