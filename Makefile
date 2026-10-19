.PHONY: run ms2-check doctor lock-check validate validate-runtime contracts-check data-install data-audit rag-import rag-models rag-index rag-eval rag-check agent-check demos-check ebay-check guided-check docker-check profile-fixes-check native-run build infra-up infra-down infra-logs

PYTHON ?= python3
RAG_RUN = docker compose -f compose.yaml -f config/compose.rag-tools.yaml run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -w /workspace rag
VISION_RUN = docker compose -f compose.yaml -f config/compose.vision-tools.yaml run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e VISION_GIT_REVISION="$(shell git rev-parse HEAD)" -e VISION_GIT_CHANGE_COUNT="$(shell git status --porcelain | wc -l | tr -d ' ')" -w /workspace vision
VISION_ARGS ?=

run:
	$(PYTHON) scripts/run_pipeline.py

ms2-check:
	$(PYTHON) -m test.check_ms2

.PHONY: vision-models vision-prepare train evaluate vision-check vision-smoke vision-ui-check

vision-models:
	$(VISION_RUN) scripts/vision.py models

vision-prepare:
	$(VISION_RUN) scripts/vision.py prepare

train: vision-models vision-prepare
	$(VISION_RUN) scripts/vision.py train $(VISION_ARGS)

evaluate:
	$(VISION_RUN) scripts/vision.py evaluate $(VISION_ARGS)

vision-check:
	$(VISION_RUN) -m unittest test.test_vision_model -v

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
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -e TRACKING_ROOT=/tmp/ibb-guided-tests -e DEEPSEEK_API_KEY= -e PYTHONPATH=/workspace/services/api/src:/workspace:/app/src -v "$(CURDIR):/workspace" -w /workspace api -m unittest test.test_inspections test.test_assessment_view test.test_profile_removal test.test_ebay test.test_demo_listings test.test_buyer_profiles test.test_evidence_assessment test.test_vision_integration test.test_agent test.test_contracts -v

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
