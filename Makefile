.PHONY: run ms2-check doctor lock-check validate validate-runtime contracts-check data-install data-audit rag-import rag-models rag-index rag-eval rag-check agent-check demos-check ebay-check guided-check docker-check profile-fixes-check native-run build infra-up infra-down infra-logs

PYTHON ?= python3

.PHONY: demo demo-stop demo-status demo-doctor demo-logs e2e
demo:
	$(PYTHON) scripts/run_local.py up

demo-doctor:
	$(PYTHON) scripts/run_local.py doctor

demo-logs:
	$(PYTHON) scripts/run_local.py logs

demo-stop:
	$(PYTHON) scripts/run_local.py down

demo-status:
	$(PYTHON) scripts/run_local.py status

e2e:
	uv run --project tools/e2e --locked python scripts/e2e.py

RAG_RUN = docker compose -f compose.yaml -f config/compose.rag-tools.yaml run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -w /workspace rag
VISION_RUN = docker compose -f compose.yaml -f config/compose.vision-tools.yaml run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e VISION_GIT_REVISION="$(shell git rev-parse HEAD)" -e VISION_GIT_CHANGE_COUNT="$(shell git status --porcelain | wc -l | tr -d ' ')" -w /workspace vision
VISION_ARGS ?=
RELEASE_ID ?= ms2-data-v1
BACKUP_ID ?= ms2-runtime-v1
MODEL_ID ?= resnet18-head-v2
TRACKING_RUN = UV_CACHE_DIR=$(CURDIR)/.cache/uv uv run --project services/vision --locked --group tracking
VERSION_RUN = UV_CACHE_DIR=$(CURDIR)/.cache/uv uv run --project tools/versioning --frozen --python 3.11 python
VERTEX_RUN = UV_CACHE_DIR=$(CURDIR)/.cache/uv uv run --project tools/vertex --locked --python 3.11 python

.PHONY: cloud-training-preflight cloud-training-compile cloud-training-deploy cloud-training-run cloud-training-verify
cloud-training-preflight:
	$(VERTEX_RUN) scripts/cloud_training.py preflight $(CLOUD_TRAINING_ARGS)
cloud-training-compile:
	$(VERTEX_RUN) scripts/cloud_training.py compile $(CLOUD_TRAINING_ARGS)
cloud-training-deploy:
	$(VERTEX_RUN) scripts/cloud_training.py deploy $(CLOUD_TRAINING_ARGS)
cloud-training-run:
	$(VERTEX_RUN) scripts/cloud_training.py run --run-id "$(RUN_ID)" $(CLOUD_TRAINING_ARGS)
cloud-training-verify:
	$(VERTEX_RUN) scripts/cloud_training.py verify --run-id "$(RUN_ID)" $(CLOUD_TRAINING_ARGS)

.PHONY: vertex-preflight vertex-build vertex-compile vertex-run vertex-verify
vertex-preflight:
	$(VERTEX_RUN) scripts/vertex.py preflight $(VERTEX_ARGS)
vertex-build:
	$(VERTEX_RUN) scripts/vertex.py build --run-id "$(RUN_ID)" $(VERTEX_ARGS)
vertex-compile:
	$(VERTEX_RUN) scripts/vertex.py compile $(VERTEX_ARGS)
vertex-run:
	$(VERTEX_RUN) scripts/vertex.py run --run-id "$(RUN_ID)" $(VERTEX_ARGS)
vertex-verify:
	$(VERTEX_RUN) scripts/vertex.py verify --run-id "$(RUN_ID)" $(VERTEX_ARGS)

.PHONY: version-setup version-export version-push version-pull version-verify version-restore version-roundtrip version-cloud-check runtime-backup runtime-upload runtime-restore vision-compare vision-activate version-check

version-setup:
	$(VERSION_RUN) scripts/data_versioning.py remote --gcs-url '$(GCS_URL)'

version-cloud-check:
	$(VERSION_RUN) scripts/runtime_backup.py cloud-check

version-export:
	$(VERSION_RUN) scripts/data_versioning.py export --release-id '$(RELEASE_ID)' $(VERSION_ARGS)

version-push: version-cloud-check
	$(VERSION_RUN) scripts/data_versioning.py push --release-id '$(RELEASE_ID)'

version-pull:
	$(VERSION_RUN) scripts/data_versioning.py pull --release-id '$(RELEASE_ID)'

version-verify:
	$(VERSION_RUN) scripts/data_versioning.py verify --release-id '$(RELEASE_ID)'

version-restore:
	@test -n '$(DEST)' || (echo 'DEST must name a new directory'; exit 1)
	$(VERSION_RUN) scripts/data_versioning.py restore --release-id '$(RELEASE_ID)' --dest '$(DEST)'

version-roundtrip: version-cloud-check
	$(VERSION_RUN) scripts/data_versioning.py roundtrip --release-id '$(RELEASE_ID)'

runtime-backup:
	$(VERSION_RUN) scripts/runtime_backup.py backup --backup-id '$(BACKUP_ID)' $(BACKUP_ARGS)

runtime-upload: version-cloud-check
	$(VERSION_RUN) scripts/runtime_backup.py upload --backup-id '$(BACKUP_ID)'

runtime-restore:
	@test -n '$(PROJECT)' || (echo 'PROJECT must name a fresh restore project'; exit 1)
	$(VERSION_RUN) scripts/runtime_backup.py restore --backup-id '$(BACKUP_ID)' --project '$(PROJECT)'

.PHONY: rag-restore
rag-restore:
	@test -n '$(PROJECT)' || (echo 'PROJECT must name a fresh restore project'; exit 1)
	$(VERSION_RUN) scripts/qdrant_recovery.py --release-id '$(RELEASE_ID)' --project '$(PROJECT)' $(RESTORE_ARGS)

.PHONY: ms2-evidence
ms2-evidence:
	$(PYTHON) scripts/ms2_evidence.py

.PHONY: runtime-restore-check
runtime-restore-check:
	@test -n '$(PROJECT)' || (echo 'PROJECT must name the restored test volume project'; exit 1)
	$(PYTHON) scripts/check_runtime_recovery.py --backup-id '$(BACKUP_ID)' --project '$(PROJECT)'

vision-compare:
	$(VISION_RUN) scripts/vision_compare.py

vision-activate:
	$(PYTHON) scripts/model_smoke.py --model-id '$(MODEL_ID)' --check-policy-only
	$(VISION_RUN) scripts/vision.py activate --run-id '$(MODEL_ID)'
	docker compose up -d --no-build --no-deps --wait --force-recreate vision
	$(PYTHON) scripts/model_smoke.py --model-id '$(MODEL_ID)'

version-check:
	$(PYTHON) -m unittest test.test_versioning -v

run:
	$(PYTHON) scripts/run_pipeline.py

ms2-check:
	$(PYTHON) -m test.check_ms2

.PHONY: vision-models vision-prepare train evaluate vision-check vision-smoke vision-ui-check api-check app-check rag-unit-check service-check

# Service-owned suites live next to their source. Full-stack workflows remain in test/.
api-check:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e TRACKING_ROOT=/tmp/ibb-api-unit -e DEEPSEEK_API_KEY= -e PYTHONPATH=/workspace/services/api/src:/workspace:/app/src -v "$(CURDIR):/workspace:ro" -w /workspace api -m unittest discover -s services/api/tests -t . -v

app-check:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -v "$(CURDIR):/workspace:ro" -w /workspace app -m unittest discover -s services/app/tests -t . -v

rag-unit-check:
	$(RAG_RUN) -m unittest discover -s services/rag/tests -t . -v

service-check: api-check app-check rag-unit-check vision-check

vision-models:
	$(VISION_RUN) scripts/vision.py models

vision-prepare:
	$(VISION_RUN) scripts/vision.py prepare

train: vision-models vision-prepare
	$(VISION_RUN) scripts/vision.py train $(VISION_ARGS)

.PHONY: vision-track vision-tracking-check
vision-track:
	$(TRACKING_RUN) python scripts/track_vision_experiment.py $(TRACKING_ARGS)

vision-tracking-check:
	$(PYTHON) -m unittest services.vision.tests.test_experiment_tracking -v

evaluate:
	$(VISION_RUN) scripts/vision.py evaluate $(VISION_ARGS)

vision-check:
	$(VISION_RUN) -m unittest discover -s services/vision/tests -t . -v

vision-smoke:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e TRACKING_ROOT=/tmp/ibb-vision-smoke -v "$(CURDIR):/workspace" -w /workspace api -m test.check_vision_http --api http://api:8000

vision-ui-check:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -v "$(CURDIR):/workspace" -w /workspace app -m test.check_vision_ui --api http://api:8000

doctor:
	$(PYTHON) -m test.doctor

lock-check:
	$(PYTHON) -m test.check_locks

validate:
	uv run --no-project --python 3.11 -m test.validate_scaffold

validate-runtime:
	$(PYTHON) -m test.validate_runtime --start

contracts-check:
	$(PYTHON) -m test.check_step02

data-install:
	$(VISION_RUN) scripts/vision_data.py install

data-audit:
	$(VISION_RUN) scripts/vision_data.py audit
rag-import:
	docker compose build rag
	$(RAG_RUN) scripts/rag.py collect

rag-models:
	$(RAG_RUN) scripts/rag.py models

rag-index:
	docker compose up -d qdrant
	$(RAG_RUN) scripts/rag.py index

rag-eval:
	$(RAG_RUN) scripts/rag.py eval

rag-check:
	$(PYTHON) -m test.check_rag

agent-check:
	services/api/.venv/bin/python -m unittest test.test_agent test.test_contracts -v
	services/app/.venv/bin/python -m test.check_agent

demos-check:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e TRACKING_ROOT=/tmp/ibb-demo-tests -e DEEPSEEK_API_KEY= -e PYTHONPATH=/workspace/services/api/src:/workspace:/app/src -v "$(CURDIR):/workspace" -w /workspace api -m unittest test.test_demo_listings -v

ebay-check:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e TRACKING_ROOT=/tmp/ibb-ebay-tests -e DEEPSEEK_API_KEY= -e PYTHONPATH=/workspace/services/api/src:/workspace:/app/src -v "$(CURDIR):/workspace" -w /workspace api -m unittest test.test_ebay -v

guided-check:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e TRACKING_ROOT=/tmp/ibb-guided-tests -e DEEPSEEK_API_KEY= -e PYTHONPATH=/workspace/services/api/src:/workspace:/app/src -v "$(CURDIR):/workspace" -w /workspace api -m unittest test.test_inspections services.app.tests.test_assessment_view services.api.tests.test_profile_removal test.test_ebay test.test_demo_listings test.test_buyer_profiles test.test_evidence_assessment test.test_vision_integration test.test_agent test.test_contracts -v

docker-check:
	$(PYTHON) -m test.check_docker

profile-fixes-check:
	services/app/.venv/bin/python -m test.check_profile_fixes

native-run:
	$(PYTHON) scripts/run_native.py

build:
	$(PYTHON) scripts/build_native.py

infra-up:
	docker compose up -d --build

infra-down:
	docker compose down

infra-logs:
	docker compose logs -f
