# RAG service

Containerized reference-document ingestion, section-aware chunking, normalized
embeddings and Qdrant retrieval. The frozen corpus has seven Apple and four eBay
documents. Retrieval returns attributed general guidance; it does not verify a
particular listing or generate a device-condition verdict.

## Layout

- `src/inspectbeforebuy_rag/corpus.py`: source collection and cleaned sections.
- `chunking.py`: deterministic, source-linked chunks.
- `models.py`, `retrieval.py`: pinned models, embeddings, indexing and retrieval.
- `evaluation.py`, `main.py`: retrieval evaluation and FastAPI endpoints.
- `tests/`: corpus/unit tests and opt-in real-model/local-Qdrant tests.
- `Dockerfile`, `pyproject.toml`, `uv.lock`, `.python-version`: locked CPU runtime.

The collection/index CLI is root `scripts/rag.py`. Documents, model caches,
embeddings and provenance belong to root `data/`; they are shared release assets.

## Run and prepare assets

Run from the repository root:

```sh
make run               # Recommended complete stack preparation and startup.
# Individual data jobs, when deliberately rebuilding/preparing assets:
# make rag-import
# make rag-models
# make rag-index
# make rag-eval
```

The service listens internally on `8001` and uses `QDRANT_URL=http://qdrant:6333`.
API forwards retrieval requests. Qdrant stores vectors in its own `qdrant_data`
volume. Runtime `data/` and `config/` mounts are read-only; the tools override
permits writes for explicit ingestion/indexing jobs. `/ready` checks the index.

After RAG source changes, with assets and Qdrant already prepared:

```sh
docker compose build rag
docker compose up -d --no-deps --no-build --wait rag
```

## Test

```sh
make rag-unit-check    # Local suite; real-model cases are skipped by default.
make rag-check         # Existing broader build/index/evaluation/restart checker.
```

`make rag-check` can rebuild/reindex and restart the live RAG/Qdrant services.
For all service tests with the prepared models and an isolated local index:

```sh
docker compose -f compose.yaml -f config/compose.rag-tools.yaml run --rm \
  --no-deps --entrypoint python --user "$(id -u):$(id -g)" \
  -e RAG_INTEGRATION=1 -w /workspace rag \
  -m unittest discover -s services/rag/tests -t . -v
```

Native equivalent: `uv sync --project services/rag --frozen --python 3.11`, then
`uv run --project services/rag --frozen python -m unittest discover -s services/rag/tests -t . -v`.
Root `test/` retains HTTP and full-stack acceptance checkers.

See [pipeline report](../../docs/InspectBeforeBuy_MS2.md),
[retrieval example](../../docs/evidence/ms2/rag_example.json) and
[snapshot recovery](../../docs/data_versioning.md).
