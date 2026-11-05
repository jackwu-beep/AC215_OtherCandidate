# Shared tests and acceptance checks

Current `agent-scratch` purchase-workflow setup and exact zero-provider commands are in [the handoff](../docs/HANDOFF.md#零费用验证命令). The known four-missing-requirement failure is documented separately in [G01](../docs/KNOWN_ISSUES.md#g01-同时缺失超过三个硬条件时兜底追问失败); its explicit reproduction is not counted as a passing regression.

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
