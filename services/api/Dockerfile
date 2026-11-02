FROM docker.io/library/python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d
COPY --from=ghcr.io/astral-sh/uv:0.12.23@sha256:61d393e44e249f2e4b526b6c7ddcecce245946826e608e11c93ad4f5bba55b21 /uv /uvx /bin/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONFAULTHANDLER=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*
COPY --chmod=644 services/api/pyproject.toml services/api/uv.lock services/api/.python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev
COPY --chmod=644 services/api/requirements-google-auth.txt /tmp/requirements-google-auth.txt
RUN --mount=type=cache,target=/root/.cache/uv uv pip install --python /app/.venv/bin/python --no-deps -r /tmp/requirements-google-auth.txt
ARG IBB_WITH_POSTGRES=0
COPY --chmod=644 services/api/requirements-postgres.txt /tmp/requirements-postgres.txt
RUN --mount=type=cache,target=/root/.cache/uv if [ "$IBB_WITH_POSTGRES" = "1" ]; then uv pip install --python /app/.venv/bin/python --no-deps -r /tmp/requirements-postgres.txt; fi
ARG IBB_WITH_IAP=0
COPY --chmod=644 services/api/requirements-iap.txt /tmp/requirements-iap.txt
RUN --mount=type=cache,target=/root/.cache/uv if [ "$IBB_WITH_IAP" = "1" ]; then uv pip install --python /app/.venv/bin/python --no-deps -r /tmp/requirements-iap.txt; fi
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --create-home app && mkdir -p /app/runtime /app/backups && chown app:app /app/runtime /app/backups
COPY --chown=app:app services/api/src ./src
COPY --chown=app:app contracts ./contracts
COPY --chown=app:app config ./config
COPY --chmod=644 scripts/connect_ebay_buyer.py ./scripts/connect_ebay_buyer.py
RUN chmod -R a+rX /app/src /app/contracts /app/config /app/scripts
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src:/app FIELD_REGISTRY_PATH=/app/config/field_registry_v1.json TRACKING_ROOT=/app/runtime
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
CMD ["uvicorn", "inspectbeforebuy_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
