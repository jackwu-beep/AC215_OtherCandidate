"""Real local Qdrant/storage and HTTP contracts; model doubles never download weights."""
import copy
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import httpx
import numpy as np

from inspectbeforebuy_rag import local_bootstrap, main, retrieval
from inspectbeforebuy_rag.chunking import chunk_sections
from inspectbeforebuy_rag.corpus import sha256, write_json
from inspectbeforebuy_rag.evaluation import evaluate


class Tokenizer:
    def __call__(self, text, other=None, **kwargs):
        if kwargs.get('return_offsets_mapping'):
            return {'offset_mapping': [m.span() for m in re.finditer(r'\S+', text)]}
        return {'input_ids': list(range(len((text + ' ' + (other or '')).split()) + 2))}


class Embedding:
    tokenizer = Tokenizer()
    max_seq_length = 256

    def get_embedding_dimension(self):
        return 384

    def encode(self, text, **kwargs):
        vector = np.zeros(384, dtype=np.float32)
        vector[0] = 1
        return vector if isinstance(text, str) else np.tile(vector, (len(text), 1))


class Reranker:
    tokenizer = Tokenizer()

    def predict(self, pairs, **kwargs):
        return np.arange(len(pairs), dtype=np.float32)


class RetrievalContracts(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        write_json(self.root / 'config/rag_sources.json', {'corpus_version': 'unit', 'retrieval_version': 'unit'})
        self.sections = [{'section_id': 'a', 'document_title': 'Phone', 'heading': 'Battery',
                          'text': 'battery ' * 240, 'source_url': 'https://example.test/battery', 'publisher': 'apple'},
                         {'section_id': 'b', 'document_title': 'Phone', 'heading': 'Screen',
                          'text': 'screen inspection', 'source_url': 'https://example.test/screen', 'publisher': 'ebay'}]
        source = self.root / 'data/processed/unit/sections.jsonl'
        source.parent.mkdir(parents=True)
        source.write_text(''.join(json.dumps(s) + '\n' for s in self.sections))
        write_json(self.root / 'data/manifests/unit.json', {
            'source_config_sha256': sha256(self.root / 'config/rag_sources.json'),
            'corpus_hash': 'unit-corpus', 'corpus_version': 'unit',
            'sections_path': source.relative_to(self.root).as_posix(),
            'sections_sha256': sha256(source)})
        weights = self.root / 'weights/model.safetensors'
        weights.parent.mkdir()
        weights.write_bytes(b'unit model fixture, not pretrained weights')
        write_json(self.root / 'data/manifests/rag_models_v1.json', {
            role: {'model_id': role, 'revision': 'unit-revision', 'snapshot_path': 'weights',
                   'files': {'model.safetensors': sha256(weights)}} for role in ('embedding', 'reranker')})
        for patcher in (patch.dict(os.environ, {'QDRANT_LOCAL_PATH': str(self.root / 'qdrant')}),
                        patch.object(retrieval, 'SentenceTransformer', return_value=Embedding()),
                        patch.object(retrieval, 'CrossEncoder', return_value=Reranker())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.engine = retrieval.Retrieval(self.root)
        self.addCleanup(lambda: self.engine.close())

    def index(self):
        self.engine.index()
        write_json(self.engine.policy_path, {'index_hash': self.engine.expected_hash, 'default_rerank': False})

    def test_real_index_upsert_restart_and_scoped_retrieval(self):
        self.index()
        first = self.engine.verify()
        self.engine.index()
        self.assertEqual(self.engine.verify(), first)
        result = self.engine.retrieve('battery', top_k=2)
        self.assertEqual({r['section_id'] for r in result['results']}, {'a', 'b'})
        self.assertTrue(all('model_input' not in r for r in result['results']))
        scoped = self.engine.retrieve('battery', scope={'publisher': 'apple'})
        self.assertEqual([r['section_id'] for r in scoped['results']], ['a'])
        self.engine.close()
        self.engine = retrieval.Retrieval(self.root)
        self.assertEqual(self.engine.verify(), first)

    def test_tampered_disk_and_database_provenance_are_rejected(self):
        self.index()
        manifest = json.loads(self.engine.index_path.read_text())
        vectors = self.root / manifest['vectors_path']
        original = vectors.read_bytes()
        vectors.write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            self.engine.verify()
        vectors.write_bytes(original)
        points, _ = self.engine.client.scroll(self.engine.collection)
        self.engine.client.set_payload(self.engine.collection, payload={'index_hash': 'wrong'}, points=[points[0].id])
        with self.assertRaisesRegex(ValueError, 'provenance'):
            self.engine.verify()
        with self.assertRaisesRegex(ValueError, 'provenance'):
            self.engine.candidates('phone')

    def test_query_token_limits_rerank_scores_and_input_immutability(self):
        self.index()
        for query in (' ', 'word ' * 256):
            with self.assertRaises(retrieval.QueryError):
                self.engine.candidates(query)
        for top_k in (0, 11):
            with self.assertRaises(retrieval.QueryError):
                self.engine.retrieve('phone', top_k=top_k)
        pool = self.engine.candidates('phone')
        before = copy.deepcopy(pool)
        ranked = self.engine.rank('phone', pool, True)
        self.assertEqual(pool, before)
        self.assertEqual(len(ranked), 2)
        self.assertGreaterEqual(ranked[0]['rerank_score'], ranked[1]['rerank_score'])
        self.engine.reranker.predict = Mock(return_value=np.array([np.nan] * len(pool)))
        with self.assertRaisesRegex(ValueError, 'nonfinite'):
            self.engine.rank('phone', pool, True)
        with self.assertRaisesRegex(retrieval.QueryError, 'token limit'):
            self.engine.rank('word ' * 512, pool, True)

    def test_chunk_overlap_is_complete_deterministic_and_respects_heading_budget(self):
        chunks = chunk_sections(self.sections, Tokenizer(), 'unit')
        self.assertEqual(chunks, chunk_sections(self.sections, Tokenizer(), 'unit'))
        for section in self.sections:
            selected = [c for c in chunks if c['section_id'] == section['section_id']]
            covered = set()
            for chunk in selected:
                covered.update(range(chunk['char_start'], chunk['char_end']))
                self.assertEqual(chunk['text'], section['text'][chunk['char_start']:chunk['char_end']])
                self.assertLessEqual(chunk['input_tokens'], 256)
            self.assertEqual(covered, set(range(len(section['text']))))
        with self.assertRaisesRegex(ValueError, 'token budget'):
            chunk_sections([{**self.sections[0], 'heading': 'word ' * 240}], Tokenizer(), 'unit')

    def test_http_validation_readiness_and_backend_failure(self):
        self.index()
        with patch.object(main, 'Retrieval', return_value=self.engine), TestClient(main.create_app(self.root)) as client:
            self.assertTrue(client.get('/health').json()['ready'])
            self.assertEqual(client.get('/ready').status_code, 200)
            self.assertEqual(client.post('/retrieve', json={'query': 'phone', 'rerank': True}).status_code, 200)
            for body in ({'query': ' '}, {'query': 'phone', 'top_k': 11}, {'query': 'phone', 'extra': True},
                         {'query': 'phone', 'scope': {'unknown': 'value'}}):
                self.assertEqual(client.post('/retrieve', json=body).status_code, 422)
            with patch.object(self.engine, 'verify', side_effect=ValueError('changed index')):
                self.assertEqual(client.get('/ready').status_code, 503)
            with patch.object(self.engine, 'retrieve', side_effect=RuntimeError('backend down')):
                self.assertEqual(client.post('/retrieve', json={'query': 'phone'}).status_code, 503)
        with patch.object(main, 'Retrieval', side_effect=ValueError('missing model')), TestClient(main.create_app(self.root)) as client:
            self.assertFalse(client.get('/health').json()['ready'])
            self.assertEqual(client.get('/ready').status_code, 503)
            self.assertEqual(client.post('/retrieve', json={'query': 'phone'}).status_code, 503)

    def test_evaluation_writes_dev_selected_policy_and_checks_frozen_inputs(self):
        self.index()
        fixture = self.root / 'test/fixtures/rag_queries_unit.json'
        write_json(fixture, {'holdout_hit_at_3_minimum': 1.0, 'queries': [
            {'query': 'battery', 'split': split, 'relevant_sections': ['a']} for split in ('dev', 'holdout')]})
        write_json(self.root / 'data/manifests/rag_eval_unit.json', {
            'query_sha256': sha256(fixture), 'corpus_hash': 'unit-corpus', 'limitations': ['unit model doubles']})
        result = evaluate(self.engine, self.root)
        self.assertTrue(result['acceptance']['passed'])
        self.assertIn('dev only', result['policy']['selected_using'])
        fixture.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'benchmark'):
            evaluate(self.engine, self.root)

    def test_bootstrap_seeds_workspace_and_rebuilds_invalid_index(self):
        workspace = self.root / 'workspace'
        client = Mock()
        client.__enter__ = Mock(return_value=client)
        client.__exit__ = Mock(return_value=False)
        client.get.side_effect = [httpx.ConnectError('starting'), Mock()]
        engine = Mock()
        engine.verify.side_effect = [ValueError('missing index'), {'ready': True}]
        with patch.object(local_bootstrap.httpx, 'Client', return_value=client), \
             patch.object(local_bootstrap, 'Retrieval', return_value=engine), \
             patch.object(local_bootstrap.time, 'sleep'), patch('sys.stdout', new=io.StringIO()):
            local_bootstrap.initialize(workspace, self.root)
        engine.index.assert_called_once()
        engine.close.assert_called_once()
        self.assertFalse(json.loads((workspace / 'bootstrap.json').read_text())['reused'])
        self.assertTrue((workspace / 'data/cache').is_symlink())
        self.assertEqual((workspace / 'config/rag_sources.json').read_bytes(),
                         (self.root / 'config/rag_sources.json').read_bytes())


if __name__ == '__main__':
    unittest.main()
