# InspectBeforeBuy

InspectBeforeBuy investigates used-product listings against a buyer's intended use
and requirements. It combines seller replies, OCR, provisional Vision findings,
retrieved guidance and a stateful purchasing Agent. Phones, cameras and computers
share one investigation loop: identify missing checks, retrieve sources, request
evidence and reassess when new information arrives.

The opt-in [purchase-goal prototype](docs/purchase-goals-prototype.md) adds one
Investigate entry, independent durable goals, a shared asynchronous worker pool,
explicit category-scoped memory and a zero-model-call watchdog. Its authenticated
API isolates users and retains task/model receipts across worker restarts. See
[local use and cloud deployment](docs/purchase-goals-deployment.md) for the separate
runtime, bounded budgets and the remaining deployment/course evidence requirements.

The current delivery is a [single-workspace local Docker trial](docs/trial-v1.md).
Real eBay Production item reads, buyer OAuth, one authorized message send and a
received seller reply have evidence. Later messages still require individual
approval. Real DeepSeek tests are limited and include explicitly labelled response
replays; arbitrary-category generalization and actual purchases are not established.
Cloud Run deployment, serverless training, the training pipeline and cloud monitoring
remain Milestone 3 work, tracked below.

Structured Agent telemetry and an isolated API/worker/App Docker acceptance
deployment are now implemented. Purchase, decline and conflict clarification
paths have API receipts, native traces and browser screenshots. Sellers, model
outputs and observations in these journeys are explicit deterministic fixtures;
see [monitoring and reproduction](docs/observability.md) and the
[acceptance record](docs/evidence/ms3-observability-20261101.json).

The local runtime now adds immutable saved-state history, shared storage for
repeated model inputs, hourly verified SQLite backups, bounded logs and an
independent worker watchdog with an App warning. The latest checks are 841/842
shared tests passing (only deferred photo4 skipped), API 6/6 and App 25/25.
The [goal acceptance report](docs/evidence/purchase-goals-20261101.json) records
30/30 offline positive opportunities and the five-request native campaign:
initial selection passed; a later evidence-update review returned REVISE.
Two additionally authorized requests produced an independent APPROVE and exposed a
redundant-assertion controller blocker. After that deterministic fix, replay of the
same frozen world and original native responses passes without additional calls.
The raw native failures and the passing replay are recorded separately.
See [storage, recovery and retention](docs/runtime-durability.md) and
[durability evidence](docs/evidence/runtime-durability-20261101.json). The historical
native crash cause is unconfirmed; automatic recovery and failure visibility
have been tested separately.

Harvard AC215 · [Milestone 3 status and remaining work](#milestone-3) ·
[MS2 report and evidence](docs/InspectBeforeBuy_MS2.md) ·
[MS2 demo video](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing) ·
[MS2 presentation](https://docs.google.com/presentation/d/17uudf5Yii7CukiizFsgc4SpZJ89EQNj-J_kz7NN7vNs/edit?usp=sharing)

## Milestone 3

Submit the full commit hash from **`milestone3`** on Canvas by **November 12,
2026, 10:00 PM ET**. Prepare a 15-minute team presentation; every member must be
able to explain the training, serving, Agent, infrastructure, tests and tradeoffs.

This branch starts at Milestone 2 commit `e96adca` and incorporates `agent-scratch`
at `06d4af5` with ordinary merge `090d0dc`. The original 92 Agent commits and
Milestone 2 team contributions are preserved. Continue development on `milestone3`.

### Changes since Milestone 2

| Area | Added behavior | Implementation and evidence |
|---|---|---|
| Agent planning | Dynamic investigation checks, source/tool selection, review feedback and repeated planning; immutable buyer requirements | [Investigator](services/api/src/inspectbeforebuy_api/investigator.py), [architecture and boundaries](docs/agent-autonomy.md) |
| Retrieval | Local RAG, keyless Exa web search, HTML/text/PDF reading and optional operator-managed community retrieval | [Source tools](services/api/src/inspectbeforebuy_api/research_sources.py), [retrieval acceptance](docs/evidence/web-retrieval-20261029.json) |
| Evidence and semantics | Quote/device/time/certainty validation, separate seller claims and observations, conflicts, corrections and stale-result invalidation | [Semantic verifier](services/api/src/inspectbeforebuy_api/semantic_verifier.py), [original Agent evaluation](docs/agent-v2.md) |
| Communication | Buyer OAuth, approved eBay send/read transport, durable inbox/outbox, duplicate protection and event-triggered reassessment | [Messaging evidence](docs/evidence/ebay-message-connection-v1.md), [received-reply follow-up](docs/evidence/goal-resolution-loop-20261028.json) |
| Execution and UI | Shared product entry, one current draft, explicit send approval, persisted jobs/leases/trace, restart recovery, bounded model requests and idle waiting without model calls | [Purchase pipeline](services/api/src/inspectbeforebuy_api/purchase_pipeline.py), [unified investigation evidence](docs/evidence/unified-purchase-20261029.json) |
| Evaluation | Frozen scenarios/gold/scorers, offline rules separated from response replay and actual model requests | [Benchmark](docs/purchase-benchmark-v1.md), [latest real-response checkpoints](docs/evidence/purchase-continuation-20261029.json) |
| Observability and deployment acceptance | Correlated request/case/job/tool/model JSON events, usage-aware read-only monitoring, isolated simulated messaging and three browser journeys | [Monitoring](docs/observability.md), [MS3 acceptance](docs/evidence/ms3-observability-20261101.json) |

### Course requirements and remaining deliverables

Status as of November 1, 2026. Local Docker or a successful hosted DeepSeek call
does not demonstrate serverless training, a Cloud Run deployment or Vertex AI
Pipelines. The Agent's runtime DAG is separate from the course ML training pipeline.

| Requirement | Current evidence | Remaining work and acceptance |
|---|---|---|
| Experiment tracking | MS2 local [training history](artifacts/vision/resnet18-head-v2/training.json), [configuration and metrics](docs/vision_baseline.md) | Vision teammate: track the new fine-tuning run in W&B or a documented equivalent; save run URL/screenshot, dataset split, seed, parameters, metrics and checkpoint hash |
| Serverless training | Reproducible local/container training exists; no MS3 serverless training run recorded | Vision teammate: complete at least one successful Vertex AI training job or TF-approved equivalent; commit its configuration, exact reproduction command, job ID and logs |
| Serverless deployment | Local API, Vision, RAG, worker and App run in Docker; no Cloud Run/Cloud Functions URL recorded | Deploy at least the prediction API with its active model to Cloud Run; document image digest, configuration, redeployment, TF access and a real response from the deployed URL |
| Automated ML workflow | [Local pipeline runner](scripts/run_pipeline.py) and separate Vision prepare/train/evaluate commands | Build and execute a Vertex AI Pipeline or approved equivalent for preprocessing, training and/or evaluation; save its specification, execution ID and artifacts |
| Production monitoring | Structured API/worker events, native receipts and read-only usage/latency snapshots tested in Docker; success and validation failure correlated; privacy and exception tests | Verify Cloud Logging ingestion, access, retention and actual cloud queries after cloud deployment; no cloud monitoring acceptance yet |
| Working model API | FastAPI prediction and investigation endpoints, OpenAPI, unit/integration tests | Connect the teammate's final Vision artifact without changing evidence meaning; verify the same contract from the deployed endpoint and document sample inputs/outputs |
| Submission evidence | Historical MS2 screenshots and bounded local/real-model Agent reports | Add MS3 training-run screenshot, deployed prediction-response screenshot, pipeline execution and logs; record the final tested `milestone3` commit hash |

Multi-GPU training is conditional on the workload. Discuss alternatives with the
TF if they replace a required course component; do not mark an alternative accepted
before that discussion. Vision fine-tuning is assigned to a teammate. The Agent
workstream supplies integration, deployment behavior, evaluation and observability;
using DeepSeek does not require training that hosted model for this submission.

### Agent workstream priorities

- [ ] **P0 — Vision handoff:** agree on the existing `/vision/predict` input/output contract, preprocessing, model version, checkpoint hash, thresholds and abstention behavior. Keep machine findings distinct from verified physical-device facts.
- [ ] **P0 — Deployable state and execution:** provide Cloud Run configuration, persistent case/job/evidence storage and a supported worker trigger. The current local SQLite volume and continuously running Docker worker are not a cloud deployment plan. Select durable storage and verify restart/concurrency before enabling real user tasks.
- [x] **P0 — Local deployed user journeys:** purchase, decline and conflict clarification then continuation passed through the isolated Docker API/worker and actual browser UI. Saves requests/responses, trace and screenshots; all model/seller/observation fixtures are labelled. Cloud repetition and fresh real-model acceptance remain pending.
- [x] **P0 — Monitoring implementation:** correlate requests, cases, jobs, tools and model attempts; record latency, errors, request origin and token usage with unknowns retained. Privacy filtering and concurrent contexts are tested; see [monitoring](docs/observability.md). Cloud log ingestion and TF access remain pending.
- [ ] **P1 — Quality gate:** freeze new unseen expressions/category cases before fixes; separately score raw model strategy, code-assisted behavior, factual writeback, action necessity and false recommendations. The existing 24-case fixture/replay results do not establish unseen generalization.
- [ ] **P1 — Submission and shared understanding:** capture cloud evidence, deployment/reproduction commands, cost/latency tradeoffs and limitations; rehearse one purchase investigation trace and the Vision training-to-serving lineage with every team member.

Cloud Run instance files disappear when the instance stops; persistent evidence
and SQLite recovery must not rely on that filesystem. See the [container contract](https://docs.cloud.google.com/run/docs/container-contract).
Structured JSON on stdout/stderr can be collected by [Cloud Logging](https://docs.cloud.google.com/run/docs/logging).
The training workflow should bind real inputs, outputs and containerized steps;
see [Vertex AI Pipelines](https://docs.cloud.google.com/vertex-ai/docs/pipelines/introduction).

### Current acceptance boundary

The monitoring delivery was checked with 696 shared tests: 695 passed, 1 skipped
(photo4 explicitly deferred), including 8 real temporary PostgreSQL tests, plus
6/6 API service and 25/25 App tests. There are 37 new telemetry/simulated-messaging
tests. Original 24-case rules regression and semantic 24-case replay pass with
zero false recommendations; the latter uses 22 historical completions and makes
no new provider requests. Latest phone/camera/computer saved real-model states reach one unsent draft
and stable waiting. The computer continuation passed with a fresh response; the
camera required exact metadata repair and zero-call replay; the phone reused its
previous real response. These are pre-send checks for simulated products, not
three completed real seller conversations or orders. Original 24-case regression
and semantic response-replay evidence remain linked in the latest report.

The local Agent model remains offline by default. No new model allowance or seller
send permission is granted by branch creation. XHS native search still has a login
limitation; optional persistent operator sessions and Exa fallback do not establish
a hosted multi-user XHS service. No MS3 cloud training/deployment/monitoring result
is claimed until corresponding running-system evidence is saved.

## Quick start

Clone the development branch, start Docker, and use Git and Python 3.11+:

```sh
git clone --branch milestone3 https://github.com/jackwu-beep/AC215_OtherCandidate.git
cd AC215_OtherCandidate
make run
python3 scripts/trial.py start
```

`make run` prepares the pinned assets and base services on a fresh machine.
The trial command then starts the local purchase assistant with models offline,
backs up existing trial state before updating containers and does not grant live
message permission. An already prepared checkout can use the trial command
directly; see [setup](docs/setup.md) for models, RAG assets and private release access.
Open **http://localhost:8501**. The API defaults to port **8000**; `.env` can
override ports. Consult the running Compose project for actual ports.

Rules, OCR, RAG and Vision can run without an LLM key. Intelligent investigation
requires a configured model and a separately authorized request allowance; an
offline task remains incomplete. Production import needs Browse credentials,
and live messaging needs buyer OAuth plus explicit per-message approval. Store
credentials only in ignored local configuration or the deployment secret store.

## API access

Current local API documentation is at `http://localhost:8000/docs`, with the schema
at `/openapi.json`. A deployed API URL and its TF access method are still pending;
the following examples target the local service, not an existing cloud deployment.

| Endpoint | Input/output and behavior |
|---|---|
| `GET /health`, `GET /ready` | Process health and database/artifact readiness; health alone does not prove model readiness |
| `POST /vision/predict` | JSON with `data_base64`, optional `image_id` and `view_type`; returns `finding`, uncalibrated score/probabilities and model/data/hash provenance, or an explicit unavailable/abstain outcome |
| `POST /investigations` | Product, intended use, optional typed requirements, event ID and simulation flag; creates a persisted case |
| `GET /investigations/{case_id}` | Current recommendation, checks, evidence and pending action; reading does not call the model |
| `GET /investigations/{case_id}/trace` | Saved model/tool receipts and audit records |
| `POST /investigations/{case_id}/evidence` | New evidence with event ID and expected revision; invalidates stale results and queues reassessment |

Create a clearly labelled simulated investigation:

```sh
curl --fail-with-body http://localhost:8000/ready
curl --fail-with-body http://localhost:8000/investigations \
  -H 'Content-Type: application/json' \
  --data-binary '{
    "event_id": "ms3-readme-example",
    "product": {"title": "Used iPhone 13", "model": "iPhone 13", "category": "phone", "subject": "simulated-ms3-phone"},
    "intent": {"use": "Battery health at least 90%, with a Battery Health screenshot from the actual unit.", "requirements": [{"requirement_id": "battery", "attribute": "battery_health_pct", "operator": "gte", "target": 90, "unit": "percent", "evidence_kind": "observation"}]},
    "is_simulated": true
  }'
```

Use the returned `case_id` with the GET endpoints. An offline model does not
produce a completed intelligent investigation. For prediction, send the JSON
below to `/vision/predict` after replacing the base64 placeholder with a real
supported image; the response retains `independent_device_verification=false`.

```json
{"data_base64": "<base64-encoded image>", "image_id": "ms3-example", "view_type": "front_screen"}
```

Use that saved input with:

```sh
curl --fail-with-body http://localhost:8000/vision/predict \
  -H 'Content-Type: application/json' \
  --data-binary @vision-request.json
```

Existing API/contract tests are in [shared tests](test/README.md),
[Agent tests](test/test_unified_purchase.py) and [Vision integration tests](test/test_vision_integration.py).
The MS3 deployment deliverable must repeat this prediction request against its
actual service URL and save the response, service revision and screenshot.

## Submission Checklist

This is the historical **Milestone 2** checklist, not MS3 completion. Start with
the [MS2 report](docs/InspectBeforeBuy_MS2.md). The checked items below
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
The historical MS2 RAG example uses real retrieval and a manually written grounded
answer; it does not include credentialed LLM generation. The wireframe documents the implemented UI,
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
| [Agent architecture](docs/agent-autonomy.md) | Unified investigation, source tools, review loop, persistence and boundaries |
| [Agent backlog](docs/agent-autonomy-todo.md) | Detailed implementation/quality gates and historical acceptance scope |
| [Latest Agent acceptance](docs/evidence/purchase-continuation-20261029.json) | Actual provider calls, replay provenance, checks, limitations and local evidence locations |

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
| Agent worker | Persisted investigation jobs, bounded model/source execution and approved conversation polling | Internal; no public ingress |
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
services. The local trial uses SQLite and Qdrant; PostgreSQL/object-store adapters
exist but do not establish a deployed cloud configuration. The Agent now supports
bounded planning, Exa MCP retrieval and approved messaging; its new general
investigator uses ToolRuntime directly while the earlier Skill/DAG path remains
available. Serverless training, the course ML pipeline and cloud serving/monitoring
remain pending above. Hosted DeepSeek inference has limited real-response evidence.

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
