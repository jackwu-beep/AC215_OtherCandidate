# Cloud deployment and verification

This guide covers the agent application. Vision training/Vertex AI Pipelines are separate course deliverables. Configuration and local tests do not establish a completed cloud deployment.

## Pre-deployment checklist

| Check | Local implementation | Hosted acceptance |
|---|---|---|
| Web sign-in and owner-scoped data | API/UI tests | Two real independent users and TF access |
| eBay opens in a new tab and logs the visit | Public redirect adapter and browser test | Repeat through deployed URLs and IAM |
| Goals continue without an open browser | Durable jobs, leased workers, Tasks/Scheduler adapters | Close browser; observe another step; replace worker |
| State survives instance replacement | PostgreSQL/GCS adapters and database tests | Cloud SQL/GCS permissions, backups and restore |
| Vision boundary and model replacement | Contract, image binding, provenance, IAM and failure tests | [Vision is deployed](vision_deployment.md); goal runtime identity and the complete hosted image flow still need acceptance |
| Language-model replacement | Global/role settings and secret-reference validation | Bounded native contract/quality check for each new provider/model |
| Build and redeployment | Linux/amd64 images, dry-run plan and scheduler update tests | Image digests, live service revisions and smoke check |
| Monitoring | Structured metadata-only application logs | Cloud Logging access and successful/error request screenshots |

The earlier release check, including the actual eBay new-tab browser journey, remains preserved in [release verification](evidence/cloud-release-20261106/verification.json).

Final submission-branch checks are recorded in [Milestone 3 predeployment verification](evidence/predeployment-final-20261106/verification.json). They include actual PostgreSQL/HTTP worker replacement and baseline Vision inference, without claiming execution on Cloud Run.

## Runtime topology

```mermaid
flowchart LR
    B[User browser] --> UI[Public Streamlit sign-in UI]
    UI -->|service identity + user credential| API[Private goal API]
    B -->|new tab, short-lived capability| RED[Public listing redirect]
    RED -->|service identity, only outbound route| API
    RED --> EB[eBay exact listing]
    API --> DB[(Cloud SQL: goals, memory, jobs, receipts)]
    API --> GCS[(Private image objects)]
    S[Cloud Scheduler] -->|OIDC tick| W[Private worker]
    W --> T[Cloud Tasks]
    T -->|OIDC short step| W
    W --> DB
    W --> LLM[Configured planner/reviewer models]
    API -->|optional IAM /predict| V[Vision service]
```

The four application services reuse two images: API/worker/redirect use the API image; UI uses the App image. The redirect has no database credentials or user tokens and exposes only health and listing-open routes. It cannot proxy arbitrary API paths. API and worker remain IAM-protected.

`View on eBay` uses Streamlit's new-tab link behavior. In cloud mode the capability is carried in the URL fragment, then exchanged through POST bodies. It is cleared from browser history before redirecting and is not placed in Cloud Run request URL query logs. The private API checks expiry, canonical listing/variant, and records `OUTBOUND_CLICK` or `OUTBOUND_REPEAT`. Preparing a link, prefetching it or opening it never records a purchase. The original purchase tab stays open.

## Prerequisites

1. Select a GCP project, billing account and deployment region. Use Cloud Shell if the Google Cloud CLI is not installed locally.
2. Enable Run, Cloud Build, Artifact Registry, SQL Admin, Storage, Tasks, Scheduler, Secret Manager, Vertex AI, Logging, IAM and IAM Credentials APIs. The read-only `scripts/goal_cloud_preflight.py` checks inventory/access; it does not enable anything.
3. Create an Artifact Registry Docker repository, Cloud SQL PostgreSQL instance/database, private GCS bucket and regional Tasks queue. Configure SQL backups/PITR and bucket retention.
4. Store the PostgreSQL DSN, distinct end-user tokens and eBay Production application credentials in Secret Manager. The SQL DSN uses `/cloudsql/PROJECT:REGION:INSTANCE` as its socket host. Keep secret values out of files committed to Git.
5. Assign runtime identity scoped database/object/secret access, Tasks enqueue and configured Vertex model permissions. It must be allowed to attach the task-delivery account. The task account invokes the private worker; the UI identity invokes the private API and is also used by the narrow redirect. Preserve Google-managed Scheduler/Tasks service-agent permissions for OIDC delivery.
6. Grant the deployment identity the required resource/deployment permissions. A 403 can indicate a disabled API or a missing permission; it is not evidence that a resource does not exist.

The deployment script assumes those resources exist. It creates/updates Run services, invoker bindings and the Scheduler job only when `--apply` is explicitly supplied. A dry run makes no cloud changes. The team deployment project is `ac215-507917`, with the existing Vision service in `us-east1`. Earlier predeployment reports checked a different project, `ac215-508614`; their resource inventories do not describe the team project. Run a new preflight with the explicit team project and deployment account, and resolve its prerequisites before applying.

Use the deployment identity explicitly for infrastructure preflight, rather than inheriting the model-only ADC service account:

```sh
export IBB_PROJECT=ac215-507917 IBB_REGION=us-east1
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/goal_cloud_preflight.py \
  --project "$IBB_PROJECT" --region "$IBB_REGION" --auth-mode gcloud_user \
  --account "$IBB_DEPLOY_ACCOUNT" --output /tmp/ibb-deployer-preflight.json
```

`--auth-mode adc` instead checks application credentials. `--show-identity` includes the principal and should be saved privately. Reports distinguish `SERVICE_DISABLED` from a denied permission such as `storage.buckets.list`. A deployment account may list infrastructure while a model-only account correctly cannot. Do not give the model account Owner to make inventory pass. API enablement and resource creation remain separate explicit deployment actions.

## Build and deploy

The [GitHub Actions release workflow](github-cloud-run.md) provides automatic builds and releases after one-time WIF authorization and activation. It builds API/UI images with Docker Buildx and deploys immutable digests to Cloud Run. The commands below remain an alternative manual Cloud Build/deployment route; a separately managed VM is not required.

From the repository root, after setting your project, image and resource values:

```sh
gcloud builds submit --project "$IBB_PROJECT" --config config/cloudbuild.goals.yaml \
  --substitutions "_API_IMAGE=$IBB_API_IMAGE,_APP_IMAGE=$IBB_APP_IMAGE"

PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/deploy_purchase_goals.py \
  --project "$IBB_PROJECT" --region "$IBB_REGION" \
  --api-image "$IBB_API_IMAGE" --app-image "$IBB_APP_IMAGE" \
  --sql-instance "$IBB_SQL_INSTANCE" --bucket "$IBB_BUCKET" \
  --database-secret "$IBB_DATABASE_SECRET" --users-secret "$IBB_USERS_SECRET" \
  --runtime-account "$IBB_RUNTIME_ACCOUNT" --ui-account "$IBB_UI_ACCOUNT" \
  --task-account "$IBB_TASK_ACCOUNT" --queue ibb-goals \
  --ebay-client-secret-name "$IBB_EBAY_ID_SECRET" \
  --ebay-key-secret-name "$IBB_EBAY_KEY_SECRET" \
  --model-config config/goals.models.example.json \
  --code-ref "$(git rev-parse HEAD)" --plan-output /tmp/ibb-deployment-plan.json
```

The plan preserves the commands and nonsecret environment configuration. Review it and run the same command with `--apply` and a new plan-output path. An applied deployment requires a full commit hash. Use immutable image digests for an accepted release. Repeating deployment updates an existing Scheduler job; permission failures do not trigger an attempted create.

Scheduler invokes `/internal/tick` each minute. Cloud Tasks invokes `/internal/step`; each step checkpoints before returning. API and UI requests do not hold an ongoing model investigation. `IBB_GOAL_LOCAL_WORKERS=0` is required for this external-worker deployment, not an instruction to disable the queue.

The UI deployment sets a 3,600-second request timeout and session affinity for Streamlit's WebSocket. Cloud Run connections remain bounded and affinity is best effort; verify reconnection after timeout or instance replacement. Goal/evidence state comes from the database, rather than depending on a live browser session. See [Cloud Run WebSocket guidance](https://docs.cloud.google.com/run/docs/triggering/websockets).

Record the resulting `ibb-goals-app`, `ibb-goals-api`, `ibb-goals-worker` and `ibb-goals-redirect` URLs. The UI's `GOALS_PUBLIC_API_URL` is the public redirect URL, not the private API URL. The deployment script wires this automatically. For rollback, redeploy previously accepted image digests and their model/manifest configuration; preserve PostgreSQL state and reconcile unknown provider outcomes instead of retrying blindly.

## Model configuration

`--model-config` accepts supported nonsecret `LLM_*`, `LLM_GOAL_*`, `LLM_PLANNER_*` and `LLM_REVIEWER_*` settings. See [the example](../config/goals.models.example.json). Global defaults can be overridden independently by role. Providers currently supported are Vertex, DeepSeek, OpenAI and OpenAI-compatible JSON chat APIs; a provider/model must support the existing role contracts. This is configuration flexibility, not certification of every model's recommendation quality.

Cloud Vertex authentication uses workload metadata identity. For key-based providers, pass Secret Manager names using `--llm-api-key-secret`, `--goal-api-key-secret`, `--planner-api-key-secret` or `--reviewer-api-key-secret`. Plaintext keys in the model JSON are rejected. Changing provider clears inherited incompatible endpoint/key/auth settings. Deployment validates all three roles without making model calls. After a switch, run a bounded real-provider acceptance before sending user traffic.

`--max-active-goals`, `--user-daily-requests` and `--global-daily-requests` configure admission/daily quotas. Daily-quota pauses persist and automatically resume eligible work when allowance becomes available. Repeated ticks do not duplicate work; unknown outcomes require reconciliation, and paused/closed goals or superseded requirements do not resume. Stale listings are refreshed and filtered before another model call. Per-goal cumulative limits are never refunded or silently expanded. This remains a bounded prototype policy, not unlimited multi-week execution or a complete per-minute limiter; see [evaluation scope](system-limitations.md). The local test runner's one-off total-dollar/request cap is absent from cloud entry points.

## Vision integration

The stable agent endpoint is `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo`. It accepts `data_base64` and `view_type` (`front_screen`, `back`, `other`), validates PNG/JPEG/size, saves the owner-scoped original, and calls the separate Vision service.

The current model-service protocol is `screen-crack-v1`: `POST /predict` accepts those fields plus `image_id`. Its full output schema is `PredictionOutput` in [Vision serving](../services/vision/src/inspectbeforebuy_vision/main.py): submitted image ID/hash, image scope, crack/no-crack/abstain, consistent scores/probabilities, model/dataset/preprocessing versions, weight hashes, threshold and `independent_device_verification=false`.

The [Vision service](vision_deployment.md) is already deployed privately in the team project `ac215-507917` / `us-east1`. November 10 live checks confirm `resnet18-layer4-gray-v1`; the approved example manifest now pins that identity. The November 6 RGB receipt is historical. Add these deployment options when deploying the goal application in the same project:

```sh
--vision-url https://ibb-vision-721196866177.us-east1.run.app --vision-service ibb-vision \
--vision-region us-east1 --vision-timeout-seconds 30 \
--vision-manifest config/goals.vision.example.json
```

The deployment identity must be able to grant the goal runtime account `roles/run.invoker` on `ibb-vision`. A successful call by a project Owner does not establish runtime-account access. For a different deployment project, grant the runtime account access in the Vision project's IAM separately and omit `--vision-service`; the goal script applies that optional binding in its own `--project`.

Use the new model's approved manifest when retraining; do not claim the example's old hashes identify new weights. The API checks the configured full provenance and submitted image binding. Replacing URL/manifest requires no planner change or API image rebuild when the protocol stays compatible. `--vision-audience` handles a distinct IAM audience; `--vision-predict-path` handles a compatible alternative route. Different tasks or output semantics require a new version/adapter. The legacy frozen Vision path retains its original pin.

Missing configuration, unavailable service, identity failure, timeout, invalid output or wrong image/provenance produces 503, without adding a passing observation or changing purchase recommendations. Text/listing workflows continue. This image classifier cannot establish battery capacity or whole-device condition. An actual hosted prediction, matching model artifact and failure demonstration remain required deployment evidence.

## API

The private API exposes `/docs` and `/openapi.json` to authorized callers. The public redirect does not expose them. For Cloud Run API requests, `Authorization` carries a service ID token; `X-IBB-User-Token` carries the user's application credential. Local token mode also accepts the user credential as bearer auth.

```sh
curl "$IBB_API_URL/v1/me" \
  -H "Authorization: Bearer $IBB_API_ID_TOKEN" \
  -H "X-IBB-User-Token: $IBB_USER_TOKEN"

curl -X POST "$IBB_API_URL/v1/goals" \
  -H "Authorization: Bearer $IBB_API_ID_TOKEN" \
  -H "X-IBB-User-Token: $IBB_USER_TOKEN" -H 'Content-Type: application/json' \
  --data '{"event_id":"demo-goal-001","request":"iPhone 15 Pro 256GB with battery health at least 90%","search_query":"iPhone 15 Pro 256GB","category":"phone"}'
```

Goal creation returns 201 with a saved `goal_id`, revision/lifecycle and progress state. It does not wait for all investigation. Poll `GET /v1/goals/{id}` for updated candidates/results. User-friendly instruction preview/commit is the UI default. Feedback/evidence mutations include an event ID and expected revision; stale writes return 409, invalid input 422, and another owner's resource 404.

## Monitoring

Open **Cloud Run → service → Logs**, or use Logs Explorer with:

```text
resource.type="cloud_run_revision"
resource.labels.service_name=("ibb-goals-api" OR "ibb-goals-worker" OR "ibb-goals-redirect")
```

Filter `jsonPayload.event` for `http.completed`, `goal.step_started`, `goal.step_finished`, `goal.step_failed` and `model.completed`. Correlate request/goal/job/model-call IDs, service revision and code reference. Monitor status, latency, failures, token usage and queue progress. Application telemetry omits private request/evidence bodies and credentials. Public redirect capability exchange uses POST bodies so capabilities are not URL query parameters in managed request logs. Limit log access appropriately.

## Teaching staff access

Open the [hosted buyer workspace](https://ibb-goals-app-rkftlu6lmq-ue.a.run.app/) in a browser and enter the dedicated course trial token in **Private access token**. The team can provide the token privately to the assigned TF. The course account passed the hosted authentication check. Its workspace and saved goals are isolated from team trial accounts. The web app calls the private Agent API and the API invokes the private Vision service using Cloud Run service identities.

## Deployed acceptance

The [November 10 hosted acceptance](evidence/ms3-production-20261110/) records the production revision and a successful browser photo prediction.

The zero-model-cost readiness checker validates services, configured storage/models, invalid-user rejection and the narrow redirect surface:

```sh
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/check_goal_deployment.py \
  --api "$IBB_API_URL" --app "$IBB_APP_URL" --redirect "$IBB_REDIRECT_URL" \
  --require-cloud --output /tmp/ibb-hosted-readiness.json
```

Provide the private credentials through `IBB_CHECK_USER_TOKEN` and `IBB_CHECK_API_ID_TOKEN`. Reports never store their values. This checker neither creates goals nor calls a model and does not claim full hosted journey acceptance.

Then verify: create a real goal → see real candidates/photos → investigation advances → missing evidence is shown → add an attributable reply/image → findings update → compare → open the exact eBay variant in a second tab → continue using the original board. Use two distinct users, close the browser during a queued step, replace a worker instance, and inspect saved state/logs. Save the URLs, full commit, image digests, outcome screenshots and accurate model/marketplace call counts. Keep seller sends/purchases outside this acceptance unless explicitly authorized.

References: [Cloud Run service authentication](https://docs.cloud.google.com/run/docs/authenticating/service-to-service), [background execution considerations](https://docs.cloud.google.com/run/docs/tips/general), [Cloud Run deployment from Cloud Build](https://docs.cloud.google.com/build/docs/deploying-builds/deploy-cloud-run), [Streamlit new-tab link behavior](https://docs.streamlit.io/develop/api-reference/widgets/st.link_button).
