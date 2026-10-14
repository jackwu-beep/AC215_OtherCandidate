import io
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/rag/src'))
from inspectbeforebuy_rag.corpus import clean_document, clean_source, collect, sha256
from inspectbeforebuy_rag.evaluation import metrics

HTML = '<div id="sections"><h1>Example</h1><p>Overview.</p><h2>Inspection</h2><ul><li>Outer<p>Nested</p><ul><li>Inner</li></ul></li></ul><p>Published Date: today</p><p>Footer</p></div>'


class CorpusTests(unittest.TestCase):
    def test_complete_frozen_model_cache_needs_no_network(self):
        from inspectbeforebuy_rag.models import bootstrap, MODEL_SPECS
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = {}
            for role, spec in MODEL_SPECS.items():
                folder = root / role
                folder.mkdir()
                path = folder / 'model.safetensors'
                path.write_bytes(b'synthetic locked file')
                lock[role] = {**spec, 'snapshot_path': role, 'files': {path.name: sha256(path)}}
            (root / 'data/manifests').mkdir(parents=True)
            (root / 'data/manifests/rag_models_v1.json').write_text(json.dumps(lock))
            with patch.dict(sys.modules, {'huggingface_hub': None}):
                self.assertEqual(bootstrap(root), lock)
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'cached model hash mismatch'):
                bootstrap(root)

    def test_index_reuse_checks_integrity_and_rebuilds_only_when_needed(self):
        from scripts.rag import ensure_index
        from unittest.mock import Mock
        engine = Mock()
        engine.verify.return_value = {'ready': True}
        self.assertTrue(ensure_index(engine)['reused'])
        engine.index.assert_not_called()
        engine.verify.side_effect = [FileNotFoundError('vectors missing'), {'ready': True}]
        self.assertFalse(ensure_index(engine)['reused'])
        engine.index.assert_called_once()

    def test_configured_root_works_with_container_module_location(self):
        import inspectbeforebuy_rag.main as rag
        with patch.dict(os.environ,{'RAG_ROOT':str(ROOT)}), patch.object(rag,'__file__','/app/src/inspectbeforebuy_rag/main.py'):
            self.assertEqual(rag.create_app().title,'InspectBeforeBuy retrieval')

    def test_ebay_category_selection_excludes_other_used_definitions(self):
        html = b'<h1>Conditions</h1><h3>Clothes</h3><ul><li>Used: worn clothing</li></ul><h3>Phones</h3><ul><li>Used: fully operational</li><li>Parts: broken</li></ul><h3>Footer</h3><p>noise</p>'
        document = {'document_id': 'ebay', 'url': 'https://www.ebay.com/a', 'sha256': 'f' * 64,
            'parser': 'ebay_html', 'title': 'Conditions', 'publisher': 'ebay', 'selections': [
                {'source_heading': 'Phones', 'item_prefix': 'Used:', 'slug': 'used', 'heading': 'Used phone'}]}
        rows = clean_source(html, document)
        self.assertEqual(rows[0]['text'], 'Used: fully operational')
        self.assertEqual(rows[0]['publisher'], 'ebay')
        self.assertEqual(rows[0]['evidence_scope'], 'general_guidance_only')
        with self.assertRaisesRegex(ValueError, 'challenge page'):
            clean_source(b'<h1>Please verify yourself to continue</h1>', document)

    def test_reviewed_pdf_requires_exact_edition_and_preserves_cells(self):
        data = b'%PDF-reviewed-example'
        document = {'document_id': 'grading', 'url': 'https://example.test/a.pdf',
            'sha256': hashlib.sha256(data).hexdigest(), 'reviewed_sha256': hashlib.sha256(data).hexdigest(),
            'parser': 'reviewed_pdf', 'title': 'Grading', 'reviewed_sections': [
                {'slug': 'good', 'heading': 'Good', 'text': 'Good grade battery requirement',
                 'page': 5, 'condition_grade': 'good', 'battery_life_minimum_pct': 80}]}
        row = clean_source(data, document)[0]
        self.assertEqual((row['condition_grade'], row['battery_life_minimum_pct'], row['page']), ('good', 80, 5))
        with self.assertRaisesRegex(ValueError, 'reviewed edition'):
            clean_source(data + b'changed', document)

    def test_scope_rejects_unknown_market_and_unscoped_refurb_grade(self):
        from inspectbeforebuy_rag.retrieval import scope_filter
        for scope in ({'marketplace': 'UK'}, {'condition_grade': 'very_good'}, {'surprise': 'ebay'}, {'publisher': []}):
            with self.assertRaises(ValueError):
                scope_filter(scope)

    def test_nested_lists_are_not_duplicated_and_footer_is_removed(self):
        rows = clean_document(HTML, {'document_id': 'a', 'url': 'https://example.test/a', 'sha256': 'f' * 64})
        self.assertEqual([r['text'] for r in rows], ['Overview.', 'Outer Nested Inner'])
        self.assertEqual(rows[1]['section_id'], 'a:inspection')

    def test_unexpected_html_fails_loudly(self):
        with self.assertRaisesRegex(ValueError, 'body not found'):
            clean_document('<h1>Login</h1>', {'document_id': 'a'})

    def test_partial_collection_resumes_and_cache_corruption_is_rejected(self):
        class Response(io.BytesIO):
            url = 'https://example.test/a'
        with tempfile.TemporaryDirectory(dir=ROOT / 'test/output') as directory:
            root = Path(directory)
            (root / 'config').mkdir()
            config = {'corpus_version': 'example', 'documents': [
                {'document_id': 'a', 'url': 'https://example.test/a'},
                {'document_id': 'b', 'url': 'https://example.test/b'}]}
            (root / 'config/rag_sources.json').write_text(json.dumps(config))
            def first(request, **kwargs):
                if request.full_url.endswith('/b'):
                    raise OSError('interrupted')
                return Response(HTML.encode())
            with patch('urllib.request.urlopen', side_effect=first), self.assertRaises(OSError):
                collect(root)
            raw = root / 'data/corpus/raw/example/a.html'
            self.assertTrue(raw.exists())
            with patch('urllib.request.urlopen', return_value=Response(HTML.encode())) as download:
                manifest = collect(root)
                self.assertEqual(download.call_count, 1)
                self.assertEqual(manifest['sections'], 4)
            raw.write_text('corrupt')
            with self.assertRaisesRegex(ValueError, 'unverified cached'):
                collect(root)

    def test_duplicate_chunks_do_not_inflate_recall(self):
        result = metrics([{'section_id': 'a'}, {'section_id': 'a'}, {'section_id': 'b'}], ['a', 'c'], 3)
        self.assertEqual(result, {'hit': 1, 'recall': 0.5, 'mrr': 1.0})
        self.assertEqual(metrics([{'section_id': 'z'}, {'section_id': 'a'}], ['a'], 3)['mrr'], 0.5)

    def test_model_file_corruption_is_rejected(self):
        from inspectbeforebuy_rag.models import verified_snapshot
        with tempfile.TemporaryDirectory(dir=ROOT / 'test/output') as directory:
            root = Path(directory)
            (root / 'snapshot').mkdir()
            file = root / 'snapshot/model.safetensors'
            file.write_bytes(b'original')
            entry = {'snapshot_path': 'snapshot', 'model_id': 'example', 'files': {'model.safetensors': sha256(file)}}
            verified_snapshot(root, entry)
            file.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'missing or changed'):
                verified_snapshot(root, entry)


@unittest.skipUnless(os.environ.get('RAG_INTEGRATION') == '1', 'requires real downloaded models and local index')
class RealRetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from inspectbeforebuy_rag.retrieval import Retrieval
        cls.saved = os.environ.get('QDRANT_LOCAL_PATH')
        os.environ['QDRANT_LOCAL_PATH'] = str(ROOT / 'test/output/qdrant_rag')
        cls.engine = Retrieval(ROOT)
        if not cls.engine.client.collection_exists(cls.engine.collection):
            cls.engine.index()
        cls.engine.verify()

    @classmethod
    def tearDownClass(cls):
        cls.engine.close()
        if cls.saved is None:
            os.environ.pop('QDRANT_LOCAL_PATH', None)
        else:
            os.environ['QDRANT_LOCAL_PATH'] = cls.saved

    def test_all_characters_covered_with_valid_model_token_limits(self):
        from inspectbeforebuy_rag.chunking import chunk_sections
        sections = [json.loads(s) for s in (ROOT / self.engine.corpus['sections_path']).read_text().splitlines()]
        chunks = chunk_sections(sections, self.engine.embedding.tokenizer, self.engine.corpus['corpus_hash'])
        self.assertEqual(chunks, chunk_sections(sections, self.engine.embedding.tokenizer, self.engine.corpus['corpus_hash']))
        self.assertEqual(len({c['chunk_id'] for c in chunks}), len(chunks))
        for section in sections:
            group = [c for c in chunks if c['section_id'] == section['section_id']]
            covered = [False] * len(section['text'])
            for c in group:
                self.assertEqual(c['text'], section['text'][c['char_start']:c['char_end']])
                self.assertLessEqual(len(self.engine.embedding.tokenizer(c['model_input'])['input_ids']), 256)
                for i in range(c['char_start'], c['char_end']):
                    covered[i] = True
            self.assertTrue(all(covered), section['section_id'])

    def test_upsert_is_idempotent_and_restart_preserves_index(self):
        before = self.engine.verify()
        self.engine.index()
        self.assertEqual(before, self.engine.verify())
        self.engine.close()
        from inspectbeforebuy_rag.retrieval import Retrieval
        type(self).engine = Retrieval(ROOT)
        self.assertEqual(before, self.engine.verify())

    def test_actual_reranker_uses_same_candidates_and_exposes_separate_scores(self):
        query = 'How can I inspect the microphone on a used iPhone?'
        pool = self.engine.candidates(query)
        before = json.dumps(pool, sort_keys=True)
        results = self.engine.rank(query, pool, True)
        self.assertEqual(json.dumps(pool, sort_keys=True), before)
        self.assertTrue({r['chunk_id'] for r in results} <= {r['chunk_id'] for r in pool})
        self.assertEqual(len({r['section_id'] for r in results}), len(results))
        self.assertTrue(all(isinstance(r['rerank_score'], float) for r in results))
        self.assertIn('test-the-microphone', results[0]['section_id'])

    def test_bad_queries_are_rejected_without_silent_truncation(self):
        for query in ('  ', 'phone ' * 300):
            with self.assertRaises(ValueError):
                self.engine.retrieve(query)

    def test_ebay_grades_keep_distinct_battery_cells_and_general_scope(self):
        for grade, threshold in (('certified', 100), ('excellent', 85), ('very_good', 85), ('good', 80)):
            result = self.engine.retrieve('What are the battery life and OEM parts requirements for this grade?',
                scope={'publisher': 'ebay', 'marketplace': 'US', 'category': 'cellphones',
                       'program': 'ebay_refurbished', 'condition_grade': grade})
            rows = [r for r in result['results'] if r.get('battery_life_minimum_pct') is not None]
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]['condition_grade'], rows[0]['battery_life_minimum_pct']), (grade, threshold))
            self.assertEqual(rows[0]['page'], 5)
            self.assertEqual(result['evidence_scope'], 'general_guidance_only')
            self.assertTrue(all(r['publisher'] == 'ebay' and r['condition_grade'] in (grade, 'any') for r in result['results']))

    def test_used_scope_cannot_return_refurbished_battery_minimum(self):
        result = self.engine.retrieve('What minimum battery percentage is required for a Used cellphone?',
            scope={'publisher': 'ebay', 'condition_grade': 'used'})
        self.assertTrue(result['results'])
        self.assertTrue(all(r.get('battery_life_minimum_pct') is None for r in result['results']))
        self.assertTrue(any(r['section_id'] == 'ebay_conditions:used' for r in result['results']))

    def test_changed_provenance_is_rejected(self):
        from qdrant_client import models
        point = self.engine.client.scroll(self.engine.collection, limit=1, with_payload=True)[0][0]
        try:
            self.engine.client.set_payload(self.engine.collection, {'index_hash': 'bad'}, points=[point.id])
            with self.assertRaisesRegex(ValueError, 'provenance'):
                self.engine.verify()
        finally:
            self.engine.client.overwrite_payload(self.engine.collection, point.payload, points=[point.id])
        self.engine.verify()

    def test_incompatible_collection_dimensions_are_rejected(self):
        from qdrant_client import models
        original = self.engine.collection
        name = 'test_incompatible_dimension'
        self.engine.client.create_collection(name, vectors_config=models.VectorParams(size=32, distance=models.Distance.COSINE))
        try:
            self.engine.collection = name
            with self.assertRaisesRegex(ValueError, 'vector configuration'):
                self.engine.verify()
        finally:
            self.engine.collection = original
            self.engine.client.delete_collection(name)

    def test_http_readiness_input_and_real_output(self):
        from fastapi.testclient import TestClient
        from inspectbeforebuy_rag.main import create_app
        self.engine.close()
        try:
            with TestClient(create_app(ROOT)) as client:
                self.assertEqual(client.get('/ready').status_code, 200)
                for body in ({'query': ' '}, {'query': 'phone', 'top_k': 0}, {'query': 'phone', 'surprise': True}):
                    self.assertEqual(client.post('/retrieve', json=body).status_code, 422)
                response = client.post('/retrieve', json={'query': 'How do I check carrier lock?', 'rerank': True,
                                                         'scope': {'publisher': 'apple'}})
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data['evidence_scope'], 'general_guidance_only')
                self.assertEqual(len(data['results']), 3)
                self.assertTrue(all(r['source_url'].startswith('https://support.apple.com/') for r in data['results']))
                self.assertTrue(all(r['rerank_score'] is not None for r in data['results']))
                response = client.post('/retrieve', json={'query': 'Very Good battery life minimum?',
                    'scope': {'publisher': 'ebay', 'program': 'ebay_refurbished', 'condition_grade': 'very_good'}})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(any(r.get('battery_life_minimum_pct') == 85 for r in response.json()['results']))
                self.assertEqual(client.post('/retrieve', json={'query': 'battery', 'scope': {'marketplace': 'UK'}}).status_code, 422)
        finally:
            from inspectbeforebuy_rag.retrieval import Retrieval
            type(self).engine = Retrieval(ROOT)

    def test_http_missing_index_returns_503(self):
        from fastapi.testclient import TestClient
        from inspectbeforebuy_rag.main import create_app
        with tempfile.TemporaryDirectory(dir=ROOT / 'test/output') as directory:
            with TestClient(create_app(Path(directory))) as client:
                self.assertEqual(client.get('/health').status_code, 200)
                self.assertFalse(client.get('/health').json()['ready'])
                self.assertEqual(client.get('/ready').status_code, 503)
                self.assertEqual(client.post('/retrieve', json={'query': 'battery'}).status_code, 503)


if __name__ == '__main__':
    unittest.main()
