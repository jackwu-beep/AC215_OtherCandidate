# InspectBeforeBuy

[Open the hosted app](https://ibb-136-81-102-241.sslip.io/) · [Walkthrough and screenshots](docs/ms5-validation.md#hosted-walkthrough) · [Release checks](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449)

InspectBeforeBuy helps buyers compare used electronics. Set a budget and requirements, check each seller's evidence,
and see which listing qualifies at the lowest price.

## Try the hosted app

Enter the showcase access code and open **Prepared examples**. Choose **iPhone 15 Pro** with a 90% battery threshold.

1. Select **Compare all 3**. Phone A qualifies at $549.95. Phone B costs $50 less, but its battery health is unknown.
2. Open **Evidence & messages** on Phone B. The seller's 96% screenshot came from a different device.
3. Turn on **Add a current battery screenshot for phone B**. At 92%, Phone B becomes the best match at $499.95.

The example uses saved eBay prices and photos with simulated messages and battery checks.
Choose **New live search** to enter your own purchase request.

## MS5 review

| Check | Result | Evidence |
| --- | --- | --- |
| Delivery | Main commit [`4160eb8`](https://github.com/jackwu-beep/AC215_OtherCandidate/commit/4160eb8c1f223c55872a3ec545039616b7d8d4e0) passed CI and deployed to GKE in 12 min 57 s | [Run #128](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449) · [GKE job](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449/job/151269393115) |
| Scaling | Vision reached two available replicas and returned to one | [GKE log](docs/evidence/ms5-gke-vision-20261214.json) · [Repeat the check](docs/kubernetes.md#scaling-evidence-and-final-hosted-acceptance) |
| Line coverage | API 89.54%, RAG 88.85%, Vision 76.51% against a 70% floor per service | [Results](docs/ms5-validation.md#main-to-gke-acceptance) |
| End-to-end tests | All six browser and HTTP tests passed | [User flow](test/e2e/test_user_flow.py) |
| Automatic retraining | Validation macro F1 98.20%, crack recall 97.30%, prediction coverage 100% | [Training and promotion](docs/ms5-validation.md#vision-retraining-and-promotion) |

## Known Issues & Limitations

- **Search latency.** A new marketplace search can take several minutes. Use the prepared examples for an immediate comparison.
- **External services.** Live search depends on the eBay API and the configured language model. Rate limits or provider outages can delay results. The prepared examples remain available from saved data.
- **Listing freshness.** The demo uses prices saved on December 13. Open **View on eBay** to check availability, shipping and tax.
- **Guest sessions.** Refreshing starts a new guest session. Keep the tab open while reviewing a search.
- **Screen photos.** The crack classifier evaluates visible screen damage. Glare and blurry images can obscure cracks. Request a clear photo of the same phone before relying on the result.
- **Availability.** The course deployment shares a single GKE node. Updates can briefly interrupt a session.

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
Enter that token in the UI and keep it private.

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
If a port is busy, select a free port and restart the launcher.

The local demo runs PostgreSQL, upload storage, ResNet-18 inference and RAG retrieval.
It uses fixed marketplace listings and scripted planner and reviewer responses for repeatable tests.

[Incremental builds, cache behavior and verification](docs/build-performance.md).

## Local walkthrough

1. Sign in with the token printed by `make demo`.
2. Enter **iPhone 13 at most USD 200 before tax** and confirm the editable conditions.
3. Review the candidate groups, missing/contradictory evidence and reference sources.
4. Open **Review investigation** for a candidate. Upload a PNG/JPG/JPEG (up to 4 MiB) under
   **Inspect a phone screen photo**, then choose **Check screen photo**.
5. Review the model finding beside the source photo and confirm it matches the listing.
6. Compare candidates, review any price discussion and record the outcome. Checkout takes place on the marketplace.

[Local screenshots and walkthrough](docs/evidence/ms4-acceptance-20261201/local-acceptance.md) cover PNG and JPEG uploads,
dependency failures and restart persistence at `777972d`.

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

The GKE cluster runs the Streamlit app, API, queue worker, listing redirect, Vision, RAG and Qdrant.
[Deployment and recovery](docs/kubernetes.md) covers networking, storage, release checks and rollback.
[Local Kubernetes demo](docs/ms5-validation.md#local-kubernetes-demo) reproduces the scaling exercise with kind.

## CI and automated tests

[GitHub Actions](.github/workflows/pr-checks.yml) checks every PR on open, reopen and new commits.
Pushes to `main` run the full suite on the merged commit. Six PostgreSQL shards run the API tests in parallel.
CI combines their coverage after verifying each test inventory and revision. The App, Vision, RAG and Vertex suites
run alongside lint and image checks. Chromium and HTTP tests use the same four runtime images that pass to deployment.

The [build cache](docs/build-performance.md) reuses images when inputs match, including the Vision checkpoint.
Each backend measures its full Python source tree. Open the job summaries for results and coverage gaps.
[Report retention](docs/ms5-validation.md#test-reports) describes downloadable reports and local reproduction.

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
instance. The [test guide](test/README.md#continuous-integration) lists dependencies, commands and opt-in integrations.
The [evaluation campaign](docs/evaluation-campaign.md) covers scenario scoring and TraceRoot monitoring.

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
- [Agent cloud deployment, staff access and logs](docs/cloud-release.md), [earlier Cloud Run workflow](docs/github-cloud-run.md).
- [MS2 report](docs/InspectBeforeBuy_MS2.md), [data versioning and recovery](docs/data_versioning.md).
- [Evaluation limitations](docs/system-limitations.md).
