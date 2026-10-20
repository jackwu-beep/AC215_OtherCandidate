# Shared tests and acceptance checks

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
