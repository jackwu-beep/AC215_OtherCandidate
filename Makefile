.PHONY: doctor lock-check validate validate-runtime contracts-check build infra-up infra-down infra-logs

PYTHON ?= python3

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

build:
	$(PYTHON) scripts/build_native.py

infra-up:
	docker compose up -d --build

infra-down:
	docker compose down

infra-logs:
	docker compose logs -f
