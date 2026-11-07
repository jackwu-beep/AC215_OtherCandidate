# InspectBeforeBuy — Milestone 3

An evidence-based purchase assistant for used electronics. Users describe what they want, receive real eBay candidates, investigate missing facts, compare alternatives, and open the exact listing while keeping their purchase workspace open.

**Harvard AC215 · Integration and Deployment**

Submission branch: `milestone3` · Due: **November 12, 2026, 10:00 PM ET**

## Key points

- **One workflow across products:** phones, cameras and computers share typed requirements and an investigation API; budget and deadline are optional.
- **Persistent agent execution:** a shared worker pool advances separate long-running goals with leases, checkpoints, scoped working memory and duplicate-call protection.
- **Separate planner and reviewer:** independent prompts, output contracts and configurable models; deterministic code controls evidence acceptance and recommendation eligibility.
- **Evidence before a recommendation:** advertised specifications, seller statements and actual-unit observations retain distinct meanings; corrections invalidate old conclusions.
- **Cloud integration:** private API/worker, public web UI and a narrowly scoped listing redirect, backed by PostgreSQL, object storage, Cloud Tasks and Scheduler.
- **Replaceable model services:** role-specific JSON language-model configuration and a versioned Vision prediction boundary; model changes retain provenance and require acceptance tests.

## Milestone 3 requirements

| Requirement | Implementation / reproducibility | Evidence and current status |
|---|---|---|
| Experiment tracking | [Vision training and evaluation](services/vision/README.md), [baseline metrics](docs/vision_baseline.md) | Existing local [training history](artifacts/vision/resnet18-head-v2/training.json); the new MS3 tracked training run and screenshot belong to the Vision workstream |
| Serverless training | Vision prepare/train/evaluate jobs and pinned service environment | Vertex training job configuration, successful job ID and logs must be supplied by the Vision workstream |
| Serverless deployment | [Cloud Build configuration](config/cloudbuild.goals.yaml), [Cloud Run deployment](scripts/deploy_purchase_goals.py), [deployment guide](docs/cloud-release.md) | Linux/amd64 images and local tests are checked separately from actual hosted acceptance; no new hosted URL is claimed here |
| Automated ML workflow | [Pipeline runner](scripts/run_pipeline.py), separate Vision preprocessing/training/evaluation | New Vertex AI Pipeline specification and execution evidence must accompany the Vision submission; the agent task queue is not an ML training pipeline |
| Production monitoring | Structured request/job/model logs, service revision, latency, usage and errors | [Log access and queries](docs/cloud-release.md#monitoring); hosted log screenshots and TF access are required after deployment |
| Working API | Authenticated goal and image-prediction endpoints, OpenAPI, integration tests | [API examples](docs/cloud-release.md#api), [verification](docs/evidence/predeployment-final-20261106/verification.json); real cloud IAM/queue behavior remains a deployment acceptance step |

## Changes since Milestone 2

| Area | Added functionality |
|---|---|
| Agent architecture | Goal coordinator, shared leased workers, goal planner, candidate planner, independent reviewer and watchdog |
| State and memory | Durable multi-user goals, scoped goal memory, explicit preference updates, evidence corrections and invalidation |
| User workflow | Real candidates and photos first, automatic assessment, investigation progress, editable conditions, comparison and recorded listing visits |
| Deployment | PostgreSQL/GCS persistence, Cloud Tasks/Scheduler execution, private service identity, public signed listing redirect and configurable model adapters |
| Evaluation | Offline and real-provider evidence distinguished; repeatable database, API, model-contract and browser checks |

## Agent workflow

```mermaid
flowchart TB
    POOL["Shared worker pool"]
    POOL --> GOAL_PLANNER["Goal Planner · LLM<br/>Product selection and search strategy"]
    POOL --> DISCOVERY["Search, read listing details<br/>and rank candidates"]
    POOL --> PLANNER["Candidate Planner · LLM<br/>Plan and advance the investigation"]
    USER["User input<br/>Text or confirmed speech transcript"] --> ENTRY["Unified Investigate entry"]
    ENTRY --> COORD["Goal Coordinator · code<br/>Identity, command routing, lifecycle and budgets"]
    MEMORY["Scoped preferences<br/>User / category / beneficiary"] --> COORD
    COORD --> GOALS[("Persistent goals and working memory<br/>Phone, camera and other purchase goals")]
    GOAL_PLANNER --> GOALS
    DISCOVERY --> GOALS
    PLANNER <--> TOOLS["Tool execution<br/>and evidence logging"]
    PLANNER --> REVIEWER["Independent Reviewer · LLM<br/>Read-only audit"]
    REVIEWER --> CONTROL["Deterministic Controller · code<br/>Validate evidence, revisions, price and review"]
    CONTROL --> GOALS
    CONTROL -->|REVISE: queue a correction| QUEUE
    GOALS --> WATCH["Watchdog · code policy<br/>Stalls, deadlines, freshness and recovery"]
    GOALS --> RESULTS["Recommendations, alternatives,<br/>missing evidence and stop reasons"]
    GOALS --> QUEUE[("Persistent task queue<br/>Revisions, leases and execution receipts")]
    WATCH --> QUEUE
    QUEUE -->|Asynchronously claim one short step| POOL
```

[Download PNG](docs/figures/agent-workflow-en.png) · [SVG](docs/figures/agent-workflow-en.svg) · [Mermaid source](docs/figures/agent-workflow-en.mmd)

A goal is persisted state, not a dedicated process. Workers claim short steps from the shared queue. New evidence or changed requirements schedules reassessment; waiting for evidence does not consume a worker or repeatedly call a model. The reviewer has no tools or write authority. The controller applies evidence, revision, price and review checks before accepting a recommendation.

## Open the application locally

Requires Python 3.11 and [uv](https://docs.astral.sh/uv/). This demonstration uses explicitly labelled synthetic model/marketplace data and makes no paid model requests.

```sh
uv sync --locked --project services/api
uv sync --locked --project services/app
export IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline IBB_GOAL_AUTH_MODE=token
export IBB_DEMO_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export IBB_GOAL_USER_TOKENS="{\"demo\":\"$IBB_DEMO_TOKEN\"}"
printf 'Demo access token: %s\n' "$IBB_DEMO_TOKEN"
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/run_goals_fixture.py \
  --root test/output/local-demo --port 18090
```

In a second terminal, from the repository root:

```sh
IBB_GOALS_UI=1 API_URL=http://127.0.0.1:18090 \
GOALS_PUBLIC_API_URL=http://127.0.0.1:18090 PYTHONPATH=services/app/src \
services/app/.venv/bin/streamlit run services/app/src/inspectbeforebuy_app/main.py \
  --server.address 127.0.0.1 --server.port 18590 --server.headless true
```

Open **http://127.0.0.1:18590**, enter the generated token, and create a goal. The API schema is **http://127.0.0.1:18090/docs**. For real eBay/model configuration and Cloud Run URLs, use the [deployment guide](docs/cloud-release.md); the demonstration is not evidence of marketplace recommendation quality.

The full Vision/RAG development stack uses [Docker Compose](compose.yaml); the PostgreSQL goal stack uses [config/compose.goals.yaml](config/compose.goals.yaml). See [setup](docs/setup.md).

## API

| Endpoint | Purpose |
|---|---|
| `POST /v1/input/preview`, `POST /v1/input/commit` | Review an instruction before creating/updating a goal |
| `POST /v1/goals`, `GET /v1/goals/{id}` | Create a goal and read candidates/progress |
| `PUT /v1/goals/{id}/specification` | Edit product and numeric/range conditions |
| `POST /v1/goals/{id}/candidates/{candidate}/feedback` | Prioritize investigation or record rejection |
| `POST /v1/goals/{id}/candidates/{candidate}/evidence` | Add/correct attributable evidence |
| `POST /v1/goals/{id}/comparison` | Compare saved candidate findings |
| `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo` | Provisional Vision prediction for an uploaded image |
| `GET /v1/goals/{id}/working-memory`, `GET /v1/goals/{id}/trace` | Scoped memory and execution audit |

End-user identity comes from server-validated credentials. Event IDs and expected revisions prevent duplicate or stale writes. Cloud Run service identity and end-user authentication are separate. Examples and the Vision request/response contract are in the [deployment guide](docs/cloud-release.md#api).

## Repository and service layout

```text
services/api/       Goal API, shared workers, model/source adapters and redirect service
services/app/       Streamlit purchase workspace and API client
services/vision/    Image-model training, evaluation and serving
services/rag/       Knowledge ingestion and retrieval
contracts/          Typed input/output and evidence contracts
config/             Cloud Build, Compose and example model configuration
scripts/            Training, deployment, verification and data tools
test/               Shared workflow, database and contract tests
artifacts/          Versioned model artifacts and experiment reports
data/               Dataset/index manifests and local development assets
docs/               Architecture, deployment instructions and evaluation evidence
```

## Validation and limitations

Purchase quality uses [the v2 evaluation protocol](docs/purchase-quality-v2.md): full-pool screening recall, investigation precision, purchase recommendation recall/precision, value ranking and requests per successful goal. Known prices remain visible when shipping or totals are unknown. Natural search pools and positive/negative challenge sets are evaluated separately.

[Candidate lifecycle controls](docs/candidate-lifecycle.md) stop investigations for unavailable listings and support explicit buyer-approved exceptions for one listing, with unchanged evidence requirements and shared worker memory.

Run the [shared and service tests](test/README.md), including the [isolated PostgreSQL suite](docs/postgres-tests.md). The [Milestone 3 predeployment report](docs/evidence/predeployment-final-20261106/verification.json) distinguishes local tests, real baseline Vision inference, container builds and uncompleted cloud acceptance. Uploaded originals, credentials and runtime budget databases are not required test fixtures and are not committed.

A model prediction concerns its submitted image; it does not verify the entire device, battery health or unit identity. Missing seller evidence remains unresolved. A listing visit is not a completed purchase. Real-market recommendation Recall/Precision needs independently labelled positive examples; local workflow tests do not establish that quality. See [evaluation scope](docs/system-limitations.md).

## Contributions

| Member | Contributions |
|---|---|
| Zheng Ma | Listing review/evidence UI, RAG chunking and retrieval, shared image preprocessing, container startup and real-photo testing |
| Zhuolun (Jack) Wu | eBay integration, guided workflow and photo inspection, Vision baseline/data preparation, OCR and seller-reply workflow testing |
| Yifan Xu | Buyer profiles and versioned requirements, evidence/conflict assessment, data versioning, recovery verification and evaluation fixtures |
| Yanle Lyu | Project setup, RAG/container integration and Vision testing; goal-agent orchestration, scoped memory, purchase workspace, model/API integration and cloud-readiness verification |
| Yuan Zhang | Streamlit routing/pages, frontend–backend connection, safe resubmission, assessment presentation and local API integration testing |

## Presentation and submission evidence

The 15-minute presentation should cover the user workflow, Vision training lineage, agent architecture, deployment/API, monitoring, evaluation and tradeoffs. Every member should be able to explain each component.

The final `milestone3` submission must include the tracked training-run screenshot, successful serverless training/pipeline records, deployed model/API response screenshot, tested service URLs, image digests, log access instructions and the full submitted commit hash. [MS2 report](docs/InspectBeforeBuy_MS2.md) and [MS2 video](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing) provide the previous milestone baseline.
