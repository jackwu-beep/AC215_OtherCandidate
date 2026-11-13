# Vision API on Cloud Run

How the screen-crack prediction API ([reference](prediction_api.md)) is packaged, deployed, redeployed
and monitored on Cloud Run.

## What gets deployed

| Item | Value |
|---|---|
| Service | `ibb-vision` (Cloud Run, region `us-east1`, the same region as the team artifacts bucket) |
| Image | `REGION-docker.pkg.dev/PROJECT/inspectbeforebuy/vision:MODEL_VERSION` |
| Dockerfile | `services/vision/Dockerfile.cloudrun` |
| Model | Whatever `artifacts/vision/current.json` points to (now `resnet18-layer4-gray-v1`) |
| Resources | 2 vCPU, 2 GiB, concurrency 4, 0–2 instances, 60 s request timeout, startup CPU boost |
| Access | Private by default (IAM `roles/run.invoker`); `--public` makes it unauthenticated |

The local Compose image mounts `data/`, `config/` and `artifacts/` from the laptop. Cloud Run has no
such mounts, so `scripts/deploy_vision.py` stages only the service and selected model
(about 32 MiB for the layer4 release):

```text
Dockerfile                       ← services/vision/Dockerfile.cloudrun
pyproject.toml, uv.lock, .python-version, src/
model/artifacts/vision/current.json
model/artifacts/vision/<active model>/manifest.json, classifier_head.pt
model/artifacts/vision/<active model>/layer4.pt   # layer4 releases only
model/data/manifests/vision_backbone_v1.json
```

Staging refuses to continue if a head/layer4 SHA-256 differs from its manifest or the manifest disagrees
with the backbone lock. During the build the pinned ImageNet backbone (`resnet18-f37072fd.pth`, 46.8 MB)
is downloaded from `download.pytorch.org`, checked against the frozen hash, and the full model is loaded
once, so a bad asset fails the build rather than the first request. No raw data, other experiments,
`.env` files or credentials enter the image.

## One-time GCP setup

Run once per project by someone with Owner or equivalent access:

```bash
PROJECT=ac215-507917
REGION=us-east1
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com logging.googleapis.com --project $PROJECT
gcloud artifacts repositories create inspectbeforebuy --repository-format=docker --location=$REGION --project $PROJECT
```

The deployer needs `roles/run.admin`, `roles/iam.serviceAccountUser`, `roles/cloudbuild.builds.editor`
and `roles/artifactregistry.writer`. The service needs no secrets and no extra runtime permissions.

## Deploy

Dry run (stages the context and prints the commands, changes nothing):

```bash
python3 scripts/deploy_vision.py --project $PROJECT --region $REGION
```

Deploy privately and let the teaching staff and the goal API call it:

```bash
python3 scripts/deploy_vision.py --project $PROJECT --region $REGION --apply \
  --invoker user:TF_EMAIL \
  --invoker serviceAccount:API_RUNTIME_SA@$PROJECT.iam.gserviceaccount.com
```

`--public` deploys with `--allow-unauthenticated` instead. Agree that with the TF first.

The script runs `gcloud builds submit` (build in Cloud Build, push to Artifact Registry),
`gcloud run deploy`, one `add-iam-policy-binding` per `--invoker`, and prints the service URL.

Verify the deployment and keep the output as evidence:

```bash
python3 scripts/check_vision_deployment.py --url "$(gcloud run services describe ibb-vision --region $REGION --project $PROJECT --format='value(status.url)')" --gcloud-token
```

Point the agent at it with `VISION_URL=<service URL>` and `IBB_GOAL_VISION_IAM=1`
(`scripts/deploy_purchase_goals.py --vision-url` sets both).

## Redeploy

| Change | Steps |
|---|---|
| Vision code | Re-run the deploy command. Cloud Run creates a new revision and shifts traffic once it starts |
| New model | Train and evaluate, activate it (`make vision-activate MODEL_ID=…`, which updates `current.json` after the API's provenance checks), then deploy with `--tag <model version>` |
| Roll back | `gcloud run services update-traffic ibb-vision --to-revisions=REVISION=100 --region $REGION`, or redeploy an older image tag |

List revisions with `gcloud run revisions list --service ibb-vision --region $REGION`.

## Monitoring and logs

The service writes one JSON object per line to stdout. Cloud Run sends stdout to Cloud Logging, which
reads `severity` and `message` and indexes the other fields under `jsonPayload`.

| `message` | When | Fields |
|---|---|---|
| `model.loaded` | Each instance start | `model_version` |
| `model.unavailable` | Model files missing or failed hash checks (`/ready` returns 503) | `exception_type` |
| `request.completed` | Every request except successful `/health` and `/ready` probes | `request_id`, `method`, `route`, `http_status`, `duration_ms`; for predictions also `finding`, `reason`, `view_type`, `model_version`, `image_bytes` |
| `request.failed` | Unhandled exception | `request_id`, `route`, `exception_type`, `duration_ms` |

All events carry `service: vision`, `time` and `revision_name`. Severity is `INFO` for success,
`WARNING` for 4xx and `ERROR` for 5xx and startup failures. Image bytes, image IDs and probabilities are
never logged.

Open **Logs Explorer** (console → Logging → Logs Explorer, project `ac215-507917`) and paste a query:

```text
resource.type="cloud_run_revision" AND resource.labels.service_name="ibb-vision"
jsonPayload.message="request.completed"
```

| Question | Query lines to add |
|---|---|
| Errors | `severity>=ERROR` |
| Slow predictions | `jsonPayload.route="/predict" AND jsonPayload.duration_ms>2000` |
| Abstentions and why | `jsonPayload.finding="abstain"` (group by `jsonPayload.reason`) |
| One request | `jsonPayload.request_id="<X-Request-ID value>"` |

From a terminal:

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="ibb-vision" AND severity>=WARNING' \
  --project $PROJECT --limit 20 --format json
```

Cloud Run's **Metrics** tab shows request count, latency percentiles, 4xx/5xx rates, instance count,
CPU and memory without extra setup. Teaching staff need `roles/logging.viewer` (and
`roles/run.viewer` for the Metrics tab) on the project to see these. A
[7-day export of those metrics](evidence/ms3-vision-monitoring-20261110/cloud-run-metrics.json)
(November 4–11) records 54 successful and 21 rejected (4xx) requests, no 5xx responses, and a
median service latency of 48 ms (p95 1.65 s).

Console screenshots of the same week (Cloud Run → `ibb-vision` → Observability → Metrics):
[requests and latency](evidence/ms3-vision-monitoring-20261110/metrics-1-requests-latency.webp),
[instances, CPU and memory](evidence/ms3-vision-monitoring-20261110/metrics-2-instances-cpu-memory.webp),
[startup time and health checks](evidence/ms3-vision-monitoring-20261110/metrics-3-startup-health.png),
[network and concurrency](evidence/ms3-vision-monitoring-20261110/metrics-4-network-concurrency.png).
They show only 2xx and 4xx responses, 0–2 instances (scaling to zero when idle), CPU under 20%,
memory around 25–30% of 2 GiB and container startup of about 20–25 s.

### Alerting

| Resource | Value |
|---|---|
| Log-based metric | `ibb_vision_errors`: counts entries matching `resource.type="cloud_run_revision" AND resource.labels.service_name="ibb-vision" AND severity>=ERROR` |
| Alert policy | `ibb-vision errors`: opens an incident when the 5-minute sum is above 0; closes automatically after 30 minutes without errors. Definition: [`config/monitoring.vision-errors.json`](../config/monitoring.vision-errors.json) |
| Notification | One email channel (a team member). Incidents also appear under **Monitoring → Alerting** |

ERROR entries are 5xx responses, unhandled exceptions (`request.failed`) and model load failures
(`model.unavailable`). To recreate the alert in another project:

```bash
gcloud logging metrics create ibb_vision_errors --project $PROJECT \
  --description="ERROR log entries from the ibb-vision Cloud Run service" \
  --log-filter='resource.type="cloud_run_revision" AND resource.labels.service_name="ibb-vision" AND severity>=ERROR'
gcloud monitoring policies create --project $PROJECT --policy-from-file=config/monitoring.vision-errors.json
```

Then attach a notification channel to the policy in **Monitoring → Alerting**. The service has logged
no ERROR entries since deployment, so the alert has not fired and email delivery is untested; see the
[alerting record](evidence/ms3-vision-monitoring-20261110/alerting.json).

## Current deployment and verification (November 10, 2026)

`ibb-vision-gray-v1-f6c4867` serves `resnet18-layer4-gray-v1` at 100% default traffic
in `us-east1`, matching the repository pointer. The [production receipt](evidence/ms3-production-20261110/final-cloud-version-proof.json)
records the image digest, prediction metadata and private access checks. The
[hosted app](cloud-release.md#teaching-staff-access) gives teaching staff a path
to exercise predictions through the Agent API.

A separate owner-side check passed all 13 live tests. [Response, screenshot,
service state and correlated logs](evidence/ms3-vertex-20261110/README.md) preserve
that verification. New cloud training did not promote or deploy this revision.
Direct invocation of the private Vision endpoint requires Google Cloud IAM access;
the hosted course trial account is a separate access path.

## Initial RGB baseline deployment (November 6, 2026)

| Item | Value |
|---|---|
| URL | https://ibb-vision-721196866177.us-east1.run.app (alias https://ibb-vision-rkftlu6lmq-ue.a.run.app) |
| Revision | `ibb-vision-00001-hmf`, 100% of traffic |
| Image | `us-east1-docker.pkg.dev/ac215-507917/inspectbeforebuy/vision:resnet18-head-v2`, digest `sha256:21d9ed75aeb5c05224659a64606c00d43b5aafa5d4cb5aed790c9bbff2518351` |
| Cloud Build | `df6b2f98-39d3-4ddc-85dc-1230304bfc24`, SUCCESS in 2 min 39 s |
| Access | Private: unauthenticated requests get `403`; no `allUsers` binding. Project Owners can call it; add others with `--invoker` |

Evidence in [docs/evidence/ms3-vision-cloudrun-20261106/](evidence/ms3-vision-cloudrun-20261106/):
`deployment.json` (configuration and access), `deployed-check.json` (13/13 live contract checks) and
`cloud-logging-sample.json` (selected fields of the service's Cloud Logging entries).

Measured from a home connection: an 11 KB photo returns in about 1.7 s end to end. The 2.4 MB demo
photo took about 49 s end to end because of upload speed (about 48 KB/s), while the service logged
1.4 s of processing. The first request after idling also waits for an instance to start (min instances 0).
Predictions match the local model (`screen_intact.jpeg` → `no_crack` 0.996, `screen_cracked.jpg` →
`crack` 0.958).

**Troubleshooting:** the first `gcloud builds submit` right after enabling the Cloud Build API failed with
`PERMISSION_DENIED: The caller does not have permission`. The same command succeeded a few minutes later
without any IAM change; newly enabled APIs take a few minutes to propagate.
