import json
import platform
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .corpus import sha256, write_json


def metrics(results: list, relevant: list, k: int) -> dict:
    ids = [item['section_id'] for item in results[:k]]
    gold = set(relevant)
    hits = set(ids) & gold
    return {'hit': int(bool(hits)), 'recall': len(hits) / len(gold),
            'mrr': next((1 / (i + 1) for i, value in enumerate(ids) if value in gold), 0)}


def aggregate(rows: list, mode: str) -> dict:
    return {'hit_at_3': float(np.mean([r[mode]['metrics']['hit'] for r in rows])),
            'recall_at_3': float(np.mean([r[mode]['metrics']['recall'] for r in rows])),
            'mrr_at_3': float(np.mean([r[mode]['metrics']['mrr'] for r in rows])),
            'recall_at_20': float(np.mean([r['candidate_metrics']['recall'] for r in rows])),
            'latency_ms_p50': float(np.percentile([r[mode]['elapsed_ms'] for r in rows], 50)),
            'latency_ms_p95': float(np.percentile([r[mode]['elapsed_ms'] for r in rows], 95))}


def evaluate(engine, root: Path) -> dict:
    engine.verify()
    fixture = root / 'test/fixtures' / f'rag_queries_{engine.version}.json'
    suite = json.loads(fixture.read_text())
    frozen = json.loads((root / 'data/manifests' / f'rag_eval_{engine.version}.json').read_text())
    if sha256(fixture) != frozen['query_sha256'] or engine.corpus['corpus_hash'] != frozen['corpus_hash']:
        raise ValueError('benchmark queries or corpus changed; create a new benchmark version')
    engine.retrieve('battery health', rerank=True)
    report = {'checked_at': datetime.now(timezone.utc).isoformat(),
              'query_sha256': sha256(fixture), 'backend': engine.backend,
              'host': {'os': platform.system(), 'architecture': platform.machine()},
              'corpus_hash': engine.corpus['corpus_hash'], 'index_hash': engine.expected_hash,
              'model_lock_hash': engine.lock_hash,
              'model_revisions': {k: v['revision'] for k, v in engine.model_lock.items()},
              'limitations': frozen['limitations'],
              'protocol': 'CPU warm queries; same vector top20 pool; top3 distinct sections; macro recall; no holdout tuning',
              'splits': {}}
    for split in ('dev', 'holdout'):
        rows = []
        for q in [q for q in suite['queries'] if q['split'] == split]:
            started = time.perf_counter()
            pool = engine.candidates(q['query'], q.get('scope'))
            candidate_ms = (time.perf_counter() - started) * 1000
            row = {**q, 'candidate_ids': [c['chunk_id'] for c in pool],
                   'candidate_metrics': metrics(pool, q['relevant_sections'], 20)}
            for mode in ('baseline', 'reranked'):
                started = time.perf_counter()
                selected = engine.rank(q['query'], pool, mode == 'reranked')
                row[mode] = {'metrics': metrics(selected, q['relevant_sections'], 3),
                    'elapsed_ms': candidate_ms + (time.perf_counter() - started) * 1000,
                    'results': [{key: r[key] for key in ('chunk_id', 'section_id', 'source_url', 'vector_score', 'rerank_score')} for r in selected]}
            rows.append(row)
        summary = {mode: aggregate(rows, mode) for mode in ('baseline', 'reranked')}
        report['splits'][split] = {'summary': summary, 'queries': rows}
        if split == 'dev':
            baseline, reranked = summary['baseline'], summary['reranked']
            use_reranker = (reranked['mrr_at_3'] > baseline['mrr_at_3'] and
                reranked['hit_at_3'] >= baseline['hit_at_3'] and reranked['recall_at_3'] >= baseline['recall_at_3'])
            policy = {'index_hash': engine.expected_hash, 'query_sha256': sha256(fixture),
                'default_rerank': use_reranker, 'selected_using': 'dev only; higher MRR with no hit/recall regression',
                'candidate_chunks': 20, 'top_k': 3, 'distinct_sections': True}
            write_json(engine.policy_path, policy)
            report['policy'] = policy
    selected = 'reranked' if report['policy']['default_rerank'] else 'baseline'
    holdout = report['splits']['holdout']['summary'][selected]
    report['acceptance'] = {'selected_mode': selected, 'required_holdout_hit_at_3': suite['holdout_hit_at_3_minimum'],
                           'passed': holdout['hit_at_3'] >= suite['holdout_hit_at_3_minimum']}
    write_json(root / 'test/output' / f'rag-recall-{engine.version}.json', report)
    return {'splits': {k: v['summary'] for k, v in report['splits'].items()},
            'policy': report['policy'], 'acceptance': report['acceptance']}
