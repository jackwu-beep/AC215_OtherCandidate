# InspectBeforeBuy

Inspect used-iPhone listings against buyer requirements using seller claims,
photo OCR, a trained screen-crack model and attributed Apple/eBay guidance.
The app preserves evidence and assessment history; seller contact stays manual.

Harvard AC215 · [MS2 report and evidence](docs/InspectBeforeBuy_MS2.md) ·
[Demo video](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing)

## Quick start

Start Docker, then run from the repository root with Git and Python 3.11+:

```sh
make run
```

Open **http://localhost:8501**. API defaults to port **8000**; local `.env` can
change it (this workstation uses **18000**). `docker compose ps` shows actual
ports. The runner builds four application images, prepares pinned models and
RAG assets, starts five services, and prints real retrieval and Vision results.
It does not retrain the supplied classifier head.

No LLM key is needed for demos, rules, OCR, RAG or Vision. Live eBay import needs
server-side Browse credentials in ignored `.env`; see [setup](docs/setup.md).
For the shortest walkthrough, choose **Add listing → Demo → Battery conversation**.

## Documentation

| Guide | Purpose |
|---|---|
| [Setup](docs/setup.md) | Build/start commands, configuration, tests and optional GCP VM access |
| [App workflow](docs/app_workflow.md) | Pages, eBay import, demo reply branches, evidence review and removal |
| [Architecture and API](docs/architecture.md) | Service connections, contracts, requirements, evidence policies and endpoints |
| [Data versions and recovery](docs/data_versioning.md) | DVC/GCS releases, backups, restore and model rollback |
| [Vision baseline](docs/vision_baseline.md) | Dataset review/splits, training, metrics and MobileNet comparison |
| [MS2 report](docs/InspectBeforeBuy_MS2.md) | Deliverable mapping, measured results, evidence links and remaining work |

## Services

| Service | Responsibility | Container port |
|---|---|---:|
| [App](services/app/README.md) | Streamlit UI; calls API | 8501, published |
| [API](services/api/README.md) | Tracking, rules, profiles, eBay adapter and Tesseract OCR | 8000, published |
| [RAG](services/rag/README.md) | Document ingestion, embeddings and Qdrant retrieval | 8001, internal |
| [Vision](services/vision/README.md) | Frozen ResNet-18 backbone with trained crack-classification head | 8002, internal |
| Qdrant | Persistent vector database | 6333, internal |

## Repository and service layout

```text
services/{api,app,rag,vision}/  # Each owns Dockerfile, uv project/lock, README, src/ and tests/
contracts/                    # Shared Pydantic contracts and generated JSON schemas
scripts/                      # Pipeline, data/model jobs, versioning and recovery entrypoints
test/                         # Shared fixtures, contracts, infrastructure and workflow tests
config/                       # Frozen settings and opt-in Compose job/recovery overrides
data/                         # Manifests, local assets and DVC release bundles
artifacts/                    # Model heads, metadata and experiment reports
tools/versioning/             # Separate locked host DVC/GCS environment
docs/                         # Six focused guides plus screenshots and machine-readable evidence
```

Collection, preprocessing and training use container jobs in their owning
services. The current stack uses SQLite and Qdrant. Autonomous discovery,
agent planning, automated seller messaging, MCP and Vertex pipelines are future
work. The optional DeepSeek extractor has not had credentialed quality evaluation.

## Development and verification

```sh
make service-check       # Four service-local suites; Vision requires raw data and model assets.
make guided-check        # Shared API/evidence workflows with isolated test records.
make version-check       # Local release/backup integrity tests.
make ms2-check           # Isolated cold-start acceptance; commit new/moved files first.
docker compose down      # Stop the normal stack while retaining its database volumes.
```

[Service READMEs](#services) cover component-specific jobs and tests;
[test organization](test/README.md) explains shared integration checks and
[setup](docs/setup.md) lists asset preparation and development commands.

Git tracks code, small reports and DVC pointers. The private **ms2-data-v1**
release stores raw/processed data, splits, RAG assets and models in GCS. Use
`make version-pull` and `make version-verify` with authorized bucket access.
See the recovery guide for the documented **Qdrant-for-Chroma substitution**.

RAG passages are general guidance, OCR reads supplied images, and Vision outputs
are provisional image findings. None independently authenticates a seller's
phone; screen requirements require an explicit qualified human image review.
