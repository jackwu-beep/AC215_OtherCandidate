# GitHub Actions to Cloud Run

Two workflows separate validation from production publishing:

| Workflow | Trigger | Work performed |
|---|---|---|
| [CI](../.github/workflows/pr-checks.yml) | PRs targeting `main`/`milestone*`; pushes to `main`, `milestone*` and `release/**` | Lint, exact-image reuse or build for four runtime services, API coverage ≥50%, existing service tests and full browser acceptance on those same images; no cloud credentials |
| [Production Deploy](../.github/workflows/cloud-run.yml) | Application/configuration updates pushed to `main` after merging a PR | Reuse API/UI images by content key or publish changed inputs, check candidate revisions and release the four goal services |

See [incremental builds](build-performance.md) for cache keys, model layers, local reuse and acceptance checks.

Develop on a feature branch, open a PR into the active milestone branch, then release the accepted milestone through a PR into `main`. Require the aggregate `CI passed` check before merging; it requires every build, lint, coverage, service-test and browser job to succeed. Enforcing this policy against direct pushes requires repository branch protection configured by an administrator. The production workflow also permits a manual retry of the accepted `main` revision. Vision remains the existing independent service. Documentation-only changes do not trigger a push deployment. Earlier runs retain their historical `Cloud Run Release` name.

Deployment is disabled until the repository variable `IBB_DEPLOY_ENABLED` equals `true`. The workflow uses GitHub OIDC and Workload Identity Federation through `ibb-goals-deployer`; no service-account JSON key or application secrets are stored in GitHub.

## Production and development branches

`main` is the production release branch. Its initial commit is the verified `milestone3` version containing the merged Vision deployment PR. A repository administrator can select **Settings → General → Default branch → main**; creating the branch alone does not change GitHub's default branch.

Develop the current milestone on `milestone3`, then `milestone4` and later milestone branches. Team feature/fix branches can use pull requests into the active milestone branch. When a milestone version is ready to release, open a pull request from that branch into `main` and merge after checks pass. Changes on milestone branches do not deploy to production. Keep the active milestone branch synchronized with any production fixes made on `main`.

At submission, record and preserve the full accepted `milestone3` commit SHA; the assignment requires that branch. Start the next milestone branch from the accepted `main` version. Neither the workflow nor federation authorization needs a new branch binding for each milestone.

The production federation provider is named `github-main-prod`, matching its purpose and authorized branch. If the earlier setup created a provider named `milestone3`, follow the migration steps below.

## One-time setup

Keep the existing Cloud SQL database, runtime bucket, Tasks queue, three runtime identities and four Secret Manager secrets. Their names and nonsecret settings are recorded in [goals.cloud.json](../config/goals.cloud.json). All secret references currently select version `1`.

Upload [setup_github_cloud.py](../scripts/setup_github_cloud.py) to your Cloud Shell home directory, or run it from a checkout containing these changes. It has no Python dependencies beyond the standard library. Run the preview first:

```sh
python3 setup_github_cloud.py
```

Then apply the reviewed setup once with an account authorized to manage the required project resources and IAM bindings:

```sh
python3 setup_github_cloud.py --apply
```

The script verifies project number `721196866177`, enables STS/IAM Credentials, creates the deployer and a federation pool/provider, and grants deployment permissions. The provider accepts only `jackwu-beep/AC215_OtherCandidate`, `refs/heads/main`, and `.github/workflows/cloud-run.yml` in that branch. Repository renames require updating this condition. Existing pools/accounts are reused; other failures stop setup.

The deployer has Cloud Run Admin and Cloud Scheduler Admin for creating services, updating revisions, setting their invoker policies and maintaining the tick job. Artifact Registry Writer is scoped to `inspectbeforebuy`. It can attach the three runtime identities and mint health-check identity tokens only for the UI and task-delivery accounts. It receives no Secret Manager payload access or database password. Runtime identities retain the separate resource permissions configured during infrastructure setup.

In GitHub, open **Settings → Secrets and variables → Actions → Variables → New repository variable**, and add:

| Name | Value |
|---|---|
| `GCP_WIF_PROVIDER` | `projects/721196866177/locations/global/workloadIdentityPools/ibb-github/providers/github-main-prod` |
| `IBB_DEPLOY_ENABLED` | `true` |

Allow a few minutes for IAM propagation. Merge the tested workflow changes to `main` after authorization and activation to start the first release. View progress under **Actions → Production Deploy**. Later qualifying merges repeat the process automatically. `workflow_dispatch` additionally supports manual runs when the workflow definition is present on the repository's default branch. Once `main` is the default and contains the workflow, **Actions → Production Deploy → Run workflow** is available; select `main`. Automatic `main` push runs work independently of that button. The production workflow keeps the `cloud-run.yml` filename, so existing federation workflow restrictions continue to match.

## Migrate the earlier provider name

Google Cloud provider IDs cannot be renamed. Run the updated setup script to create `github-main-prod` in the existing `ibb-github` pool. The repository, `main` branch and workflow restrictions stay the same, and the existing deployer/pool IAM binding applies to the new provider. The script leaves the earlier provider in place.

Edit the repository variable `GCP_WIF_PROVIDER` to the new full resource path shown above, then start a fresh **Production Deploy** run on `main`. Changing a variable does not trigger a run by itself. Wait for the release's cloud authentication to succeed before disabling the earlier provider:

```sh
gcloud iam workload-identity-pools providers update-oidc milestone3 \
  --project=ac215-507917 \
  --location=global \
  --workload-identity-pool=ibb-github \
  --disabled
```

The earlier provider can be re-enabled with the same command using `--no-disabled` if a migration needs to be reversed. No database, bucket, queue, runtime identity or application secret is recreated.

## Release behavior

1. Before merging, pass **CI** using locked service environments, isolated PostgreSQL and the complete local application/browser suite. PR runs have no cloud deployment job. After `main` is updated, the production workflow must wait for successful main-push CI and its required aggregate for that exact SHA, before requesting cloud credentials. PR results, another revision, missing/skipped aggregates and failed runs cannot authorize deployment. Manual releases enforce the same check. The linked `ci.json` receipt is included with the release artifact. See [test scope and artifacts](../test/README.md#continuous-integration).
2. Resolve Linux/amd64 API/UI images by their independent input-content tags. Reuse existing immutable digests, or build missing inputs with Docker Buildx and publish content/commit tags. Build caches are separate for API and UI.
3. Refresh cloud authentication and skip publishing a push superseded by a newer `main` commit.
4. Record existing serving revisions. For existing services, deploy tagged candidate revisions with no production traffic. New services receive their first serving revision because there is no previous version.
5. Check the tagged API's PostgreSQL/GCS readiness, worker health, redirect health and UI health. API/worker requests use service identity tokens and must reject unauthenticated requests. These probes do not call eBay/models or create user goals.
6. Promote the four candidate revisions, then create/update the Scheduler tick job. Concurrent releases are serialized and a new push does not cancel an in-progress release.
7. On a deployment/probe/promotion failure, attempt to restore each existing service's previous traffic allocation. Preserve a report including rollback failures and services with no previous revision.

The report is downloadable from the workflow's **Artifacts** as `cloud-run-release-COMMIT`. It records source SHA, immutable image digests, candidate revision URLs, health checks, previous traffic and rollback outcomes. It contains no secret payloads.

This is not a transaction across services or the database. First-time services have no previous revision to restore. Schema changes and writes are not undone by traffic rollback, and manual workflow cancellation can interrupt cleanup. Keep database changes compatible with the previous release and verify them separately. The first hosted acceptance still needs the real browser/user-isolation, evidence/Vision and closed-browser worker journeys described in [cloud-release.md](cloud-release.md).

## Configuration and future updates

Edit the nonsecret arguments in `config/goals.cloud.json`, then commit and push. API concurrency is `4`, API maximum instances `1`, worker maximum `2`, redirect/UI maximum `1`, and all minimum instances `0`. Admission defaults for this deployment are two active goals per user, twenty model requests per user per day and one hundred globally per day. These are request limits, not a dollar cap. Change them in the same versioned configuration when the team agrees on a different allowance.

Secret payload changes create a new Secret Manager version. Set `secret-version` to the intended numeric version before releasing; the current field selects a common version for all configured secrets, so coordinate version numbers or extend the configuration for independently rotated versions. Updating environment settings creates a new Cloud Run revision. The source image does not need API keys embedded during its build.

The configured DeepSeek Preview endpoint is documented as available through at least November 28, 2026. Verify continued availability or select and test a replacement before relying on it for the full 40–45 day hosting window. Model configuration is in [goals.models.example.json](../config/goals.models.example.json).

For a later manual traffic rollback, use the revision allocations saved in a successful release record:

```sh
gcloud run services update-traffic SERVICE \
  --project=ac215-507917 --region=us-east1 \
  --to-revisions=PREVIOUS_REVISION=100
```

Repeat for the affected services with compatible images/configuration. Keep the database and object bucket. The GitHub deployment workflow is separate from the course's model-training and Vertex AI ML pipeline deliverables.
