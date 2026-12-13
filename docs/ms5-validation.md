# MS5 coverage and delivery acceptance

## Backend coverage contract

API, RAG and Vision must **each** cover at least 70% of executable source lines.
The whole `services/<service>/src` tree enters its denominator, even for modules
that tests never import. Source omission, missing measurement, an incomplete source
inventory or a configuration threshold below 70% fails the job. A stricter
configured threshold is respected. Frontend and notebook coverage are optional.

| Backend | Configuration | GitHub Actions artifact |
| --- | --- | --- |
| API and agent/worker/redirect | `.coveragerc` | `api-test-reports` |
| Retrieval, corpus and index bootstrap | `config/coverage-rag.ini` | `rag-test-reports` |
| Vision serving, preprocessing, training/evaluation | `config/coverage-vision.ini` | `vision-test-reports` |

Main, explicit GKE dispatches and runs with `IBB_CI_ARCHIVE_REPORTS=true` upload reports.
Other runs use caches unique to the run, attempt and commit for job handoffs. Open
the Actions job summaries to see coverage, explicit skips and function gaps.
[Local commands](../test/README.md#continuous-integration) reproduce the reports under
`test/output/ci/<suite>/`.

Each archived backend report contains XML, JSON, HTML, Markdown, `coverage-verification.json`,
test discovery/JUnit/results and `coverage-gaps.{json,md}`. The gap lists document
uncovered modules and partial or unexecuted functions, with exact source lines.
Function ranges may overlap; these are line-coverage observations, not claims of
complete branch coverage or direct unit tests for every function.

RAG's additional contracts use actual local Qdrant and files with deterministic
model doubles. The ten opt-in pretrained-model tests retain their explicit skip
reasons when `RAG_INTEGRATION` is unset. Full-stack E2E separately exercises actual
RAG and Vision inference. These two forms of evidence must not be conflated.

## CI acceptance

Every pull request runs the complete required checks. API tests execute in six
isolated PostgreSQL shards; each source/test inventory and tested revision must
match before coverage is combined. The `CI passed` aggregate requires successful
image verification, lint, every API shard, merged API coverage, all service suites
and full Chromium/HTTP E2E. Uploading a report never converts failed tests into a
passing result.

For a final accepted revision, record its exact Git SHA, Actions URL, required
job outcomes, backend coverage receipts and explicit skips. Historical green runs
only establish the revisions they actually tested.

## Main-to-GKE acceptance

The existing [GKE delivery workflow](../.github/workflows/pr-checks.yml) waits for
`CI passed`, then copies the tested immutable images without rebuilding them.
`scripts/k8s_deploy.py` checks source/image lineage, server-validates the complete
bundle, waits for every workload, runs private service/database checks and verifies
the public HTTPS frontend and redirect. Failures are recorded and restore a prior
accepted bundle when one exists. Release receipts include the source revision,
image digests, cluster checks and public URL; these remain downloadable as the
GKE workflow artifact.

Initial cloud setup and `IBB_GKE_DEPLOY_ENABLED=true` require approval of the
new resource costs. Until the cluster/identity/configuration exist and an actual
main push produces a successful GKE release receipt, main-to-GKE deployment is
**pending**. A skipped deployment job and a locally rendered manifest do not prove
cloud deployment or public application availability.

After the approved environment is prepared:

1. Require passing PR checks, then merge the accepted `milestone5` revision into `main`.
2. Verify the main-push CI run and its GKE deployment job, not just the PR run.
3. Preserve that run's `release.json`, image lineage and public HTTPS checks.
4. Exercise the public login and application journey; record worker state and
   any separately approved live-model calls. Read-only smoke checks do not prove
   an end-to-end live-agent journey.

See [Kubernetes setup and acceptance](kubernetes.md) for initial configuration,
manual scaling evidence and the course deployment cost model.

## Vision retraining and promotion

Every full push, pull request and manual CI run executes the following steps in
the `runtime-vision` matrix job, even if the previous image is cached. This costs
CPU time on unrelated changes but prevents a later application release from
silently reverting to the static demo checkpoint. A duplicate feature push can
delegate to the identical PR run. Private uploads and changes only in GCS never
enter training. A reviewed data update is a Git change.

1. Install the [pinned public archive](../data/manifests/vision_source_v1.json).
   Verify its size and hashes, then verify the raw inventory, review and config
   hashes against the frozen split. Recreate deduplication and group assignment
   and compare every retained row. The current split has 274 train, 59 validation
   and 58 test images. For a new dataset update the source, raw inventory and
   human review together. Set a fresh split path in `config/vision_v1.json`,
   generate it with `make vision-prepare`, review and commit those inputs.
   Unreviewed or inconsistent changes block the image build.
2. [Train](../scripts/ci_vision.py) with the locked Vision environment on CPU.
   The shared transform applies EXIF orientation, grayscale, RGB letterboxing
   at 224 pixels and ImageNet normalization directly to the original bytes.
   Use the MS2 head only for its original split. A changed split gets a seeded
   fresh head to avoid leaking earlier training rows into evaluation. Fine-tune
   ResNet-18 layer4 and the head with class-weighted AdamW, seed 42, batch 32,
   learning rates 0.00001 and 0.0001, weight decay 0.0001 and 160 updates.
   Earlier layers and BatchNorm stay frozen.
3. Select the earliest best validation macro F1 over ten rounds. Select the
   confidence threshold by validation macro F1 with coverage breaking ties.
   Require **macro F1 ≥ 0.95**, **crack recall ≥ 0.95** and **coverage ≥ 0.95**.
   These project floors balance both classes, limit missed cracks and prevent
   an apparent gain through excessive abstention. Abstentions count as errors.
   Missing or invalid scores fail the build. Reload both saved weights with
   the serving loader and require identical validation metrics. Report the
   previously used test set only after selection. These small-sample floors
   do not establish generalization to seller photos or superiority to the
   incumbent on every release.
4. Save input hashes, Git revision, scores, model identity and file hashes in
   `ci-image-runtime-vision/candidate/release.json` alongside the checkpoints,
   epoch history and evaluation. The build and deployment jobs recheck the
   receipt and image input key. The API receives the same expected identity
   via `IBB_GOAL_VISION_MANIFEST_JSON`. E2E tests the actual candidate.
   PRs never deploy. Enabled GKE releases mirror the tested digest and check
   the loaded version on `/ready`. Failed validation stops before publishing.
   A failed rollout restores the previous accepted bundle when available.

Reproduce from the repository root using Python 3.11 and uv. Choose an unused
output directory. The ordinary local serving pointer remains unchanged.

```sh
uv sync --project services/vision --locked --no-dev
services/vision/.venv/bin/python scripts/vision_data.py install
export IBB_CI_VISION_BUNDLE=.cache/ms5-candidate
services/vision/.venv/bin/python scripts/ci_vision.py train "$IBB_CI_VISION_BUNDLE"
python3 scripts/ci_vision.py verify "$IBB_CI_VISION_BUNDLE"
make e2e
```

## Local Kubernetes demo

Use the same shell after training. Prerequisites include Docker with platform
export support, kind 0.30, kubectl and a free local cluster name. The script
uses only the dedicated kind context, creates fresh temporary credentials, and
refuses to overwrite the demo namespace. It checks cluster DNS, the frontend,
authenticated API, retrieval and Vision identity, then runs the scaling commands
below and records readiness. The demo uses temporary storage, offline marketplace
and language fixtures, and real PostgreSQL, Qdrant, RAG and Vision.

```sh
export KUBECONFIG="$PWD/.cache/ms5-kind-kubeconfig"
kind create cluster --name ibb-ms5-check --kubeconfig "$KUBECONFIG" --wait 120s
python3 scripts/kind_demo.py --output .cache/ms5-kind.json
kubectl --context kind-ibb-ms5-check -n ibb-demo get pods
# Manual repeat of the recorded scale-up and scale-down
kubectl --context kind-ibb-ms5-check -n ibb-demo scale deployment/vision --replicas=2
kubectl --context kind-ibb-ms5-check -n ibb-demo rollout status deployment/vision
kubectl --context kind-ibb-ms5-check -n ibb-demo scale deployment/vision --replicas=1
kubectl --context kind-ibb-ms5-check -n ibb-demo rollout status deployment/vision
# Only after the demo, delete this disposable cluster and its demo data
kind delete cluster --name ibb-ms5-check
unset IBB_CI_VISION_BUNDLE KUBECONFIG
```

[Recorded local checks](evidence/ms5-local-20261212/README.md) are separate from
the [hosted GKE checks](kubernetes.md#scaling-evidence-and-final-hosted-acceptance).
