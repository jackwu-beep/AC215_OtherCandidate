# Incremental container builds

Local startup, CI and production releases share staged API/App inputs. Vision and
RAG CI images are the self-contained images used by the browser test, replacing
the previous import-only build followed by another full runtime build.

## Image identity

`scripts/container_build.py` hashes staged files, permissions, target platform,
build flags and build-schema version. Uncommitted local edits participate;
commit IDs, Compose project names and timestamps do not.

| Change | Images invalidated |
| --- | --- |
| API/Agent source | API (also used by worker/redirect) |
| App source, Streamlit configuration | App |
| Vision source, dependency lock, Dockerfile or active checkpoint | Vision |
| RAG source, dependency/model lock, policy or corpus seed | RAG |
| Shared contracts or API-packaged configuration | API |
| Documentation, tests or a new E2E project name | None |
| Target architecture | All selected images |

An unchanged image can still need a build after cache eviction or on a new
machine. The first run after this change populates the new caches. Tests still
run when their images are reused.

## Local startup

```sh
python3 scripts/run_local.py up
python3 scripts/run_local.py up --no-build
```

The first command builds only missing/mismatched images. The second requires
matching prebuilt images and fails instead of building implicitly. Independent
Compose projects reuse images while keeping credentials, ports and volumes
separate. E2E cleanup removes its own containers/volumes and preserves images.
The project's state directory contains `images.json` and `build-report.json`,
including reuse decisions and elapsed selection/build time. Generated contexts
and reports remain in the ignored `.cache/` directory.

`scripts/build_native.py` remains a deliberate full native-image validation
entry point. Everyday incremental startup uses `run_local.py`.

## GitHub Actions

The `api-image` job prepares the locked API test environment. Independently,
the `images` matrix prepares four runtime images and the browser environment in
parallel. API shards depend only on `api-image`, so a browser/runtime image failure
does not suppress API/PostgreSQL testing or delay its start. Image tags encode exact input keys in GHCR; consumers pull immutable
digests and verify the expected input label and platform. Milestone branches share
these registry images without GitHub's branch-scoped archive cache restriction.
An Agent-only edit changes the API runtime key; it does not change the other
runtime keys or either test environment key.

The API test environment contains the locked API/App/reporting dependencies,
Tesseract and Docker CLI. The browser environment contains the locked E2E
packages, matching Chromium headless shell and its system libraries. The browser recipe
installs Node's `libatomic1` runtime before invoking Playwright, then launches
Chromium and evaluates JavaScript as the CI user before publishing the image. Source and tests are mounted
from the current checkout, never baked into a reusable test environment. Dependency
or recipe changes invalidate that environment's key. Routine runs do not repeat
apt, pip, uv sync or Chromium installation in these two test jobs.

Trusted push/manual runs publish repository-linked packages using `GITHUB_TOKEN`
(`packages: write`). Keep their visibility private and grant this repository access
if an existing package belongs to another repository. PR builds never publish;
an image absent from the registry is built locally and transferred as a temporary
artifact. Normal registry hits transfer only a small receipt between jobs, with
Docker pulling reusable layers directly. Permission/network failures stop the run;
they are not treated as missing images.

API tests run in six independently isolated runners with their own PostgreSQL
services. Deterministic module assignments cover the complete original inventory;
no test selection depends on changed files. Static test counts balance the initial
assignments. Each module and shard records real elapsed seconds for subsequent
balancing. The aggregate requires matching checkout revisions, complete inventories,
successful test results and six valid coverage databases. It merges coverage before
the existing all-source API coverage gate. Missing, corrupt or empty shard coverage
fails. Aggregation runs for executed shard jobs (including failed tests), but
not when their environment prevented them from starting. Coverage publication
requires a successful merge. The final gate still fails on every missing, skipped
or failed required job. JUnit, explicit skips and failure reports remain available.

All service suites, all four packaged imports and the full browser/API journey
remain required. The browser uses the verified runtime images with `--no-build`
and the preinstalled browser. `api-test-reports/shards.md` reports measured shard
times; `e2e-test-reports/image-reuse.json` records digest references, cache hits and
pull/load time. API module timings are in `api-test-reports/module-timings.json`.

Every PR, main/milestone/release push and manual run executes the complete pipeline.
A feature push can delegate to an existing open PR only when its head SHA is
identical; a failed PR lookup runs full CI. Negotiation acceptance repeats four
times for PRs, protected branches and manual runs, once for other feature pushes.
Cancelled older runs do not consume the newer run's artifacts.

The first run builds new environments and warms registry caches. A warm-run target
of 3–7 minutes is an acceptance goal, not a measured result. Runner queues, slow
shards, source changes, registry transfers and cache eviction can extend it. Compare
two hosted runs with unchanged locks, then change only an Agent module and verify
that App/Vision/RAG are exact hits. Offline tests do not establish hosted duration.

## Model layers

`download_model_assets.py` fetches only locked files and verifies full SHA-256
hashes before publishing them. Corrupt downloads fail and remove partial files.
Vision/RAG copy download locks before application source, keeping model download
layers reusable across application edits. Vision still reconstructs and verifies
the complete checkpoint; RAG still verifies its frozen model lock.

## Production

`cloud-run.yml` resolves `goals-api:build-INPUT_KEY` and
`goals-app:build-INPUT_KEY` from the existing Artifact Registry repository. An
existing image is reused by immutable digest. Only explicit `NOT_FOUND` is a
cache miss; permission, authentication and network failures stop the release.
New builds have content and commit tags. Release receipts retain image digests
and the release commit. Kubernetes and training behavior are unchanged.

## Verification

```sh
python3 -m unittest test.test_ci_contract test.test_ci_optimization test.test_ci_reporting test.test_container_build test.test_vision_deploy -v
```

These checks cover selective invalidation, architecture separation, tampered
weights, project-independent reuse, missing-image failure, registry errors and
locked downloads. For hosted acceptance, warm CI once, edit an Agent module and
confirm that App/Vision/RAG reuse exact images, only API builds, and E2E performs
no second build. Record real CI durations; offline checks do not measure speedup.
