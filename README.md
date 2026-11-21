# InspectBeforeBuy — Milestone 3

A purchase assistant for used electronics: describe requirements, discover real eBay listings, investigate missing evidence, compare candidates, and inspect phone-screen photos.

## Start the evaluation here

1. Open the [hosted buyer workspace](https://ibb-goals-app-rkftlu6lmq-ue.a.run.app/) and enter the course trial token supplied privately by the team. [Staff access instructions](docs/cloud-release.md#teaching-staff-access).
2. Open the [slides](https://docs.google.com/presentation/d/1gMrO7kipXqFFFwoJbH6QsaDcZWFR9jF1Tav3acmZz40/edit?usp=drivesdk) or [submitted PDF](docs/presentation/InspectBeforeBuy-Milestone-3.pdf).
3. Follow the checklist below. Screenshots and receipts are dated evidence; authenticated cloud consoles require team/staff permissions.

The **Vision model endpoint remains private**. The public UI authenticates the user, invokes the private Agent API with its service identity, and the API invokes private Vision. Staff can test predictions through the course workspace; direct Vision calls additionally require Google Cloud `roles/run.invoker`. GitHub collaborator access does not grant cloud access.

## MS3 deliverable checklist

| Requirement | Code / reproduction instructions | Evidence for evaluation |
|---|---|---|
| Experiment tracking | [W&B integration](services/vision/src/inspectbeforebuy_vision/wandb_tracking.py), [setup](docs/experiment_tracking.md) | [Live W&B run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-cloudrun-20261110-r2), [training curves](docs/evidence/ms3-cloudrun-workflow-20261110/wandb-training.png), [validation curves](docs/evidence/ms3-cloudrun-workflow-20261110/wandb-validation.png), [remote artifact verification](docs/evidence/ms3-cloudrun-workflow-20261110/wandb-verification.json) |
| Reproducible serverless training | [Cloud Run Jobs + Workflows guide](docs/cloud_training.md), [training image](services/vision/Dockerfile.training), [shared ML stages](services/vision/src/inspectbeforebuy_vision/vertex_workflow.py) | [Successful run and receipts](docs/evidence/ms3-cloudrun-workflow-20261110/README.md): one CPU, 160 updates, ten validation rounds, 56/58 test predictions correct, macro F1 **0.9627** |
| Automated ML workflow | [Orchestrator](scripts/cloud_training.py), [job configuration](config/cloud_training.json): **prepare → train → evaluate** | [Successful graph screenshot](docs/evidence/ms3-cloudrun-workflow-20261110/workflow-succeeded.png), [execution](docs/evidence/ms3-cloudrun-workflow-20261110/workflow-execution.json), [verification of all three jobs and 1,225 file hashes](docs/evidence/ms3-cloudrun-workflow-20261110/verification.json) |
| Cloud Run deployment and staff access | [Agent build/redeploy](docs/cloud-release.md#build-and-deploy), [Vision deploy/redeploy](docs/vision_deployment.md), [CI/CD](docs/github-cloud-run.md) | [Hosted acceptance](docs/evidence/ms3-production-20261110/README.md), [browser prediction screenshot](docs/evidence/ms3-production-20261110/hosted-browser-photo.png), [serving revision/model receipt](docs/evidence/ms3-production-20261110/final-cloud-version-proof.json) |
| Production monitoring | [Agent log queries](docs/cloud-release.md#monitoring), [Vision logs, metrics and alert setup](docs/vision_deployment.md#monitoring-and-logs) | [Correlated API/Vision request logs](docs/evidence/ms3-production-20261110/photo-request.json), [latency/request dashboard](docs/evidence/ms3-vision-monitoring-20261110/metrics-1-requests-latency.webp), [CPU/memory dashboard](docs/evidence/ms3-vision-monitoring-20261110/metrics-2-instances-cpu-memory.webp), [error alert configuration](docs/evidence/ms3-vision-monitoring-20261110/alerting.json) |
| Documented and tested prediction API | [Vision endpoints, schemas, examples and tests](docs/prediction_api.md), [Agent API examples](docs/cloud-release.md#api), [test commands](test/README.md) | [13 live Vision checks](docs/evidence/ms3-cloudrun-workflow-20261110/deployed-check.json), [saved response](docs/evidence/ms3-cloudrun-workflow-20261110/api-response.json), [response screenshot](docs/evidence/ms3-cloudrun-workflow-20261110/api-response.png), [hosted PNG/JPEG upload acceptance](docs/evidence/ms3-photo-upload-20261110/README.md) |

**Vertex status:** [CustomJob/Pipeline code and compiled graph](docs/vertex_training.md) are implemented, but execution was blocked by the project's CPU quota. The completed workflow above is the rubric's **documented equivalent**, not a successful Vertex run; confirm this substitution with the TF given the evaluation email's Vertex wording. A separate [Cloud Build run](docs/vision_cloud_training.md) reproduced the older RGB frozen-head baseline (**53/58**, macro F1 **0.9034**); it is a different training recipe.

## What changed since MS2

- Managed training and evaluation, online W&B tracking, immutable GCS inputs, digest-pinned images, duplicate-run protection and independently verified artifacts.
- Private Cloud Run Vision and Agent services, public purchase UI, PostgreSQL/GCS persistence, Cloud Tasks/Scheduler workers, service authentication, deployment automation, logs, metrics and an error alert.
- Goal planning, candidate investigation and independent review; scoped memory, revision checks, evidence corrections, comparison and marketplace handoff. [Architecture diagram](docs/figures/agent-workflow-en.png), [runtime design](docs/agent-v2.md).
- Controlled grayscale ResNet-18 layer4/head fine-tuning, reviewed dataset expansion and validation-based model selection. [Training comparison](docs/vision_expansion_training.md), [serving release](docs/vision_serving_release.md). Photo upload supports PNG/JPG/JPEG up to 4 MiB in the purchase UI.

## Reproduce training and the ML workflow

Requires Python 3.11, `uv`, `gcloud`, team GCS/Workflows permissions and local Application Default Credentials. Runtime training reads its W&B credential from Secret Manager. [Full setup, build and recovery instructions](docs/cloud_training.md).

```sh
uv sync --project tools/vertex --locked
uv sync --project services/vision --locked --group tracking
gcloud auth application-default login

# Verify the recorded run without starting another training execution.
make cloud-training-verify RUN_ID=ms3-cloudrun-20261110-r2

# Reproduce the saved immutable deployment (billable; use a NEW run ID).
make cloud-training-run RUN_ID=YOUR_UNIQUE_RUN_ID CLOUD_TRAINING_ARGS='--deployment docs/evidence/ms3-cloudrun-workflow-20261110/deployment.json'
make cloud-training-verify RUN_ID=YOUR_UNIQUE_RUN_ID
```

Inputs preserve **391 images** and grouped **274/59/58** train/validation/test membership. Training updates layer4 and the classifier while freezing the earlier trunk and BatchNorm. Validation selects the checkpoint/threshold; a separate stage evaluates the locked checkpoint. The run reproduces an already-used test set, rather than establishing independent seller-photo generalization.

The approved serving model is **`resnet18-layer4-gray-v1`**, from the earlier validation-selected release. The new cloud reproduction is an **unactivated experiment**. Training never changes the [active pointer](artifacts/vision/current.json) or Cloud Run traffic. [Weights, provenance, activation and rollback](docs/vision_serving_release.md).

## Deploy, call and monitor

Project: `ac215-507917` · Region: `us-east1`. Local Compose builds images from service Dockerfiles; cloud builds publish them to Artifact Registry and Cloud Run deploys those images as revisions. [Agent build configuration](config/cloudbuild.goals.yaml), [deployment configuration](config/goals.cloud.json), [Vision packaging](scripts/deploy_vision.py).

```sh
# Preview Vision deployment commands; omit --apply for a dry run.
python3 scripts/deploy_vision.py --project ac215-507917 --region us-east1
# Apply a reviewed private deployment using the invoker settings in the guide.
python3 scripts/deploy_vision.py --project ac215-507917 --region us-east1 --apply

# Authenticated live prediction/contract checks; requires Vision invoker access.
python3 scripts/check_vision_deployment.py \
  --url https://ibb-vision-rkftlu6lmq-ue.a.run.app --gcloud-token

# Read model-service logs.
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="ibb-vision"' \
  --project ac215-507917 --limit 10 --format json
```

The Vision API provides `GET /health`, `GET /ready`, and `POST /predict`; `/docs` exposes OpenAPI. A request includes `data_base64`, `view_type` and optional `image_id`. Responses include `finding` (`crack`, `no_crack`, `abstain`), scores, image hash and model provenance. [Complete curl request and response examples](docs/prediction_api.md#examples).

The Agent exposes goal creation/revision, evidence intake, comparison and `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo`. Service IAM and end-user tokens are separate. Share the dedicated course trial token privately; never put credentials in the repository or slides. [Access and API instructions](docs/cloud-release.md#teaching-staff-access).

| Agent endpoint | Purpose |
|---|---|
| `GET /v1/me` | Current owner, configured models and capabilities |
| `POST /v1/input/analyze` | Parse the proposed search conditions |
| `POST /v1/input/preview` | Review an instruction before applying it |
| `POST /v1/input/commit` | Apply the confirmed instruction |
| `POST /v1/goals` | Create a saved purchase goal |
| `GET /v1/goals` | List the current owner's goals |
| `GET /v1/goals/{id}` | Read progress, candidates and recommendations |
| `PUT /v1/goals/{id}` | Revise a goal with an event ID and expected revision |
| `POST /v1/goals/{id}/actions` | Pause, resume or close a goal |
| `POST /v1/goals/{id}/comparison` | Compare selected candidates |
| `GET /v1/goals/{id}/candidates/{candidate}` | Read an investigation |
| `POST /v1/goals/{id}/candidates/{candidate}/evidence` | Save supplied evidence |
| `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo` | Inspect a PNG/JPEG screen image |
| `GET /v1/goals/{id}/trace` | Read the saved execution trace |

Request and response schemas are available in the authenticated `/docs` and
`/openapi.json`. The local API address and test commands are below.

## Local demo, tests and repository navigation

For the MS4 requirement "A user-facing app that integrates all components, running
locally with a single command", use the [local app walkthrough](docs/local-app.md).
It contains the launch command, a UI acceptance checklist, component connections,
sample photos, troubleshooting and the scope of the local demo.

[CI](.github/workflows/pr-checks.yml) builds all four service images, runs Python
lint and the existing API/App/Vision/RAG/Vertex suites, and requires at least 50%
line coverage across all API source files. It also starts the complete local stack
and runs Chromium user journeys against real Vision and RAG services. [Scope, reports and local commands](test/README.md#continuous-integration).

With Docker Desktop (or Docker Engine with Compose v2), Python 3.11 and Make,
start the complete local application from the repository root:

```sh
make demo
```

This builds and starts the purchase UI, API/workers, PostgreSQL, Vision, RAG and
Qdrant. The first launch downloads pinned public dependencies and model weights,
checks their hashes and creates the retrieval index. No `.env`, provider keys or
cloud login are needed. The terminal prints the UI address and a generated private
access token. Default addresses are **http://127.0.0.1:18590** and
**http://127.0.0.1:18090/docs**; enter the token in the UI.

Try **iPhone 13 at most USD 200 before tax**, confirm the instruction, open a
candidate under **Meets conditions**, then upload a PNG/JPG/JPEG under
**Inspect a phone screen photo**. Listings and planning responses are fixed local
fixtures; the frozen Vision model, reference retrieval, database and original-photo
storage run as real services. The UI labels this local demo. Real-market/cloud
configuration is documented in the [deployment guide](docs/cloud-release.md).

```sh
make demo-doctor
make demo-status
make demo-logs
make demo-stop
make demo
```

Stopping retains goals, photos, credentials and the retrieval index in this Docker
project's volumes. Repeating `make demo` reuses them. Generated configuration stays
in ignored `.cache/local/ibb-local/` with private file permissions. To choose other
ports, use `python3 scripts/run_local.py up --app-port 18591 --api-port 18091`;
port `0` asks Docker to choose an available port. Startup reports port conflicts and
waits for the database, models and retrieval index before opening the UI.

Run the same full stack and Chromium acceptance in an isolated project:

```sh
make e2e
```

This requires `uv`, installs the locked browser dependencies, starts the application,
runs browser and HTTP checks, then removes only its own test containers and volumes.
On Linux, first install browser OS libraries with
`uv run --project tools/e2e --locked python -m playwright install --with-deps chromium`.
[Acceptance cases and artifacts](test/README.md#full-application-acceptance).

Run `make api-check`, `make app-check`, `make rag-unit-check`, and `make vision-check` in the prepared Docker environments. [Test prerequisites and integration commands](test/README.md) identify real PostgreSQL, dataset/weight and opt-in RAG requirements; a skipped integration is not a pass. Targeted cloud tests live in [workflow tests](test/test_cloud_training.py), [pipeline tests](test/test_vertex_pipeline.py) and [input-integrity tests](services/vision/tests/test_vertex_workflow.py).

| Location | Responsibility |
|---|---|
| `services/api/`, `services/app/` | Goal API, worker/controller, source/model adapters; Streamlit UI |
| `services/vision/`, `services/rag/` | Training/serving; document chunking, embeddings and Qdrant retrieval |
| `contracts/`, `config/`, `scripts/` | Typed contracts, deployment/pipeline configuration and execution tools |
| `data/`, `artifacts/`, `docs/evidence/` | Dataset manifests, model releases and dated evidence; [DVC/recovery guide](docs/data_versioning.md) |

A screen prediction concerns one submitted image, not the phone's overall condition, battery health or offered-unit identity. Missing evidence stays unresolved; visiting a listing is not a purchase. [Evaluation boundaries](docs/system-limitations.md), [next evaluation work](docs/purchase-quality-v2.md).

## Contributions and submission

| Member | Implementation areas |
|---|---|
| Zhuolun (Jack) Wu | eBay import, guided inspection/OCR, Vision baseline, reproducible cloud training/workflow tooling and evidence, UI styling |
| Yanle Lyu | Goal-agent orchestration, scoped memory, purchase workspace, model/API integration and hosted deployment acceptance |
| Zheng Ma | Listing/evidence UI, RAG chunking/retrieval, shared image preprocessing, container and real-photo verification |
| Yifan Xu | Buyer profiles, versioned requirements, evidence/conflict assessment, data versioning and recovery/evaluation fixtures |
| Yuan Zhang | UI routing/integration, Vision Cloud Run deployment, prediction API documentation/tests, monitoring and alerting |

