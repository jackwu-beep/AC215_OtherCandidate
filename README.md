# InspectBeforeBuy

The [single-workspace local trial](docs/trial-v1.md) adds a simplified buying assistant and an autonomous simulated seller-message loop. It supports real eBay Production item reads; live seller messaging still needs buyer OAuth and a separate integration acceptance. Current evidence is recorded in [Agent V2](docs/agent-v2.md).

Inspect used-iPhone listings against buyer requirements using seller claims,
photo OCR, a trained screen-crack model and attributed Apple/eBay guidance.
The app preserves evidence and assessment history. Automatic simulated seller
conversations are available in the local trial; real seller messaging requires
the buyer-authorized connector described in the trial guide.

Harvard AC215 · [MS2 report and evidence](docs/InspectBeforeBuy_MS2.md) ·
[Demo video](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing)

[Presentation slides](https://docs.google.com/presentation/d/17uudf5Yii7CukiizFsgc4SpZJ89EQNj-J_kz7NN7vNs/edit?usp=sharing)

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

## Submission Checklist

Start with the [MS2 report](docs/InspectBeforeBuy_MS2.md). The checked items below
have implementation and saved evidence; each row links to where it can be inspected.

| Status | Deliverable criterion | Where to inspect |
|---|---|---|
| ✓ | 1. Running instances screenshot | [Docker Desktop](docs/figures/ms2/docker_services.png); [later five-service status screenshot](docs/evidence/ms2/containers.png) and [dated status](docs/evidence/ms2/containers.json) |
| ✓ | 2. Dockerfiles, uv projects and locks | [API](services/api/README.md), [App](services/app/README.md), [RAG](services/rag/README.md), [Vision](services/vision/README.md): each folder owns `Dockerfile`, `pyproject.toml`, `uv.lock`; Qdrant uses a pinned upstream image |
| ✓ | 2. Orchestration and exact build/run instructions | [Compose](compose.yaml), [Makefile](Makefile), [pipeline runner](scripts/run_pipeline.py), [setup](docs/setup.md), [architecture](docs/architecture.md#services-storage-and-data-flow) |
| ✓ | 2. End-to-end logs and sample input → output | [Pipeline log](docs/evidence/ms2/pipeline-run.txt), [extracted live sample](docs/evidence/ms2/pipeline_sample.json), [cold-start/training/restart acceptance log](docs/evidence/ms2/acceptance-run.txt) |
| ✓ | 3. Containerized chunking, vectorization and database integration | [RAG CLI](scripts/rag.py), [chunking](services/rag/src/inspectbeforebuy_rag/chunking.py), [embedding/Qdrant implementation](services/rag/src/inspectbeforebuy_rag/retrieval.py), [container](services/rag/Dockerfile) |
| ✓ | 3. RAG design and usage | [Design](docs/architecture.md#rag-pipeline-and-source-applicability), [service commands](services/rag/README.md) |
| ✓ | 3. Pipeline run with sample data and retrieval example | [Pipeline log](docs/evidence/ms2/pipeline-run.txt), [evaluation in acceptance log](docs/evidence/ms2/acceptance-run.txt), [Apple/eBay retrieval trace](docs/evidence/ms2/rag_example.json) |
| ✓ | 4. Containerized ingestion and preprocessing | [Vision job commands](services/vision/README.md#prepare-train-and-activate), [ingestion CLI](scripts/vision_data.py), [preparation](services/vision/src/inspectbeforebuy_vision/preparation.py), [transform](services/vision/src/inspectbeforebuy_vision/preprocessing.py) |
| ✓ | 4. Training scripts, dataset, hyperparameters and model versions | [Training implementation](services/vision/src/inspectbeforebuy_vision/training.py), [experiment documentation](docs/vision_baseline.md), [model manifest](artifacts/vision/resnet18-head-v2/manifest.json) |
| ✓ | 4. Experiment logs, early results and next iteration | [Epoch history](artifacts/vision/resnet18-head-v2/training.json), [test results](artifacts/vision/resnet18-head-v2/evaluation.json), [comparison](artifacts/vision/comparison-v1/comparison.json), [reproduction log](docs/evidence/ms2/acceptance-run.txt), [next experiments](docs/vision_baseline.md#next-experiments) |
| ✓ | 5. Application mock-up / wireframe | [Six-page wireframe](docs/figures/ms2/app_wireframe.svg), [page flow and explanation](docs/app_workflow.md#implementation-aligned-wireframe) |
| ✓ | 5. Working UI and backend interaction | [App router](services/app/src/inspectbeforebuy_app/main.py), [API client](services/app/src/inspectbeforebuy_app/ui.py), [recorded app](docs/figures/ms2/battery_supported.png), [demo steps](docs/app_workflow.md#quick-demo-and-seller-reply-branches), [restart proof](docs/evidence/ms2/acceptance-run.txt) |
| ✓ | Required data versioning and recovery | [DVC release pointer](data/releases/ms2-data-v1.dvc), [asset inventory and recovery evidence](docs/data_versioning.md), [empty-cache download](docs/evidence/ms2/dvc_roundtrip.json) |

Private GCS access must be arranged for artifact downloads. Qdrant is the documented
Chroma substitute and requires instructor acceptance if literal Chroma is required.
The RAG example uses real retrieval and a manually written grounded answer; no
credentialed LLM generation is claimed. The wireframe documents the implemented UI,
and is not a screenshot or a historical pre-implementation design.

## Documentation

| Guide | Purpose |
|---|---|
| [Setup](docs/setup.md) | Build/start commands, configuration, tests and optional GCP VM access |
| [App workflow](docs/app_workflow.md) | Pages, eBay import, demo reply branches, evidence review and removal |
| [Architecture and API](docs/architecture.md) | Service connections, contracts, requirements, evidence policies and endpoints |
| [Data versions and recovery](docs/data_versioning.md) | DVC/GCS releases, backups, restore and model rollback |
| [Vision baseline](docs/vision_baseline.md) | Dataset review/splits, training, metrics and MobileNet comparison |
| [MS2 report](docs/InspectBeforeBuy_MS2.md) | Deliverable mapping, measured results, evidence links and remaining work |

## Contributions

| Member | Area | Contributions |
|---|---|---|
| Zheng Ma | App workspace, RAG and containers | Co-implemented listing review and evidence display in the [workspace view](services/app/src/inspectbeforebuy_app/views/workspace.py), RAG document [chunking](services/rag/src/inspectbeforebuy_rag/chunking.py) and Qdrant reference [retrieval](services/rag/src/inspectbeforebuy_rag/retrieval.py), and the shared image [preprocessing](services/vision/src/inspectbeforebuy_vision/preprocessing.py) used by Vision training and inference. Tested the Vision model with personally captured photos and identified sensitivity to cropping and shadows. Verified local startup and container configuration. |
| Zhuolun (Jack) Wu | eBay integration, guided workflow and Vision | Implemented [eBay listing import](services/api/src/inspectbeforebuy_api/ebay_routes.py), guided navigation and [photo inspection](services/api/src/inspectbeforebuy_api/inspections.py). Developed the [Vision baseline](scripts/vision.py) and dataset preparation workflow. Tested OCR readings, listing removal, demo conversations and assessment updates after seller replies; refined the UI and documented the workflow. |
| Yifan Xu | Buyer requirements, evidence assessment and reproducibility | Implemented [buyer profiles](services/api/src/inspectbeforebuy_api/profile_routes.py), versioned requirements and [evidence assessment](services/api/src/inspectbeforebuy_api/assessment.py), including conflict resolution and screen-review integration. Added [data versioning](scripts/data_versioning.py), recovery verification and model comparison. Developed synthetic evaluation fixtures and tested requirement outcomes, evidence corrections and persistence; documented reproducibility and recovery procedures. |
| Yanle Lyu | Project initialization, RAG, containers and Vision testing | Initialized the repository structure and [development environment](docs/setup.md). Contributed to the [RAG pipeline](services/rag/README.md) and [Docker/Compose setup](compose.yaml). Tested [Vision inference](services/vision/README.md) and checked its integration with the application. |
| Yuan Zhang | Frontend UI and front-end/back-end connection | Co-implemented the Streamlit [router](services/app/src/inspectbeforebuy_app/main.py) and the listings, add-listing, progress, review and buyer-preferences [pages](services/app/src/inspectbeforebuy_app/views/). Co-implemented the front-end/back-end connection in the [API client](services/app/src/inspectbeforebuy_app/ui.py), including safe resubmission and readable API errors, and the [assessment table](services/app/src/inspectbeforebuy_app/assessment_view.py) that separates extracted readings from qualified results. Tested the app against a locally running API. |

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
