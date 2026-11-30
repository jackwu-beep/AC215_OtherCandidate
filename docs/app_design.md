# Application design (Milestone 4)

InspectBeforeBuy helps a buyer choose a used phone, camera or computer. The buyer describes what
they want, the app finds real eBay listings, checks each one against the buyer's conditions, asks for
missing evidence, and can check a phone-screen photo for cracks.

This document covers the user interface, the system and technical architecture, how data moves
through the system, one runtime sequence, the API contract and the code organization. Run
instructions are in the [README](../README.md); test instructions are in [test/README.md](../test/README.md).

## 1. User interface

### Wireframe from Milestone 2

The MS2 app checked one listing at a time. Its six-page wireframe is the starting point for the
current interface.

![MS2 wireframe: six pages and workspace controls](figures/ms2/app_wireframe.svg)

### Current interface

The MS3/MS4 app replaces "check one listing" with "pursue one purchase goal". The same Streamlit
frontend serves both; the goal workspace is selected with `IBB_GOALS_UI=1`, which the local stack
and the hosted app both set.

| Screen | Screenshot |
|---|---|
| Purchase board: candidates, photos, prices, what matches and what is still unknown | ![Purchase board](evidence/ms3-production-20261110/hosted-shortlist.png) |
| Screen-photo check inside a candidate's investigation | ![Photo check](evidence/ms3-production-20261110/hosted-browser-photo.png) |

These screenshots come from the hosted MS3 release, which runs the same frontend code.

### Primary user flow

```mermaid
flowchart LR
    A[Enter access token] --> B[Describe the purchase]
    B --> C[Review and edit conditions]
    C --> D[Purchase board with real candidates]
    D --> E[Open a candidate's investigation]
    E --> F[Upload a screen photo]
    F --> G[See crack / no crack / abstain]
    E --> H[Review evidence and draft seller questions]
    D --> I[Compare candidates]
    I --> J[Open the exact eBay listing or record the outcome]
```

| Step | What the user does | Control in the UI |
|---|---|---|
| 1 | Signs in with a private token | **Private access token** |
| 2 | Types a request such as "iPhone 13 at most USD 200 before tax" | Request box |
| 3 | Confirms the conditions the app extracted | **Apply confirmed instruction** |
| 4 | Reads the shortlist; candidates are grouped by status | **Meets conditions** and the other board groups |
| 5 | Opens one candidate | **Review investigation** |
| 6 | Uploads a PNG or JPEG of the phone's front (up to 4 MiB) | **Questions and evidence** → **Inspect a phone screen photo** → **Check screen photo** |
| 7 | Reads retrieved Apple/eBay guidance | **Reference guidance** |
| 8 | Records what happened | **Save purchase outcome** |

### Usability

| Requirement | Implementation |
|---|---|
| Layout | Streamlit wide layout with a shared theme (`theme.py`, `.streamlit/config.toml`); desktop browser is the supported target |
| Loading indicators | `st.spinner` while saving a search and loading findings; `st.status` shows investigation progress on the board, which refreshes every 5 seconds |
| Error states | API errors are caught in `goal_client.py` and shown as readable messages; an unavailable photo model returns "Photo model is unavailable. No purchase evidence was changed." |
| Empty states | Explicit messages when items have not been investigated yet, when no facts could be read from an upload, and when there is no activity history |
| Input limits | Photo uploads are checked in the browser and again by the API (type, 4 MiB, pixel count) |

## 2. Solution architecture

```mermaid
flowchart LR
    Browser --> App[Frontend<br/>Streamlit]
    App -->|HTTP + user token| API[Goal API<br/>FastAPI]
    API --> DB[(PostgreSQL<br/>goals, candidates, evidence, jobs)]
    API --> Files[(Original uploads)]
    API -->|POST /predict| Vision[Vision service<br/>ResNet-18 crack model]
    API -->|POST /retrieve| RAG[RAG service]
    RAG --> Qdrant[(Qdrant<br/>vector index)]
    Worker[Background workers] --> DB
    Worker --> eBay[eBay Browse API]
    Worker --> LLM[LLM provider<br/>planner and reviewer]
    API -.same code image.- Worker
```

| Component | Responsibility |
|---|---|
| Frontend | Sign-in, request entry, purchase board, investigation view, photo upload, comparison. It holds no business rules and calls only the Goal API |
| Goal API | Authentication, goals and conditions, evidence intake, comparison, negotiation drafts, the photo-inspection endpoint. It decides whether a candidate can be recommended |
| Workers | Run short saved jobs: plan, search, read listing details, rank, investigate, review. Locally two workers run inside the API process; in the cloud they are a separate Cloud Run service |
| Vision service | Classifies one front-screen photo as `crack`, `no_crack` or `abstain` |
| RAG service | Returns Apple/eBay guidance passages with their sources |
| PostgreSQL | Durable state; every change is versioned |
| Qdrant | Vector search over 102 guidance chunks |

Three roles call an LLM (goal planner, candidate planner, independent reviewer). Everything that must
be exact, such as budgets, revisions and recommendation eligibility, is plain code. See the
[agent diagram](figures/agent-workflow-en.png).

## 3. Technical architecture

| Layer | Technology |
|---|---|
| Frontend | Python 3.11, Streamlit, httpx |
| API and workers | FastAPI, Pydantic contracts (`contracts/`), uvicorn |
| Models | PyTorch and torchvision (ResNet-18, layer4 fine-tuned); Tesseract OCR; MiniLM embeddings for retrieval |
| LLM | Provider adapter with `offline`, `deepseek`, `openai` and `vertex` modes; the local demo and CI use `offline` |
| Storage | PostgreSQL 15 (goal stack), SQLite (legacy tracker and tests), Qdrant 1.15.5, local volume or GCS for uploads |
| Packaging | One Dockerfile, `pyproject.toml` and `uv.lock` per service; Docker Compose for local runs |
| Cloud | Cloud Run services and jobs, Cloud Tasks and Scheduler, Artifact Registry, Cloud Logging, Secret Manager |
| ML operations | Weights & Biases tracking, Cloud Run Jobs with Workflows for training, DVC with GCS for data versions |
| CI | GitHub Actions: ruff lint, container builds, unittest with coverage, Playwright browser tests |

Design patterns used:

- **Thin client.** The frontend renders API data and sends user actions. No decision logic lives in it.
- **Typed contracts.** Request and response shapes are Pydantic models shared from `contracts/`, with generated JSON schemas.
- **Safe retries.** Every write carries an event ID and the revision it was based on. A repeated request is applied once; a stale one is rejected with `409`.
- **Durable job queue.** Work is split into short jobs stored in the database with leases, so progress survives restarts and closed browsers.
- **Separate evidence types.** Listing text, seller statements, photo observations and reference guidance are stored and judged separately.
- **Service boundary for models.** Vision and RAG are separate services behind small HTTP APIs, so a model can be replaced without changing the app.
- **Hash-checked assets.** Model files and datasets are verified by SHA-256 when loaded and when packaged.

## 4. Data flow

```mermaid
flowchart TB
    subgraph offline["Offline: data science"]
        D1[Public screen-crack dataset<br/>520 images] --> D2[Audit, review and dedupe<br/>391 images]
        D2 --> D3[Grouped split 274 / 59 / 58]
        D3 --> D4[Preprocess: grayscale,<br/>letterbox to 224 px, normalize]
        D4 --> D5["Fine-tune layer4 + head<br/>tracked in WD5[Fine-tune layer4 + head<br/>tracked in W&B]B"]
        D5 --> D6[Model release<br/>weights + manifest with hashes]
        G1[Apple and eBay guidance<br/>11 documents] --> G2[Section-aware chunks<br/>102 chunks]
        G2 --> G3[MiniLM embeddings] --> G4[(Qdrant index)]
    end
    subgraph online["Online: serving"]
        D6 --> V[Vision service]
        G4 --> R[RAG service]
        U[User request and photo] --> F[Frontend]
        F --> A[Goal API]
        E[eBay listings] --> A
        A --> V
        A --> R
        A --> S[(PostgreSQL + uploads)]
        A --> F
    end
```

| Stage | What happens | Code |
|---|---|---|
| Ingestion | Download and audit the image dataset; import guidance documents with recorded hashes | `scripts/vision_data.py`, `services/vision/.../dataset.py`, `scripts/rag.py` |
| Preprocessing | Review, dedupe and split images; the same transform is used in training and serving | `services/vision/.../preparation.py`, `preprocessing.py`; `services/rag/.../chunking.py` |
| Training | Fine-tune and evaluate; log to W&B | `services/vision/.../training.py`, `wandb_tracking.py`, `scripts/cloud_training.py` |
| Inference | Load hash-checked weights; classify one image | `services/vision/.../model.py`, `main.py` |
| API | Validate the upload, store it, call Vision, return the result with provenance | `services/api/.../goals_app.py`, `goal_vision.py` |
| Frontend | Upload control and result display | `services/app/.../photo_upload.py`, `views/goals.py` |

## 5. Sequence: checking a screen photo

```mermaid
sequenceDiagram
    actor User
    participant App as Frontend (Streamlit)
    participant API as Goal API (FastAPI)
    participant Store as PostgreSQL + uploads
    participant Vision as Vision service

    User->>App: Choose photo, click "Check screen photo"
    App->>App: Check type and size (PNG/JPEG, up to 4 MiB)
    App->>API: POST /v1/goals/{id}/candidates/{candidate}/inspect-photo<br/>{data_base64, view_type}
    API->>API: Authenticate user, check the goal belongs to them
    API->>API: Decode and validate the image
    API->>Store: Save the original, link it to the candidate
    API->>Vision: POST /predict {data_base64, view_type, image_id}
    Vision->>Vision: Preprocess, run ResNet-18, apply threshold
    Vision-->>API: finding, score, image hash, model version and hashes
    API->>API: Check image hash and approved model version
    API-->>App: Prediction + artifact hash + "provisional image signal"
    App-->>User: "Model finding: crack / no_crack / abstain"
    Note over API,Vision: If Vision fails, the API returns 503 and changes no evidence
```

The result is a provisional signal about one image. It does not change whether a candidate can be
recommended until the buyer records their own observation.

## 6. API contract summary

Full references: [Vision prediction API](prediction_api.md), [Goal API](cloud-release.md#api), and the
generated OpenAPI page at `/docs` on each running service (locally <http://127.0.0.1:18090/docs>).

### Vision service

| Method and path | Request | Response |
|---|---|---|
| `GET /health` | none | `{service, status, model_ready, model_version}` |
| `GET /ready` | none | Same as `/health`; `503` if the model failed to load |
| `POST /predict` | `{data_base64, view_type?, image_id?}` | `{finding, model_score, probabilities, reason, image_sha256, model_version, head_sha256, ...}`; `422` for invalid input |

### Goal API (main endpoints)

All `/v1` routes need the user's token. Writes include an event ID and the revision they are based on.

| Method and path | Purpose | Request | Response |
|---|---|---|---|
| `GET /health`, `GET /ready` | Liveness and readiness | none | Status |
| `POST /v1/input/preview` | Turn a typed request into draft conditions | `{request, search_query?, conditions?, category?}` | Draft with extracted conditions |
| `POST /v1/input/commit` | Save the confirmed draft as a goal | `{draft_id, event_id}` | Goal view |
| `GET /v1/goals`, `GET /v1/goals/{id}` | List goals; read one goal with its candidates | none | Goal view |
| `PUT /v1/goals/{id}`, `PUT /v1/goals/{id}/specification` | Edit the request or conditions | New values + revision | Updated goal |
| `POST /v1/goals/{id}/actions` | Pause, resume, cancel, search again | `{action, event_id, expected_revision}` | Updated goal |
| `GET /v1/goals/{id}/candidates/{candidate}` | Read one candidate's investigation and evidence | none | Investigation view |
| `POST /v1/goals/{id}/candidates/{candidate}/evidence` | Add evidence or a correction | Evidence item | Updated candidate |
| `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo` | Check a screen photo | `{data_base64, view_type}` | Vision prediction + `artifact_sha256` + `evidence_scope`; `503` if the model is unavailable |
| `POST /v1/goals/{id}/comparison` | Compare candidates side by side | `{candidate_ids}` | Comparison table |
| `POST /v1/goals/{id}/candidates/{candidate}/negotiation` | Prepare a bounded price proposal | Offer limits | Draft proposal for approval |
| `GET /v1/goals/{id}/trace` | Private record of jobs and model calls | none | Trace |

Common errors: `401/403` authentication, `404` not found, `409` stale revision or reused event ID,
`422` invalid input, `429` active-goal limit, `503` dependency unavailable.

### RAG service

| Method and path | Request | Response |
|---|---|---|
| `GET /health`, `GET /ready` | none | Status; `/ready` checks the index |
| `POST /retrieve` | `{query, top_k?, rerank?, scope?}` | Passages with text, source URL, section and score |

## 7. Code organization

```text
services/
  app/        Frontend (Streamlit)
    src/inspectbeforebuy_app/
      main.py, ui.py           router and shared page shell
      goal_client.py           the only place that calls the API
      views/                   pages: goals.py (purchase workspace) and legacy tracker pages
      goal_board.py, investigation_view.py, negotiation_view.py, photo_upload.py, ...
    tests/                     frontend unit tests
  api/        Backend (FastAPI) and background workers
    src/inspectbeforebuy_api/  goals_app.py (routes), purchase_goal_*.py, investigator.py,
                               goal_vision.py, llm.py, observability.py, ...
  vision/     Data science: dataset, preprocessing, training, tracking, model serving
  rag/        Data science: document chunking, embeddings, retrieval
contracts/    Shared request/response models and generated JSON schemas
config/       Compose files, model and deployment configuration
scripts/      Command-line tools: local stack, training, deployment, evaluation, CI entry points
test/         Shared unit and integration tests; test/e2e/ browser tests
tools/        Locked tool environments (ci, e2e, vertex, versioning)
data/         Dataset manifests and DVC pointers
artifacts/    Model releases with manifests
docs/         Guides and dated evidence
.github/workflows/   CI and release workflows
```

Rules the layout follows:

- **Frontend, backend and data science are separate services.** Each has its own Dockerfile, dependency lock and tests, and they talk only over HTTP.
- **Shared shapes live in `contracts/`,** not copied between services.
- **Training code and serving code share one preprocessing module,** so the model sees the same input in both.
- **Scripts are entry points only;** logic lives in the service packages where it is tested.

## 8. Running and testing locally

| Item | Value |
|---|---|
| Start everything | `make demo` |
| Frontend | <http://127.0.0.1:18590> |
| API and OpenAPI docs | <http://127.0.0.1:18090>, <http://127.0.0.1:18090/docs> |
| Stop | `make demo-stop` |
| Containers | `app`, `api`, `vision`, `rag`, `db` (PostgreSQL), `qdrant` ([compose file](../config/compose.local.yaml)) |
| Local data | The local demo uses bundled sample listings and the `offline` LLM mode, so it needs no keys and makes no paid calls. Vision and retrieval run the real models |
| Tests | [test/README.md](../test/README.md): unit, integration, browser end-to-end and coverage |
| CI | [.github/workflows/pr-checks.yml](../.github/workflows/pr-checks.yml): lint, builds, tests, coverage gate of 50% for API code |
