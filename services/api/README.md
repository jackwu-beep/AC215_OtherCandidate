# API service

FastAPI gateway for listings, buyer requirements, evidence, seller conversations,
eBay Browse imports and inspection runs. It calls RAG and Vision over HTTP and
runs Tesseract OCR locally. The workflow uses explicit rules; seller contact and
reply entry remain manual.

## Layout and dependencies

- `src/inspectbeforebuy_api/`: routes, domain rules, SQLite store and adapters.
- `tests/`: API-owned profile removal/regression tests with isolated storage.
- `pyproject.toml`, `uv.lock`, `.python-version`: locked Python 3.11 environment.
- `Dockerfile`: non-root runtime with Tesseract and an HTTP healthcheck.

This service intentionally shares root `contracts/` and `config/`. Its Docker
build context is the repository root; build it through Compose, not by running
`docker build services/api`. Root `test/` retains shared fixtures and API workflow
tests that combine inspection, OCR, Vision, RAG or buyer profiles.

## Run

From the repository root with Docker running:

```sh
make run
docker compose logs --tail=100 api
```

The container listens on `8000`. Compose publishes `127.0.0.1:8000` by default;
this workstation overrides it to `18000`. `RAG_URL=http://rag:8001` and
`VISION_URL=http://vision:8002` use Compose DNS. API startup depends on both
services being healthy.

SQLite and original attachments persist in the `tracking_data` named volume at
`/app/runtime`. Only API receives eBay/optional LLM credentials from the ignored
root `.env`. No cloud artifact credentials are needed by this service.

After an API source change, with dependencies already prepared:

```sh
docker compose build api
docker compose up -d --no-deps --no-build --wait api
```

## Test

```sh
make api-check       # Discover this service's tests; no live seller/LLM calls.
make guided-check    # Shared API/evidence/inspection workflow regressions.
make ebay-check      # Saved/synthetic Browse fixtures, not live eBay.
```

These use temporary tracking roots, not your active database. Tests under
`tests/` reuse fixtures from root `test/`; run them from the repository checkout.
For native development, `uv sync --project services/api --frozen --python 3.11`,
then `uv run --project services/api --frozen python -m unittest discover -s services/api/tests -t . -v`.

See [setup](../../docs/setup.md), [guided workflow](../../docs/app_workflow.md),
[eBay import](../../docs/architecture.md#ebay-import-contract) and
[backup/recovery](../../docs/data_versioning.md).
