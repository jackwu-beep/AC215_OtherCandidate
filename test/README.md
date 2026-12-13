# Shared tests and acceptance checks

Purchase-goal startup is documented in the [README](../README.md). Cloud adapter checks and deployed acceptance are described in the [deployment guide](../docs/cloud-release.md).

## Continuous integration

Develop on a feature branch and run focused tests locally. Open one PR into
`milestone5` for integration, then promote the tested milestone to `main` by PR.
[CI](../.github/workflows/pr-checks.yml) checks the proposed merge when either
PR opens, reopens or receives new commits. Ordinary branch pushes do not start
a second run. A push to `main` tests the exact release commit before deployment.
Manual dispatch remains available with deployment off by default. Every required
job must succeed for `CI passed`. Missing, skipped, cancelled or failed jobs fail it.

Independent image jobs prepare four runtime images and two locked test
environments in parallel. API shards wait only for their own environment; a browser
image failure does not suppress API/PostgreSQL tests. Trusted runs publish private content-addressed GHCR images; PRs never
publish and transfer image artifacts on registry misses. Runtime imports and full
browser/API E2E use those exact images with `--no-build`. PRs never deploy services.
See [build inputs and performance verification](../docs/build-performance.md).

- Python lint: Ruff 0.17.5 checks `services/`, `contracts/`, `scripts/` and `test/`.
  The initial rules (`E9`, `F63`, `F7`, `F82`) catch syntax, invalid control flow,
  invalid comparisons and undefined names while retaining the existing formatting.
- API: all root `test_*.py` modules except the two ML pipeline modules, plus
  all recursively discovered `services/api/tests/test_*.py` modules. PostgreSQL is required; the runner exits before testing
  if `IBB_TEST_POSTGRES_URL` is missing. Six disjoint module shards run on separate
  runners/databases. The aggregate verifies all reports and merges six valid coverage
  databases before enforcing coverage. `shards.md` and `module-timings.json` retain
  actual durations; no API test is skipped based on changed paths.
- App: all `services/app/tests/`, including photo-picker runtime regressions.
- Vision: all `services/vision/tests/` plus `test.test_cloud_training`. CI downloads
  the manifest-pinned public dataset and backbone and checks their hashes before
  running real checkpoint, activation/rollback and offline workflow tests.
- RAG: all test modules are discovered, including corpus, real local Qdrant persistence,
  scoped retrieval, ranking, frozen evaluation inputs, HTTP failures and workspace bootstrap.
  Real retrieval/model/index tests remain the opt-in `RAG_INTEGRATION=1` suite below.
- Vertex: `test.test_vertex_pipeline` compiles the graph and tests submission
  fencing with mocked transports, using the separate locked Vertex environment.
- Containers: exact API (with PostgreSQL/IAP), App, RAG and Vision images target
  `linux/amd64`; build missing inputs and verify packaged imports as the non-root user.

CI dependencies are isolated in [tools/ci](../tools/ci/pyproject.toml) and its lock.
Service environments retain their own locks. No provider keys or cloud login are
needed. The runner sets `IBB_ENV_FILE=/dev/null` and `LLM_PROVIDER=offline`.
The original-photo4 test remains an explicit skip when its private fixture is absent;
JUnit and JSON summaries list every skip.

The API coverage denominator is **all Python source under `services/api/src`**,
including unimported modules. API, RAG and Vision each require 70% line coverage. JUnit, JSON summaries,
coverage XML/JSON and HTML reports are uploaded even after test failures. Notebook,
frontend, test and contract files do not dilute the API coverage gate.

To reproduce the API job, use a disposable PostgreSQL database and Python 3.11:

```sh
uv sync --project services/api --locked --no-dev
uv pip install --python services/api/.venv/bin/python --no-deps \
  -r services/api/requirements-google-auth.txt \
  -r services/api/requirements-postgres.txt \
  -r services/api/requirements-iap.txt
uv export --project services/app --locked --no-dev --no-hashes --no-emit-project \
  --format requirements.txt --output-file /tmp/ibb-app-test-requirements.txt
uv export --project tools/ci --locked --no-dev --no-hashes --no-emit-project \
  --format requirements.txt --output-file /tmp/ibb-ci-requirements.txt
uv pip install --python services/api/.venv/bin/python \
  -r /tmp/ibb-app-test-requirements.txt -r /tmp/ibb-ci-requirements.txt
IBB_TEST_POSTGRES_URL='postgresql://USER:PASSWORD@127.0.0.1:PORT/TEST_DATABASE' \
  services/api/.venv/bin/python -m coverage run scripts/ci_tests.py api
services/api/.venv/bin/python scripts/ci_coverage.py
```

`ci_coverage.py` exports XML,
JSON, HTML and Markdown independently, verifies every API `.py` file is represented,
then enforces at least 70%. It rejects missing coverage data, omitted modules and a
weakened threshold. Archived runs retain reports even on failures. Other runs publish job summaries.
The API test step's original failure remains a workflow failure; publishing reports
does not change it. `coverage-verification.json` records the denominator, totals,
missing files (if any), threshold result and tested commit.

Install Tesseract English OCR and DejaVu fonts as shown in the workflow. Reports go
to ignored `test/output/ci/<suite>/`. To run another suite, sync its service project,
install `/tmp/ibb-ci-requirements.txt` into that environment, then run
`python scripts/ci_tests.py app`, `rag`, `vision`, or `vertex` with that environment's
Python. Vision needs `python scripts/vision_data.py install` and the hash-checked
`inspectbeforebuy_vision.model.bootstrap(Path('.'))` first. Use `tools/vertex` for
Vertex so its protobuf/KFP dependencies stay separate from Vision.
RAG and Vision use their own full-source coverage configurations:

```sh
services/rag/.venv/bin/python -m coverage run --rcfile=config/coverage-rag.ini scripts/ci_tests.py rag
services/rag/.venv/bin/python scripts/ci_coverage.py rag
services/vision/.venv/bin/python -m coverage run --rcfile=config/coverage-vision.ini scripts/ci_tests.py vision
services/vision/.venv/bin/python scripts/ci_coverage.py vision
```

Each backend artifact includes `coverage-gaps.md` and `coverage-gaps.json`, listing every
module with uncovered lines and its partial/unexecuted functions. A covered function
definition does not establish execution of its body. The report documents remaining gaps
without removing them from the coverage denominator.

Each suite writes `discovery.json` with selected modules/test IDs, JUnit XML and
`summary.json` with test counts, failures/errors, exact skips, duration and revision.
`passed_with_skips` is distinct from a fully executed pass. A missing optional
historical photo is currently an explicit API skip; PostgreSQL is a CI prerequisite,
not an optional CI integration. RAG's corpus suite is required; actual RAG retrieval
is exercised by full-stack E2E, while its additional model tests remain opt-in.

## Test strategy and evidence

| Level | Tools and examples | What the result establishes |
|---|---|---|
| Unit | `unittest`; typed conditions, evidence rules, model loading, adapters, UI components | Individual behavior, including invalid input and error handling |
| Integration | FastAPI/httpx, actual SQLite/PostgreSQL, OCR, migration and goal workflows | Ownership, contracts, persistence, concurrency and multi-component behavior |
| System | Playwright Chromium plus HTTP against the complete local stack | User journey, actual Vision/RAG inference, uploads, outages and restart recovery |
| CI guardrails | `test.test_ci_contract`, `test.test_ci_reporting`; YAML, coverage.py, XML runner | All required jobs gate success; failures/skips remain visible; no API module disappears from coverage |

The CI fixture model/marketplace routes make no paid requests or real seller sends.
Actual local inference, retrieval and database behavior are tested separately from
the fixture planning/listing layer. Do not translate these software checks into a
live-market success rate or independent crack-model accuracy claim.

Focused guardrail reproduction (after installing the locked CI tools):

```sh
uv sync --project tools/ci --locked --no-dev
tools/ci/.venv/bin/python -m unittest test.test_ci_contract test.test_ci_reporting -v
```

After preparing the API environment, validate the README endpoint quick reference
against generated OpenAPI before pushing documentation changes:

```sh
PYTHONPATH=services/api/src:. services/api/.venv/bin/python -m unittest test.test_goal_api_documentation -v
```

The threshold regression uses a tiny temporary backend with a deliberately
unimported module: it must enter the denominator at zero coverage. Other tests
verify that low coverage, no data, failed tests, test errors, cancelled/skipped jobs
and omitted modules cannot become green results. Coverage-publisher fixtures run
in subprocesses; a regression check verifies that they preserve their caller's
coverage collection. They do not change or exclude the application's real denominator.

[Shared evidence index](../docs/evidence/ms4-acceptance-20261201/README.md) separates
Jack's recorded local acceptance from the CI runs/coverage checked by Subplan B.
For the final submission, inspect the **accepted main SHA**, wait for every
required job and `CI passed`, and download that run's `api-test-reports` artifact.
Check `coverage.json`, `coverage-verification.json`, `discovery.json`, JUnit and
`summary.json`, as well as the independent four-repeat negotiation receipt.
The evidence record's previous SHA does not certify a later integration commit.

```sh
uv sync --project tools/ci --locked --no-dev
tools/ci/.venv/bin/ruff check .
```

## Full application acceptance

Price negotiation has a separate four-repeat acceptance gate covering SQLite,
PostgreSQL, API and Streamlit behavior. It requires zero failures, errors and skips.
Run `python scripts/accept_negotiation.py` with `IBB_TEST_POSTGRES_URL` configured;
see [negotiation rules and acceptance](../docs/negotiation.md).

```sh
make demo
make e2e
```

`make demo` uses [the local startup entry](../scripts/run_local.py) and
[Compose configuration](../config/compose.local.yaml). `make e2e` starts that same
entry with an isolated `ibb-e2e-*` project, generated credentials and available
loopback ports. It uses Chromium and actual HTTP requests with no browser routes
or service responses mocked. The local catalogue and goal/investigation planning
are deterministic; the Vision model and frozen RAG index run real inference.
CI requires this job in addition to the unit suites and image builds.

[Browser/system cases](e2e/test_user_flow.py) cover:

- Token login, purchase instruction, confirmation, search, recommendations,
  reference-source links, investigation, photo inference and recording a purchase.
- PNG/JPG/JPEG uploads through the actual picker, original-byte/hash retrieval,
  exactly 4 MiB acceptance, oversized/empty/unsupported files and malformed images.
- Missing credentials, another owner's goals/photos, and account switching.
- Duplicate submission and stale-revision rejection.
- Empty results, stopped Vision/RAG services, visible errors and recovery.
- Restarting all persistent services without losing goals, recommendations,
  model-call counts, credentials or saved photos.

[Startup tests](test_local_startup.py) check private generated files, credential
reuse, concurrent-command locking, invalid ports, unmanaged directories and Compose
wiring. Reports go to ignored `test/output/ci/e2e/`: JUnit, `summary.json`, Chromium
screenshots/traces, service logs and container status. A skip fails this job.
Archived CI runs upload these artifacts even on failure. Startup errors and cleanup errors
return a nonzero exit code; test failures remain failures after cleanup.

For local debugging, keep a disposable stack after the run:

```sh
uv run --project tools/e2e --locked python scripts/e2e.py --keep
uv run --project tools/e2e --locked python scripts/e2e.py --state-dir .cache/local/ibb-e2e-PROJECT --keep
```

The generated state includes private demo tokens. Test artifacts belong to a local
fixture run; cloud/live-market acceptance remains in the deployment guide.


Unit tests must work without another machine's ignored `test/output/` files.
Memory fixtures never read live provider ledgers; mocked generalization retests
create temporary ledgers and read [committed historical baselines](../docs/evidence/generalization-baseline-20261028/README.md).
Those historical reports preserve failures and are not new live acceptance.
See the [clean-clone check](../docs/evidence/test-portability-20261105/verification.json).
Missing original photo4 is still an explicit skip, not a passing image check.


Application service suites live beside their source:

| Owner | Tests | Container command from repository root |
|---|---|---|
| API | `services/api/tests/` | `make api-check` |
| Frontend | `services/app/tests/` | `make app-check` |
| RAG | `services/rag/tests/` | `make rag-unit-check` |
| Vision | `services/vision/tests/` | `make vision-check` |

`make service-check` runs all four. Each uses that service's locked container;
no single environment needs every service's dependencies. Vision's full suite
needs the pinned weights, original dataset and frozen split. RAG's real-model
integration tests are opt-in (`RAG_INTEGRATION=1`); its README gives the command.

This root directory owns shared fixtures/helpers, contract/schema validation,
build/Compose/versioning checks, API workflow scenarios and multi-service HTTP/UI
acceptance runners. Workflow files deliberately remain here when they combine
requirements, OCR, model evidence, conversations or shared profile scenarios.
Service tests may reuse root fixtures; fixture ownership does not imply a live
network dependency. Do not copy shared fixtures into each service.

Common entry points:

- Vertex OAuth contracts: `PYTHONPATH=services/api/src:. python -m unittest test.test_vertex_llm -v`. [Live acceptance](../docs/llm-vertex.md) requires `scripts/check_llm_live.py --run`; fixture success never counts as a live API pass.

- Shared .env/service-account/eBay preview contracts: `PYTHONPATH=services/api/src:. python -m unittest test.test_external_integrations -v`, with the pinned Google-auth add-on installed. `scripts/check_ebay_live.py --run` performs the separate real Production read.

- Purchase storage V2: `PYTHONPATH=services/api/src:. python -m unittest test.test_agent_storage_v2 -v` in the API environment; see [setup, migration and verification](../docs/agent-v2.md). Full shared acceptance must configure `IBB_TEST_POSTGRES_URL` and execute the real PostgreSQL suites. See [temporary database setup and full command](../docs/postgres-tests.md); PostgreSQL skips are not accepted as a database pass.

- `make guided-check`: in-process API/evidence workflows using isolated storage;
  also includes the relocated API and presentation regressions.
- `make version-check`: local data versioning/recovery boundary tests.
- `make rag-check`: RAG build, index, evaluation, HTTP and restart checks; can
  rebuild/reindex and restart the live RAG/Qdrant services.
- `make vision-smoke` / `make vision-ui-check`: prepared live-stack checks.
- `make docker-check`: broader running-source and workflow acceptance.
- `make ms2-check`: isolated cold-start/data/training/UI/restart reproduction.

The last checker copies Git-tracked files into a temporary checkout. Commit the
test moves and updated runners together before using it to validate a submission
commit. It removes only its own disposable project resources.

`fixtures/` and demo assets are labelled test data. Generated reports, temporary
indexes and local logs belong in ignored `test/output/`; selected submission
evidence belongs in `docs/evidence/`. Plain root unittest discovery is not the
canonical all-project runner: use the Make commands so each suite gets its own
dependencies and integration prerequisites.

- Purchase containers: `test/check_purchase_containers.py --image IMAGE --ui-python APP_PYTHON` runs isolated real TCP API/dual-worker SQLite and PostgreSQL lifecycles plus the purchase panel. Build IMAGE from the current checkout with `IBB_WITH_POSTGRES=1`. It creates disposable containers/volumes/network and removes them after preserving traces; it never enables model calls. Standalone panel acceptance is `test/check_purchase_ui.py --api URL --output REPORT`; use only a disposable API because it creates synthetic tracker records.

- Repeatable purchase episodes: `PYTHONPATH=services/api/src:. services/api/.venv/bin/python -m unittest test.test_purchase_simulation -v` covers both worlds, response orders, actual OCR, replay/conflicts, model-input isolation, limits and recovery. `scripts/simulate_purchase.py` runs the same fixtures offline by default; `--live` enables real Vertex planning with a shared three-call round limit. It prints results and reuses native agent traces instead of writing another report. See [simulation contract and setup](../docs/agent-v2.md#可重复购买仿真).

- Frozen purchase benchmark: `test.test_purchase_benchmark` validates the independent scorer, family split, oracle isolation and persistent call budgets. `scripts/benchmark_purchase.py` runs 24 frozen cases, rescores existing SQLite traces without model calls, and compares paired runs. The six-call live representative selection is fixed in the manifest; benchmark quality failures are retained separately from test-framework failures. See [baseline results and metric definitions](../docs/purchase-benchmark-v1.md).

## Isolated predeployment HTTP acceptance

`config/compose.predeploy.yaml` runs separate API and worker processes against real PostgreSQL, plus the frozen Vision model. Language-model and marketplace responses are explicit offline fixtures. No cloud resources or paid model calls are needed. Existing model assets must match the committed Vision/backbone manifests.

Build the existing Vision service and fetch its manifest-pinned backbone first. This uses the committed trained head and does not retrain it. The model download requires internet access once; later runs reuse `data/cache/vision/`. The baseline Vision image is local test infrastructure; a cloud release needs a Cloud Run-compatible image from the final Vision workstream.

```sh
docker compose build vision
make vision-models
```

Build the API with PostgreSQL/IAP add-ons and use a unique disposable Compose project:

```sh
docker build --platform linux/amd64 -f services/api/Dockerfile \
  --build-arg IBB_WITH_POSTGRES=1 --build-arg IBB_WITH_IAP=1 \
  -t ibb-goals-api:ms3-final-20261106 .
export IBB_PREDEPLOY_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
export IBB_PREDEPLOY_ASSET_ROOT="$PWD"
export IBB_PREDEPLOY_PROJECT="ibb-predeploy-$(python3 -c 'import secrets; print(secrets.token_hex(5))')"
docker compose -p "$IBB_PREDEPLOY_PROJECT" -f config/compose.predeploy.yaml up -d --wait
services/api/.venv/bin/python scripts/check_predeploy_runtime.py \
  --project "$IBB_PREDEPLOY_PROJECT" --output /tmp/ibb-predeployment-runtime.json
docker compose -p "$IBB_PREDEPLOY_PROJECT" -f config/compose.predeploy.yaml down --volumes
```

The checker covers independent users, private worker access, duplicate delivery, restart between persisted steps, a fixed positive/negative recommendation oracle, actual baseline Vision inference, image ownership and a stopped Vision service returning 503 without changing recommendations. Recall/Precision apply only to this synthetic pool. This is not actual Cloud Tasks/IAM/GCS or live-market acceptance. Ports 18110/18111/18113 must be free; test credentials and volumes are disposable.

## Native test environment

Use Python 3.11 and the locked API/App environments. Install cross-service dependencies only in a disposable test environment:

```sh
uv sync --locked --project services/api
uv sync --locked --project services/app
ibb_test_deps="$(mktemp /tmp/ibb-test-deps.XXXXXX)"
uv export --project services/app --locked --no-dev --no-hashes --no-emit-project \
  --format requirements.txt --output-file "$ibb_test_deps"
uv pip install --python services/api/.venv/bin/python -r "$ibb_test_deps" \
  -r services/api/requirements-google-auth.txt -r services/api/requirements-postgres.txt \
  -r services/api/requirements-iap.txt
rm "$ibb_test_deps"
```

Full shared OCR checks also require Tesseract with English data. Use an isolated PostgreSQL database as described in [database tests](../docs/postgres-tests.md); missing database coverage must not be counted as passing.

```sh
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s test -v
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s services/app/tests -v
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s services/api/tests -v
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/export_schemas.py --check
```
