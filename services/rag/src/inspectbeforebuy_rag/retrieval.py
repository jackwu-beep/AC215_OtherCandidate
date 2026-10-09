import json
import os
import time
import threading
from pathlib import Path

import numpy as np
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ApiException
from sentence_transformers import CrossEncoder, SentenceTransformer
import torch

from .chunking import CHUNK_CONFIG, chunk_sections
from .corpus import digest_json, sha256, write_json
from .models import verified_snapshot


class QueryError(ValueError):
    pass


FILTER_VALUES = {'publisher': {'apple', 'ebay'}, 'marketplace': {'US'}, 'category': {'cellphones'},
    'program': {'ebay_refurbished'}, 'condition_grade': {'certified', 'excellent', 'very_good', 'good',
                                                     'used', 'open_box', 'for_parts'}}


def scope_filter(scope: dict | None):
    scope = scope or {}
    for key, value in scope.items():
        if key not in FILTER_VALUES or not isinstance(value, str) or value not in FILTER_VALUES[key]:
            raise QueryError(f'unsupported retrieval scope: {key}')
    if scope.get('condition_grade') in {'certified', 'excellent', 'very_good', 'good'} and scope.get('program') != 'ebay_refurbished':
        raise QueryError('refurbished grade requires explicit ebay_refurbished program scope')
    return models.Filter(must=[models.FieldCondition(key=key, match=models.MatchAny(
        any=[value] if key == 'publisher' else [value, 'any'])) for key, value in scope.items()]) if scope else None


class Retrieval:
    def __init__(self, root: Path):
        self.root = root
        config = json.loads((root / 'config/rag_sources.json').read_text())
        self.version = config.get('retrieval_version', 'v1')
        self.corpus = json.loads((root / 'data/manifests' / (config['corpus_version'] + '.json')).read_text())
        if self.corpus['source_config_sha256'] != sha256(root / 'config/rag_sources.json'):
            raise ValueError('source configuration differs from the frozen corpus; collect a new version')
        self.model_lock = json.loads((root / 'data/manifests/rag_models_v1.json').read_text())
        self.lock_hash = digest_json(self.model_lock)
        self.embedding = SentenceTransformer(str(verified_snapshot(root, self.model_lock['embedding'])),
            device='cpu', local_files_only=True, trust_remote_code=False)
        if self.embedding.get_embedding_dimension() != 384 or self.embedding.max_seq_length != 256:
            raise ValueError('embedding dimensions or sequence limit differ from the configured index')
        self.reranker = None
        self.reranker_lock = threading.Lock()
        self.index_path = root / 'data/manifests' / f'rag_index_{self.version}.json'
        self.policy_path = root / 'data/manifests' / f'rag_policy_{self.version}.json'
        self.expected_hash = digest_json({'corpus_hash': self.corpus['corpus_hash'],
            'embedding': self.model_lock['embedding'], 'chunking': CHUNK_CONFIG, 'distance': 'Cosine', 'dimension': 384})
        self.collection = config['corpus_version'] + '_' + self.expected_hash[:20]
        local = os.environ.get('QDRANT_LOCAL_PATH')
        self.backend = 'qdrant_local' if local else 'qdrant_server'
        self.client = QdrantClient(path=local) if local else QdrantClient(
            url=os.environ.get('QDRANT_URL', 'http://qdrant:6333'), timeout=5)

    def close(self):
        self.client.close()

    def wait_backend(self):
        deadline = time.monotonic() + 30
        while True:
            try:
                self.client.get_collections()
                return
            except ApiException:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)

    def _collection_check(self):
        info = self.client.get_collection(self.collection)
        config = info.config.params.vectors
        if not isinstance(config, models.VectorParams) or config.size != 384 or config.distance != models.Distance.COSINE:
            raise ValueError('collection vector configuration does not match the index')
        return self.client.count(self.collection, exact=True).count

    def index(self):
        self.wait_backend()
        sections_path = self.root / self.corpus['sections_path']
        if sha256(sections_path) != self.corpus['sections_sha256']:
            raise ValueError('cleaned corpus hash mismatch')
        sections = [json.loads(line) for line in sections_path.read_text().splitlines()]
        chunks = chunk_sections(sections, self.embedding.tokenizer, self.corpus['corpus_hash'])
        vectors = self.embedding.encode([c['model_input'] for c in chunks], batch_size=32,
                                        normalize_embeddings=True, convert_to_numpy=True).astype(np.float32)
        if vectors.shape != (len(chunks), 384) or not np.isfinite(vectors).all():
            raise ValueError('invalid embedding matrix')
        if not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5):
            raise ValueError('embedding vectors are not normalized')
        folder = self.root / 'data/processed' / self.corpus['corpus_version']
        chunks_path = folder / 'chunks.jsonl'
        chunks_path.write_text(''.join(json.dumps(c, ensure_ascii=False) + '\n' for c in chunks))
        vectors_path = folder / 'embeddings.npy'
        np.save(vectors_path, vectors, allow_pickle=False)
        if self.client.collection_exists(self.collection):
            self._collection_check()
            stored, _ = self.client.scroll(self.collection, limit=len(chunks) + 1, with_payload=False)
            if {str(p.id) for p in stored} - {c['chunk_id'] for c in chunks}:
                raise ValueError('collection contains unexpected points; use a fresh versioned index')
        else:
            self.client.create_collection(self.collection, vectors_config=models.VectorParams(size=384, distance=models.Distance.COSINE))
        for start in range(0, len(chunks), 32):
            self.client.upsert(self.collection, wait=True, points=[models.PointStruct(
                id=c['chunk_id'], vector=v.tolist(), payload={**c, 'index_hash': self.expected_hash,
                    'embedding_revision': self.model_lock['embedding']['revision']})
                for c, v in zip(chunks[start:start + 32], vectors[start:start + 32])])
        if self._collection_check() != len(chunks):
            raise ValueError('index point count mismatch after upsert')
        manifest = {'index_hash': self.expected_hash, 'collection': self.collection,
            'corpus_hash': self.corpus['corpus_hash'], 'model_lock_hash': self.lock_hash,
            'chunking': CHUNK_CONFIG, 'dimension': 384, 'distance': 'Cosine',
            'sections': len(sections), 'chunks': len(chunks),
            'max_input_tokens': max(c['input_tokens'] for c in chunks),
            'chunks_path': chunks_path.relative_to(self.root).as_posix(), 'chunks_sha256': sha256(chunks_path),
            'vectors_path': vectors_path.relative_to(self.root).as_posix(), 'vectors_sha256': sha256(vectors_path)}
        write_json(self.index_path, manifest)
        return {**manifest, 'backend': self.backend}

    def verify(self):
        manifest = json.loads(self.index_path.read_text())
        if manifest['index_hash'] != self.expected_hash or manifest['model_lock_hash'] != self.lock_hash:
            raise ValueError('index version differs from the corpus or model lock; rebuild the index')
        for kind in ('chunks', 'vectors'):
            if sha256(self.root / manifest[kind + '_path']) != manifest[kind + '_sha256']:
                raise ValueError(f'{kind} artifact hash mismatch')
        if self._collection_check() != manifest['chunks']:
            raise ValueError('collection point count differs from the index manifest')
        records, offset = [], None
        while True:
            batch, offset = self.client.scroll(self.collection, limit=128, offset=offset, with_payload=True, with_vectors=True)
            records.extend(batch)
            if offset is None:
                break
        expected = {c['chunk_id']: c for c in map(json.loads, (self.root / manifest['chunks_path']).read_text().splitlines())}
        vectors = np.load(self.root / manifest['vectors_path'], allow_pickle=False)
        if vectors.shape != (len(expected), 384) or not np.isfinite(vectors).all():
            raise ValueError('invalid persisted embedding matrix')
        by_id = dict(zip(expected, vectors))
        if {str(p.id) for p in records} != set(expected):
            raise ValueError('stored point IDs differ from the frozen chunks')
        for p in records:
            if p.payload != expected[str(p.id)] | {'index_hash': self.expected_hash,
                    'embedding_revision': self.model_lock['embedding']['revision']}:
                raise ValueError('stored point provenance differs from the frozen chunks')
            if not np.allclose(p.vector, by_id[str(p.id)], atol=1e-6):
                raise ValueError('stored vector differs from the frozen embedding')
        return {'ready': True, 'backend': self.backend, 'collection': self.collection,
                'chunks': manifest['chunks'], 'index_hash': self.expected_hash}

    def candidates(self, query: str, scope: dict | None = None) -> list:
        query = query.strip()
        if not query or len(self.embedding.tokenizer(query, truncation=False, verbose=False)['input_ids']) > 256:
            raise QueryError('query must contain between 1 and 256 model tokens')
        query_filter = scope_filter(scope)
        vector = self.embedding.encode(query, normalize_embeddings=True).tolist()
        points = self.client.query_points(self.collection, query=vector, query_filter=query_filter, limit=20, with_payload=True).points
        results = []
        for point in points:
            if point.payload.get('index_hash') != self.expected_hash:
                raise ValueError('retrieved point has incompatible provenance')
            results.append({**point.payload, 'vector_score': float(point.score), 'rerank_score': None})
        return sorted(results, key=lambda r: (-r['vector_score'], r['chunk_id']))

    def rank(self, query: str, candidates: list, rerank: bool, top_k: int = 3) -> list:
        ranked = [dict(item) for item in candidates]
        if rerank and ranked:
            if self.reranker is None:
                with self.reranker_lock:
                    if self.reranker is None:
                        self.reranker = CrossEncoder(str(verified_snapshot(self.root, self.model_lock['reranker'])),
                            device='cpu', local_files_only=True, trust_remote_code=False,
                            activation_fn=torch.nn.Identity(), max_length=512)
            pairs = [(query, c['model_input']) for c in ranked]
            if any(len(self.reranker.tokenizer(a, b, truncation=False)['input_ids']) > 512 for a, b in pairs):
                raise QueryError('query-document pair exceeds reranker token limit')
            scores = self.reranker.predict(pairs, batch_size=20, convert_to_numpy=True)
            if not np.isfinite(scores).all():
                raise ValueError('reranker produced nonfinite scores')
            for item, score in zip(ranked, scores):
                item['rerank_score'] = float(score)
            ranked.sort(key=lambda r: (-r['rerank_score'], -r['vector_score'], r['chunk_id']))
        seen, selected = set(), []
        for item in ranked:
            if item['section_id'] not in seen:
                seen.add(item['section_id'])
                selected.append(item)
            if len(selected) == top_k:
                break
        return selected

    def retrieve(self, query: str, rerank: bool = False, top_k: int = 3, scope: dict | None = None) -> dict:
        if not 1 <= top_k <= 10:
            raise QueryError('top_k must be between 1 and 10')
        start = time.perf_counter()
        candidates = self.candidates(query, scope)
        results = self.rank(query, candidates, rerank, top_k)
        for item in results:
            item.pop('model_input', None)
        return {'results': results, 'index_hash': self.expected_hash, 'backend': self.backend,
                'evidence_scope': 'general_guidance_only',
                'scope': scope or {}, 'corpus_version': self.corpus['corpus_version'],
                'candidate_count': len(candidates), 'rerank': rerank,
                'reranker_revision': self.model_lock['reranker']['revision'] if rerank else None,
                'score_semantics': {'vector_score': 'cosine similarity', 'rerank_score': 'cross-encoder logit, not confidence'},
                'elapsed_ms': (time.perf_counter() - start) * 1000}
