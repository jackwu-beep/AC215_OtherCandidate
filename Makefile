.PHONY: doctor lock-check validate validate-runtime contracts-check data-install data-audit rag-import rag-models rag-index rag-eval rag-check agent-check docker-check native-run build infra-up infra-down infra-logs

PYTHON ?= python3
RAG_RUN = docker compose -f compose.yaml -f config/compose.rag-tools.yaml run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -w /workspace rag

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
	$(PYTHON) scripts/vision_data.py install

data-audit:
	docker compose run --rm --no-deps --entrypoint python --user "$(shell id -u):$(shell id -g)" -v "$(CURDIR):/workspace" -w /workspace vision scripts/vision_data.py audit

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

docker-check:
	$(PYTHON) -m test.check_docker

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
