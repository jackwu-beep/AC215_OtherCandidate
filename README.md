# InspectBeforeBuy — Milestone 5

A purchase assistant for used electronics. Describe your requirements, review editable conditions,
compare candidates and their evidence, investigate missing facts, and inspect phone-screen photos.

## MS5 review

| Requirement | Implementation and evidence |
|---|---|
| Kubernetes and scaling | [Six-service local Kubernetes demo](docs/ms5-validation.md#local-kubernetes-demo) and [Vision 1 → 2 → 1 log](docs/evidence/ms5-local-20261212/kubernetes.json) |
| PR tests and coverage | [CI workflow](.github/workflows/pr-checks.yml) runs six PostgreSQL shards, service suites and [browser/API tests](test/e2e/test_user_flow.py). Each backend must reach 70%. [Coverage and missing functions](docs/ms5-validation.md#backend-coverage-contract) |
| Automatic retraining | [Training and promotion](scripts/ci_vision.py) runs before the Vision image build on every full CI run. [Reproduction, quality gates and limitations](docs/ms5-validation.md#vision-retraining-and-promotion) |
| Deployment on main | [GKE setup](docs/kubernetes.md#cicd-activation) and [acceptance](docs/ms5-validation.md#main-to-gke-acceptance). Requires an enabled cluster and GitHub configuration. Hosted rollout remains unverified. |

[Local results](docs/evidence/ms5-local-20261212/README.md) cover a private, offline demo.
Use the [Actions run](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/workflows/pr-checks.yml)
for the exact submission SHA to check CI and deployment independently.

## Start locally with one command

Prerequisites: **Docker Desktop/Engine running with Compose v2, Python 3.11, and Make**.
The first launch needs internet access for pinned images, model files and reference documents;
later launches reuse unchanged service images and Docker/model/index caches. No manually prepared `.env`, cloud login,
provider API key or eBay key is required for this local demo.

```sh
make demo
```

The launcher builds/starts the frontend, API with two background workers, PostgreSQL, Vision,
RAG and Qdrant; generates private credentials; checks readiness; and prints the local token.
Enter that token in the UI. Do not commit or screenshot it.

| Interface | Default address |
|---|---|
| Frontend | <http://127.0.0.1:18590> |
| API | <http://127.0.0.1:18090> |
| Generated API contract | <http://127.0.0.1:18090/docs> and `/openapi.json` |

```sh
make demo-status
make demo-stop
make demo
```

Stopping retains the project's goals, original photos, credentials and retrieval index. Generated
configuration stays in ignored `.cache/local/ibb-local/`. For other ports, use
`python3 scripts/run_local.py up --app-port 18591 --api-port 18091`; port `0` requests an
available Docker-assigned port. The launcher resolves the API address before starting the UI.
A port already in use is an error to resolve, not a reason to delete another project's volumes.

**What is real in the local demo:** HTTP APIs, PostgreSQL, upload storage, hash-checked ResNet-18
inference and RAG retrieval. **What is a fixture:** marketplace listings and goal/planner/reviewer
responses. There are no paid model calls or real seller messages. Local acceptance is not evidence
of live eBay/LLM quality, an actual purchase, or fresh independent model accuracy.

[Incremental builds, cache behavior and verification](docs/build-performance.md).

## User walkthrough

1. Sign in with the token printed by `make demo`.
2. Enter **iPhone 13 at most USD 200 before tax** and confirm the editable conditions.
3. Review the candidate groups, missing/contradictory evidence and reference sources.
4. Open **Review investigation** for a candidate. Upload a PNG/JPG/JPEG (up to 4 MiB) under
   **Inspect a phone screen photo**, then choose **Check screen photo**.
5. Review the model finding and source photo. A prediction is a provisional image signal,
   not proof of the whole device's condition or its seller association.
6. Compare candidates, review any prepared price discussion, and record a purchase outcome.
   The app records decisions; it does not submit an order.

[Current local screenshots and walkthrough](docs/evidence/ms4-acceptance-20261201/local-acceptance.md)
include real PNG/JPEG predictions, visible dependency failures and restart persistence. Jack
recorded them against source `777972d`; they are not presented as a new run by this workstream.

## API quick reference

The local Goal API is at <http://127.0.0.1:18090>. `/v1` routes require the user's token;
the running `/docs` and `/openapi.json` expose complete schemas. See the
[design contract](docs/app_design.md#6-api-contract-summary) for request shapes, errors and
the separate Vision/RAG interfaces.

| Endpoint | Purpose |
|---|---|
| `GET /v1/me` | Current owner and enabled capabilities |
| `POST /v1/input/preview` | Review draft purchase conditions |
| `POST /v1/input/commit` | Apply the confirmed instruction |
| `POST /v1/goals` | Create a saved purchase goal |
| `GET /v1/goals` | List the owner's goals |
| `GET /v1/goals/{id}` | Read progress, candidates and recommendations |
| `PUT /v1/goals/{id}` | Revise a goal using an event ID and expected revision |
| `POST /v1/goals/{id}/actions` | Pause, resume or close a goal |
| `POST /v1/goals/{id}/comparison` | Compare selected candidates |
| `GET /v1/goals/{id}/candidates/{candidate}` | Read one investigation |
| `POST /v1/goals/{id}/candidates/{candidate}/evidence` | Record evidence with revision checks |
| `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo` | Inspect a PNG/JPEG and return model/image provenance |
| `GET /v1/goals/{id}/trace` | Read saved jobs and investigation traces |

## Architecture and user flow

| Deliverable | Where to review it |
|---|---|
| Earlier wireframes and current UI flow | [Application design §1](docs/app_design.md#1-user-interface) |
| Solution and technical architecture | [Design §2–3](docs/app_design.md#2-solution-architecture), [super-agent diagram](docs/figures/agent-workflow-en.png) |
| End-to-end data flow | [Design §4](docs/app_design.md#4-data-flow) |
| Runtime sequences, queued work and timeouts | [Design §5](docs/app_design.md#5-runtime-sequences) |
| API methods, shapes and errors | [Design §6](docs/app_design.md#6-api-contract-summary), running `/docs` and `/openapi.json` |
| Frontend/backend/data-science separation | [Design §7](docs/app_design.md#7-code-organization) |
| Containerized one-command app | `make demo`, [launcher](scripts/run_local.py), [local Compose](config/compose.local.yaml) |
| Build, lint and component tests | [GitHub Actions CI](.github/workflows/pr-checks.yml), [workflow runs](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/workflows/pr-checks.yml) |
| Unit/integration/system strategy and manual commands | [Test guide](test/README.md) |
| Earlier MS4 UI/API/model evidence | [Shared submission evidence index](docs/evidence/ms4-acceptance-20261201/README.md) |

## Kubernetes delivery

A low-cost single-node GKE demo profile, an independent leased worker, persistent retrieval,
private service networking, HTTPS routing and CI-gated releases are implemented.
Cloud resource creation requires cost approval and one-time setup; automatic GKE
publishing defaults to disabled. [Implementation, costs, setup and acceptance](docs/kubernetes.md).

## CI and automated tests

Every PR and main/milestone/release push runs Ruff, API/PostgreSQL tests, separate
App/Vision/RAG/Vertex suites, **verification of all four runtime images**, and full
Chromium browser/HTTP E2E. API tests use six isolated runners; coverage merges only
after checking every shard's inventory. Feature pushes with an identical open PR
head delegate to that PR run. **CI passed** requires every required job to succeed.

Content-addressed GHCR images are shared across branches. Each runtime image is reused only when its build inputs match, including the trained Vision checkpoint. Locked API and
browser test environments avoid repeated dependency/browser installation. Trusted
runs publish private CI images; PRs use local artifacts for registry misses. E2E
uses verified images with `--no-build`. The candidate must pass validation and browser tests before deployment. [Build inputs and performance verification](docs/build-performance.md).

Coverage includes **every Python file under each of `services/{api,rag,vision}/src`**, including
modules not imported by tests. Each backend independently requires **70% line coverage**;
frontend and notebook coverage are optional. No source modules are omitted. CI exports
XML, JSON, HTML, Markdown, a source-inventory receipt and a function/module gap list before
enforcing the threshold. Check job summaries for skips and missing functions.
Main, release dispatches and explicitly archived runs also retain downloadable reports.
See [MS5 validation](docs/ms5-validation.md).

```sh
# The same local stack and browser/HTTP acceptance, in its own disposable project:
make e2e

# Service-owned suites in their prepared container environments:
make api-check
make app-check
make vision-check
make rag-unit-check
```

For `make e2e`, install `uv`. On Linux, install Chromium OS dependencies as described in the
[test guide](test/README.md#full-application-acceptance). For reproducing the CI coverage job,
use Python 3.11, the locked test dependencies, Tesseract English OCR and an isolated PostgreSQL
instance; [exact commands](test/README.md#continuous-integration) are provided. Missing dependencies
and opt-in integrations are reported as skips, not silently treated as executed tests.

The local E2E fixtures validate wiring, decisions, ownership, bad inputs, unavailable dependencies
and restart recovery. The separate [evaluation campaign](docs/evaluation-campaign.md) adds frozen
scenario scoring and optional redacted TraceRoot monitoring. Its formal held-out Eval10 campaign
remains gated; a smoke/development run is not a formal success-rate measurement.

## Code navigation

| Location | Responsibility |
|---|---|
| `services/app/` | Streamlit frontend, goal client and views |
| `services/api/` | FastAPI, durable goal state/queue, workers, planners, evidence and deterministic controller |
| `services/vision/` | Image dataset/preprocessing, training/evaluation and checkpoint prediction service |
| `services/rag/` | Document chunks, embeddings, Qdrant retrieval and source scope |
| `contracts/` | Typed shared contracts and generated schemas |
| `config/`, `scripts/`, `tools/` | Runtime/deployment settings, orchestration, CI and locked tooling |
| `test/`, service `tests/` | Shared workflows, component suites and browser acceptance |
| `data/`, `artifacts/` | Dataset manifests and versioned model releases |
| `docs/evidence/` | Dated, scoped verification receipts and sanitized screenshots |

## Earlier milestones and live deployment

The local demo uses the checked-in release. CI trains in a separate directory and leaves that pointer unchanged.

- [MS3 cloud training and W&B](docs/cloud_training.md), [Vertex status](docs/vertex_training.md).
- [Vision API and model release/rollback](docs/prediction_api.md), [selected weights](docs/vision_serving_release.md).
- [Agent cloud deployment, staff access and logs](docs/cloud-release.md), [production release workflow](docs/github-cloud-run.md).
- [MS2 report](docs/InspectBeforeBuy_MS2.md), [data versioning and recovery](docs/data_versioning.md).
- [Evaluation limitations](docs/system-limitations.md).

For submission, use the accepted full commit hash on `main` and its own CI and release receipts.
