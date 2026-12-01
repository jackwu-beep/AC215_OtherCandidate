# Application design (Milestone 4)

InspectBeforeBuy helps a buyer choose a used phone, camera or computer. The buyer describes what
they want, the live app finds eBay listings, checks each one against the buyer's conditions, asks for
missing evidence, and can check a phone-screen photo for cracks.

This document covers the user interface, the system and technical architecture, how data moves
through the system, runtime sequences, the API contract and the code organization. Run
instructions are in the [README](../README.md); test instructions are in [test/README.md](../test/README.md).

**Execution modes:** `make demo` and browser CI use fixed listing and LLM/planning fixtures.
They run real HTTP services, PostgreSQL, original-photo storage, ResNet inference and RAG retrieval.
Live eBay/LLM execution is separately configured; an offline browser pass does not establish
live-market recommendation quality. The formal held-out evaluation remains gated.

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
| Local purchase board: fixture candidates, prices, matching and unknown conditions | ![Purchase board](evidence/ms4-acceptance-20261201/local-screens/purchase-board.png) |
| Real crack inference through the local frontend and API | ![Photo check](evidence/ms4-acceptance-20261201/local-screens/prediction-screen-png.png) |
| Visible dependency failure, with recommendations preserved | ![Vision unavailable](evidence/ms4-acceptance-20261201/local-screens/vision-unavailable.png) |

These sanitized screenshots are Jack's recorded local acceptance, executed November 30 for the
December 1 submission. They test source `777972d`; later documentation/CI checks are recorded
separately in the [shared evidence index](evidence/ms4-acceptance-20261201/README.md).

### Primary user flow

```mermaid
flowchart LR
    A[Enter access token] --> B[Describe the purchase]
    B --> C[Review and edit conditions]
    C --> D[Purchase board with ranked candidates]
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
| Loading indicators | `st.spinner` while saving a search and loading findings; `st.status` shows investigation progress and the board polls for updates |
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
    Worker --> eBay[Marketplace adapter<br/>eBay live or local fixture]
    Worker --> LLM[Model adapter<br/>provider or offline fixture]
    API -.same code image.- Worker
```

| Component | Responsibility |
|---|---|
| Frontend | Sign-in, request entry, purchase board, investigation view, photo upload, comparison. It holds no business rules and calls only the Goal API |
| Goal API | Authentication, goals and conditions, evidence intake, comparison, negotiation drafts, the photo-inspection endpoint. It decides whether a candidate can be recommended |
| Workers | Claim short saved jobs: plan, search, read listing details, rank, investigate, review. The local demo runs two workers inside the API process; cloud workers run in a separate Cloud Run service |
| Goal state and task queue | PostgreSQL stores requirements/revisions, candidates, evidence and leased jobs. Workers validate the current revision before accepting results |
| Watchdog | Handles expired leases, deadlines, stale evidence and recovery. It schedules corrective work; it does not call the LLM itself |
| Vision service | Classifies one front-screen photo as `crack`, `no_crack` or `abstain` |
| RAG service | Returns Apple/eBay guidance passages with their sources |
| PostgreSQL | Durable state; every change is versioned |
| Qdrant | Vector search over 102 guidance chunks |

Three roles call an LLM (goal planner, candidate planner, independent reviewer). Everything that must
be exact, such as budgets, revisions and recommendation eligibility, is plain code. See the
[agent diagram](figures/agent-workflow-en.png).

The role entry points are `goal_planner.py`, `investigator.py` / `investigation_prompts.py` and the model adapter
`llm.py`. Queue claiming, eligibility, budgets and revision checks live in
`purchase_goal_store.py`, `purchase_goal_worker.py` and the deterministic controller.
The exact model/provider can differ by role. The offline demo substitutes fixture responses
at the adapter boundary, rather than pretending to contact a provider.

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
- **Safe retries.** Durable goal actions use event IDs and applicable revision checks. Identical retries are idempotent; conflicting or stale writes return `409`. Photo inference accepts image data and a view type, while instructions use a separate draft/commit flow; these do not share one universal write schema.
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
        D4 --> D5["Fine-tune layer4 + head<br/>tracked in W&B"]
        D5 --> D6[Model release<br/>weights + manifest with hashes]
        G1[Apple and eBay guidance<br/>11 documents] --> G2[Section-aware chunks<br/>102 chunks]
        G2 --> G3[MiniLM embeddings] --> G4[(Qdrant index)]
    end
    subgraph online["Online: serving"]
        D6 --> V[Vision service]
        G4 --> R[RAG service]
        U[User request and photo] --> F[Frontend]
        F <-->|request and result| A[Goal API]
        E[Marketplace listings<br/>live or fixture] --> A
        A <-->|photo and finding| V
        A <-->|query and source passages| R
        A --> S[(PostgreSQL + uploads)]
    end
```

| Stage | What happens | Code |
|---|---|---|
| Ingestion | Download and audit the image dataset; import guidance documents with recorded hashes | `scripts/vision_data.py`, `services/vision/.../dataset.py`, `scripts/rag.py` |
| Preprocessing | Review, dedupe and split images; the same transform is used in training and serving | `services/vision/.../preparation.py`, `preprocessing.py`; `services/rag/.../chunking.py` |
| Training | Fine-tune layer4/head and evaluate; log to W&B. The baseline trainer remains head-only | `services/vision/.../finetuning.py`, `expansion_training.py`, `vertex_workflow.py`, `wandb_tracking.py`; `scripts/cloud_training.py` |
| Inference | Load hash-checked weights; classify one image | `services/vision/.../model.py`, `main.py` |
| API | Validate the upload, store it, call Vision, return the result with provenance | `services/api/.../goals_app.py`, `goal_vision.py` |
| Frontend | Upload control and result display | `services/app/.../photo_upload.py`, `views/goals.py` |

## 5. Runtime sequences

### Request, conditions and queued investigation

```mermaid
sequenceDiagram
    actor Buyer
    participant UI as Streamlit frontend
    participant API as Goal API
    participant DB as PostgreSQL state and queue
    participant Worker as Leased worker
    participant Adapter as Marketplace and model adapters
    Buyer->>UI: Describe purchase and review editable conditions
    UI->>API: POST /v1/input/preview (synchronous)
    API->>DB: Save expiring owner-scoped draft
    API-->>UI: Draft, conditions, clarification questions
    Buyer->>UI: Confirm instruction
    UI->>API: POST /v1/input/commit (synchronous)
    API->>DB: Save goal and enqueue planning job
    API-->>UI: kind and goal_id (or saved preference value)
    Worker->>DB: Claim one job with lease and generation
    Worker->>Adapter: Plan, search or investigate one bounded step
    Adapter-->>Worker: Typed response or failure
    Worker->>DB: Validate revision, save findings, queue next step
    UI->>API: GET /v1/goals/{id} (poll)
    API->>DB: Read saved progress and recommendation eligibility
    API-->>UI: Candidates, supported/missing/conflicting evidence
    Note over Worker,DB: Watchdog recovers expired leases and checks deadlines
    Note over Worker,Adapter: Offline demo uses fixtures. Live adapters require configuration
```

Preview parses and stores conditions synchronously without an LLM call. Committing a new goal
returns saved state; search and candidate investigations progress through queued jobs rather
than holding the browser request open. A draft expires after 900 seconds. Queue leases default
to 120 seconds and are renewed during active work. Provider and tool timeouts are configured
independently; `llm.py` defaults to 30 seconds, while live research settings can extend that
timeout. A timeout does not establish that a provider request cost nothing or that an outgoing
message can be resent. See `purchase_goal_store.py` and `purchase_goal_worker.py` for recovery.

### Synchronous screen-photo check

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
    Note over API,Vision: On Vision failure: 503, no passing evidence or recommendation update
```

The result is a provisional signal about one image. It does not change whether a candidate can be
recommended until the buyer records their own observation.
The upload bytes/reference may already be stored when Vision fails. They are not promoted to
verified purchase evidence. `GoalVision` defaults to a 30-second HTTP timeout (configurable
from 1 to 90 seconds); image inference is synchronous and is not a queued training job.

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

All `/v1` routes need the user's token. State-changing goal/evidence actions use event IDs and
expected revisions where specified by their Pydantic contract. Preview and photo inference
have their own input shapes; they do not require every generic write field.

| Method and path | Purpose | Request | Response |
|---|---|---|---|
| `GET /health`, `GET /ready` | Liveness and readiness | none | Status |
| `POST /v1/input/preview` | Turn a typed request into draft conditions | `{request, search_query?, conditions?, category?}` | Draft with extracted conditions |
| `POST /v1/input/commit` | Apply a confirmed draft | `{draft_id, event_id}` | `{kind: "goal", goal_id}` or `{kind: "preference", value}` |
| `GET /v1/goals`, `GET /v1/goals/{id}` | List goals; read one goal with its candidates | none | Goal view |
| `PUT /v1/goals/{id}`, `PUT /v1/goals/{id}/specification` | Edit the request or conditions | New values + revision | Updated goal |
| `POST /v1/goals/{id}/actions` | Pause, resume, cancel, search again | `{action, event_id, expected_revision}` | Updated goal |
| `GET /v1/goals/{id}/candidates/{candidate}` | Read one candidate's investigation and evidence | none | Investigation view |
| `POST /v1/goals/{id}/candidates/{candidate}/evidence` | Add evidence or a correction | `{event_id, expected_revision, evidence: [...]}` | Updated goal view |
| `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo` | Check a screen photo | `{data_base64, view_type}` | Vision prediction + `artifact_sha256` + `evidence_scope`; `503` if the model is unavailable |
| `POST /v1/goals/{id}/comparison` | Compare candidates side by side | `{candidate_ids}` | Comparison table |
| `POST /v1/goals/{id}/candidates/{candidate}/negotiation` | Prepare a bounded price proposal | Offer limits | Draft proposal for approval |
| `GET /v1/goals/{id}/trace` | Private record of jobs and model calls | none | Trace |

Common errors: `401/403` authentication, `404` not found, `409` stale revision or conflicting event reuse,
`422` invalid input, `429` active-goal limit, `503` dependency unavailable.
An identical replay of an accepted event is idempotent rather than automatically a `409`.
For an endpoint walkthrough, `inspect-photo` accepts `{data_base64, view_type}` (PNG/JPEG,
4 MiB, at most 20 million pixels), verifies ownership, returns image/model provenance plus
`artifact_sha256` and `evidence_scope`, and returns `422` for invalid image input, `404` for an
inaccessible goal/candidate, or `503` when inference is unavailable. See `GoalPhoto` and
`GoalVision`; inspect the running `/openapi.json` for the complete generated contract.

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
      goal_client.py           purchase-goal API client (legacy pages use their own client)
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
- **Service logic lives in packages.** CLI scripts also contain orchestration, evaluation and
  CI/reporting logic, with shared tests under `test/`; they are not all trivial entry points.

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
