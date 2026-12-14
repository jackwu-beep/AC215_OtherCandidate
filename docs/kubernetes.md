# Kubernetes deployment on GKE

[InspectBeforeBuy](https://ibb-136-81-102-241.sslip.io/) runs on the zonal GKE cluster `ibb-ms5` in `us-east1-b`, project `ac215-508614`.
The `inspectbeforebuy` namespace contains the App, API, leased worker, listing redirect, Vision, RAG and Qdrant.
[Deployment log](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449/job/151269393115) · [Hosted checks](ms5-validation.md#main-to-gke-acceptance) · [Scaling log](evidence/ms5-gke-vision-20261214.json)

## What runs where

| Component | Kubernetes resource | State and traffic |
| --- | --- | --- |
| App | Deployment + ClusterIP Service | Public Ingress, Streamlit WebSocket, one replica |
| API | Deployment + ClusterIP Service | Private; application user-token checks remain active |
| Agent worker | Deployment + private health Service | Claims PostgreSQL jobs; own heartbeat and maintenance loop |
| Redirect | Deployment + ClusterIP Service | Public `/outbound` only; exact eBay target validation |
| Vision | Deployment + ClusterIP Service | Verified immutable checkpoint; manual scaling target |
| RAG | Deployment + initialization container | One replica, persistent workspace, Recreate update strategy |
| Qdrant | StatefulSet + headless Service | One replica, 10 GiB persistent volume |
| Database | Existing Cloud SQL PostgreSQL | Shared goals, queues, leases, results and audit records |
| Uploads | Existing GCS bucket | Shared content-addressed original images and evidence |

API, worker and redirect reuse the same API image with different startup commands.
App, Vision and RAG keep their existing runtime images. Manifests are under
`deploy/k8s/base/`; `scripts/k8s_render.py` supplies validated configuration and image
digests. No image is built by the deployment job.

API and worker have a native Cloud SQL Proxy sidecar. It starts before the
application and stops after it, so a draining worker can still checkpoint to the
database. GKE 1.33+ is required. The entry point reads mounted Secret Manager files,
converts the Cloud Run socket DSN to `127.0.0.1:5432`, preserves encoded credentials
and refuses a missing PostgreSQL/GCS configuration. No credential appears in the
rendered manifests. Secret versions are numeric and pinned; rotate a version by
updating the config and rolling API/worker.

`IBB_GOAL_LOCAL_WORKERS=0` and an empty Tasks queue disable embedded API workers and
Cloud Tasks delivery **in GKE only**. The independent worker reuses `run_once`,
120-second leases, 20-second lease renewal, supervision and message polling.
SIGTERM stops new claims and allows up to 210 seconds for the current step to
checkpoint. If it cannot finish, existing lease/recovery rules apply; a Kubernetes
restart alone does not guarantee exactly-once external model execution.

## Local checks: no cloud resources or paid model calls

Use the existing locked tooling environment:

```sh
uv run --project tools/ci --locked python scripts/k8s_render.py \
  --config deploy/k8s/course.example.json --check-only --output .cache/gke-check
uv run --project tools/ci --locked python scripts/gke_setup.py plan \
  --config deploy/k8s/course.example.json --output .cache/gke-setup-plan.json
kubectl kustomize deploy/k8s/base > /tmp/ibb-k8s-base.yaml
```

Check-only output uses fake digests and an example hostname. The deployer rejects
it. The `demo` profile is selected in the course config; the base templates also retain
the earlier `full` profile for explicit opt-in. The renderer preserves previous output directories; select a new path when
repeating a check. Real image receipts must match the tested checkout, contain all
four runtime services and pin Artifact Registry references by SHA-256 digest.

Run `test.test_kubernetes` with the API and locked CI dependencies. These tests
exercise real saved-goal processing with deterministic fixtures, worker draining,
cluster redirect authentication, storage adaptation, manifest boundaries, cost
approval, digest transfers and deployment rollback. See the [server-side checks](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449/job/151269393115) for the hosted release.

## Resource costs: approval before provisioning

The default **demo** profile uses a **single zonal GKE Standard node**:
`e2-standard-2` (2 vCPU, 8 GiB RAM), in `us-east1-b`. Node autoscaling is disabled.
Node upgrades use zero surge nodes and may interrupt service. A 30 GiB standard
boot disk holds images; RAG and Qdrant retain their separate 20 GiB of PVC storage.

The demo profile requests about **0.825 vCPU and 3.47 GiB RAM** at two Vision replicas.
Kubernetes schedules both replicas within the fixed node capacity. Monitor actual Pod memory and
readiness in GKE Workloads. The Recreate strategy keeps resource use low during updates and can
briefly interrupt connections.

Estimated incremental infrastructure cost at published US-region on-demand rates:

| Item | Planning estimate |
| --- | --- |
| One e2-standard-2 VM | About $0.067/hour |
| Global HTTPS forwarding rules | About $0.025/hour for the first five rules |
| Boot/PVC disks, node IP | A few additional cents over a short demonstration |
| GKE management | $0.10/hour before eligible cluster-fee credits |
| All resources retained for roughly 10 hours, then cleaned up | About **$1–2.5** |
| All resources retained for a full day | About **$2.5–5/day** |

These estimates exclude existing SQL/GCS costs, model calls, taxes, excess logs,
registry growth and network usage. Cluster credits may already be used by another
cluster on the billing account. The estimates assume timely resource cleanup;
retaining a load balancer or cluster between short node sessions still costs money.
They are not a spending cap. Merely pausing the Agent worker does not stop VM fees.

References checked December 6, 2026 ET:
[VM pricing](https://cloud.google.com/products/compute/pricing/general-purpose?hl=en),
[GKE pricing](https://cloud.google.com/kubernetes-engine/pricing),
[network and IP pricing](https://cloud.google.com/vpc/network-pricing),
[disk pricing](https://cloud.google.com/compute/disks-image-pricing).

The generated setup plan enumerates resource creation and IAM changes. The
provisioning and scaling commands require explicit `--approve-resource-costs`.
Do not execute them or enable automatic deployment before the user approves costs.
No setup command creates a new SQL database or bucket, buys a domain, or calls a
model. The example config defaults to `worker_paused=true`: workers publish their heartbeat
but do not claim jobs, run maintenance or poll messages. Readiness receipts expose
this paused state. After separate approval of a live-model budget, set
`worker_paused=false`, commit and redeploy before the showcase. This prevents a new
GKE worker from immediately consuming an existing shared database queue during
infrastructure validation. Request-count
limits are not dollar limits. Budget alerts do not stop billing automatically.

## One-time setup after cost approval

The existing Cloud Run federation provider only trusts `cloud-run.yml` on main.
GKE uses a separate `ibb-gke-github` pool/provider and `ibb-gke-deployer` identity,
restricted to this repository's `pr-checks.yml` on main/milestone5. It does not
change the existing Cloud Run trust provider. The GKE deployer receives workload
deployment and repository image-write permissions; runtime Pods use the existing
runtime identity through GKE Workload Identity.

Provisioning first reads metadata for the existing project, database, bucket,
registry, runtime identity and secret versions. Missing/denied resources stop it
before creating the cluster. It requires a public-IP-capable Cloud SQL instance;
a private-IP-only database needs a separately reviewed VPC configuration.

After approval, with an authorized human GCP account:

```sh
uv run --project tools/ci --locked python scripts/gke_setup.py provision \
  --config deploy/k8s/course.example.json --approve-resource-costs \
  --output .cache/gke-provision.json
uv run --project tools/ci --locked python scripts/gke_setup.py resolve-host \
  --config deploy/k8s/course.example.json --output deploy/k8s/course.json
uv run --project tools/ci --locked python scripts/gke_setup.py preflight \
  --config deploy/k8s/course.json --output .cache/gke-preflight.json
```

The public IP is mapped to `ibb-IP-WITH-DASHES.sslip.io`, using the external
[sslip.io/nip.io DNS service](https://nip.io/). This avoids purchasing a domain or
creating a paid Cloud DNS zone. DNS availability and managed-certificate issuance
must be checked on the real endpoint before acceptance. A team-owned hostname can
replace it later. Provisioning reserves the IP; application deployment creates the
HTTPS load balancer and Google-managed certificate. Initial certificate issuance
can take much longer than a normal application rollout. A pending certificate
never counts as successful public acceptance.

`course.json` contains **only nonsecret settings and secret references**; commit
it once the real IP has been reserved. Keep existing Cloud SQL/GCS IAM permissions
on the runtime identity. The CSI add-on reads Secret Manager files with that
identity; mounting a file is not synchronization to a Kubernetes Secret.

Use an updated kubectl and GKE auth plugin. For local operations, explicitly select
the intended cluster; setup/deployment scripts use temporary kubeconfig files and
do not replace the user's default context:

```sh
gcloud --project ac215-508614 container clusters get-credentials ibb-ms5 --zone us-east1-b
```

## CI/CD activation

Production uses the following GitHub Actions variables.

- `GKE_WIF_PROVIDER` selects the workload identity provider.
- `IBB_GKE_CONFIG_JSON` supplies the resolved production configuration. `IBB_GKE_CONFIG` defaults to `deploy/k8s/course.json`.
- `IBB_GKE_DEPLOY_ENABLED=true` enables the GKE release job on main and routes releases away from the legacy Cloud Run workflow.

Every main push runs full CI first. The GKE job has `needs: ci`, retrieves the same
run's runtime receipts, verifies their content keys against the checkout and uses
Skopeo to copy immutable digests to Artifact Registry. It does not rebuild images.
The new GKE node identity can pull those images. Source registry tokens and cloud
access tokens are short-lived, passed through stdin and never embedded in images.

A push to main starts automatic delivery. For a manual release, select main and set `deploy_gke=true`.
The separate milestone5 preview also requires `IBB_MS5_PREVIEW_ENABLED=true`. Releases run one at a time.
The job checks that the tested commit still heads its branch before publication.

Each release performs GKE server-side validation, applies the complete bundle,
waits for all workloads, then runs read-only checks inside the API Pod. Those
checks verify PostgreSQL/GCS configuration, two distinct user identities, invalid
credential rejection, live model configuration and Worker/Vision/RAG readiness.
They make no model or marketplace calls. HTTPS App/redirect checks follow.

After the checks pass, `ibb-release` records the accepted bundle. On failure the deployment job reapplies
the previous accepted configuration and images when available, waits for readiness and rechecks HTTPS.
Database writes and external operations persist across a workload rollback. Read the deploy job log for
each release. [Archived runs](ms5-validation.md#test-reports) also include the generated release files in `gke-release-<SHA>`.

An unchanged image does not force a restart because a Git commit changed. Pod
configuration hashes exclude the commit; actual image/config changes drive updates.

## Scaling evidence and final hosted acceptance

On December 14, Vision scaled from one available replica to two and returned to one on revision 5.
The [GKE observations](evidence/ms5-gke-vision-20261214.json) include the Pod names and timestamps.
To repeat the check with the resolved cluster configuration, run

```sh
uv run --project tools/ci --locked python scripts/k8s_scaling.py \
  --config deploy/k8s/course.json --approve-resource-costs \
  --output docs/evidence/ms5-kubernetes-scaling
```

The script logs readiness and restores the original replica count. To run the same steps manually, use

```sh
kubectl -n inspectbeforebuy scale deployment/vision --replicas=2
kubectl -n inspectbeforebuy rollout status deployment/vision
kubectl -n inspectbeforebuy get pods -l app=vision -o wide
kubectl -n inspectbeforebuy scale deployment/vision --replicas=1
kubectl -n inspectbeforebuy rollout status deployment/vision
```

The [hosted walkthrough](ms5-validation.md#hosted-walkthrough) covers the comparison and evidence dialogs.
RAG and Qdrant each run one replica. RAG uses Recreate so a replacement Pod can mount its read-write-once volume.
Browser sessions may reconnect during a rollout.

## Cleanup and continuing charges

Scaling workloads to zero does not remove the load balancer, disks, reserved IP or
cluster management charges. No automatic teardown is included. Review the accepted
setup/release records and decide when to remove only this GKE environment. Preserve
Cloud SQL, GCS and required evidence. Deleting a namespace can delete PVCs and their
underlying disks, so data retention must be reviewed before cleanup. Release an
unattached static IP when the environment is retired.
