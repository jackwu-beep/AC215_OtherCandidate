# Milestone 5 validation

[Open InspectBeforeBuy](https://ibb-136-81-102-241.sslip.io/) · [GitHub Actions #128](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449) · [Deployment log](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449/job/151269393115)

## Main-to-GKE acceptance

On December 13, a push to `main` at [`4160eb8`](https://github.com/jackwu-beep/AC215_OtherCandidate/commit/4160eb8c1f223c55872a3ec545039616b7d8d4e0) passed CI and deployed to `ibb-ms5` in 12 min 57 s.
The GKE job took 1 min 42 s. It copied the tested image digests to Artifact Registry, applied the workload configuration,
checked service readiness and verified the public HTTPS routes.

| Check | Result | Where to look in run #128 |
| --- | --- | --- |
| API line coverage | 89.54% | Complete API inventory and merged coverage |
| RAG line coverage | 88.85% | rag tests |
| Vision line coverage | 76.51% | vision tests |
| Browser and HTTP tests | 6 of 6 passed | Verified runtime images and full browser flow |
| Vision validation | 98.20% macro F1, 97.30% crack recall, 100% prediction coverage | runtime-vision image |
| Deployment | Passed | Publish tested revision to GKE |

### Vision scaling on GKE

On December 14 we changed the desired replica count in GKE Workloads for `inspectbeforebuy/vision`.
The deployment stayed on revision 5 throughout. The [timestamped observations](evidence/ms5-gke-vision-20261214.json)
include the image digest and Pod names. The [runbook](kubernetes.md#scaling-evidence-and-final-hosted-acceptance) gives the commands to repeat the check.

| UTC | Desired | Ready | Available | Observation |
| --- | ---: | ---: | ---: | --- |
| 19:22:45 | 1 | 1 | 1 | Original Pod running |
| 19:23:27 | 2 | 2 | 1 | New Pod ready, awaiting availability |
| 19:23:51 | 2 | 2 | 2 | Both replicas available |
| 19:24:00 | 1 | 1 | 1 | Original Pod retained |
| 19:24:09 | 1 | 1 | 1 | Restored state confirmed |

## Hosted walkthrough

Open **Prepared examples**, choose **iPhone 15 Pro** and set the battery threshold to **90%**.
The example pairs December 13 eBay listings and prices with simulated battery evidence and messages.

1. **Compare all 3** recommends A at $549.95. C costs $479 and has 87% battery health.
2. Open **Evidence & messages** on B. The 96% screenshot belongs to another phone, so B's battery health is unknown.
3. Turn on **Add a current battery screenshot for phone B** and reopen the comparison.
   B now meets the threshold at 92% and costs $499.95, saving $50 over A.

![Hosted listing board, comparison, evidence conversation and updated recommendation](evidence/ms5-hosted-20261214.svg)

## Backend coverage contract

CI measures all Python source files under each service's `src` directory, including unimported modules.
Each backend must independently reach 70% line coverage. Six isolated PostgreSQL shards run the API tests.
The merge checks the revision and test inventory of every shard before combining coverage.

| Backend | Configuration | Archive name |
| --- | --- | --- |
| API and agent/worker/redirect | `.coveragerc` | `api-test-reports` |
| Retrieval, corpus and index bootstrap | `config/coverage-rag.ini` | `rag-test-reports` |
| Vision serving, preprocessing, training/evaluation | `config/coverage-vision.ini` | `vision-test-reports` |

## Test reports

Open the [run summary](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/49172261449) and expand the job names in the table above. The summaries list test counts,
explicit skips, coverage and uncovered functions. Run #128 stored a Docker build record in Artifacts.

The [workflow](../.github/workflows/pr-checks.yml) computes `CI_ARCHIVE` for each run. It uploads reports when either condition holds.

- The ref is `main` and `IBB_GKE_DEPLOY_ENABLED` differs from `true`.
- `IBB_CI_ARCHIVE_REPORTS=true` and the run has no explicit `deploy_gke=true` input.

Other runs transfer files between jobs through caches scoped to the run, attempt and commit.
[Local reproduction](../test/README.md#continuous-integration) writes JUnit, discovery, coverage and gap reports to `test/output/ci/<suite>/`.

## CI acceptance

Every pull request runs the checks on open, reopen and new commits, regardless of target branch.
A push to `main` tests the merged revision. The `CI passed` job requires lint, image verification,
all service suites, the six API shards, merged coverage and browser/API tests. Only a successful main run can publish automatically.

## Vision retraining and promotion

The `runtime-vision` job trains a candidate on every PR, main push and manual CI run.
The repository versions the dataset manifest, human review and split together.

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
   previously used test set only after selection. The validation set has 59 images. Review new seller-photo failure cases when updating the split.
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
