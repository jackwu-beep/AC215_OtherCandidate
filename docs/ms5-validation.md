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

Each artifact contains XML, JSON, HTML, Markdown, `coverage-verification.json`,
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
