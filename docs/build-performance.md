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

The `build` job now builds and tests on one runner:

1. Stage/fingerprint four runtime images and restore exact image archives using
   independent content keys. Cache hits skip Docker builds completely; complete
   image archives have no fallback keys. GitHub's normal cache access/branch
   isolation still applies.
2. Build misses with independent BuildKit layer caches, retaining dependency and
   model layers when source changes. Cache-export failure does not invalidate an
   otherwise successful build.
3. Load images, verify their input labels/platform and non-root packaged imports,
   and save new archives before browser tests.
4. Run the full browser/API journey on those same images with `--no-build`.

Lint, API/PostgreSQL and per-service tests remain required. Locked dependency
downloads, the test backbone and Chromium are cached separately. Browser setup
installs Chromium once. Job summaries and `e2e-test-reports/image-reuse.json`
identify exact-image reuse; step durations distinguish transfers/builds/tests.
Cache quotas and eviction can cause legitimate misses.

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
python3 -m unittest test.test_container_build test.test_vision_deploy -v
```

These checks cover selective invalidation, architecture separation, tampered
weights, project-independent reuse, missing-image failure, registry errors and
locked downloads. For hosted acceptance, warm CI once, edit an Agent module and
confirm that App/Vision/RAG restore exact images, only API builds, and E2E performs
no second build. Record real CI durations; offline checks do not measure speedup.
