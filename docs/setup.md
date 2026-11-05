# Setup

Current purchase-agent handoff development uses `agent-scratch`; start with
[the current README](../README.md) and [handoff](HANDOFF.md). This page describes
the full historical Vision/RAG stack, not the separate goal UI. Historical MS2
instructions and acceptance remain available on `milestone2`. The runtime includes App, API,
RAG, Vision, Qdrant and the purchase Agent worker. Each Python service has its own `pyproject.toml` and `uv.lock`.
A shared course environment is not required. Each service also has its own
README and `tests/`; see the [repository layout](../README.md#repository-and-service-layout)
and [shared test guide](../test/README.md).

## Requirements

- Docker Desktop or Docker Engine in Linux-container mode, with Compose v2.24+.
- Python 3.11+ for the host runners, plus Git. The runners use the standard library.
- Internet access on first use for container images and pinned public models.
- Enough Docker disk space for the images and model cache. Builds run sequentially
  with cache enabled; no global prune command is part of setup.

Start Docker before running the commands. On Apple Silicon the images use
Linux ARM64; x86 hosts use AMD64. The build runner checks that the daemon matches
its host. Runtime dependencies use Python 3.11 and uv 0.12.23 inside Docker,
regardless of the host uv version.

## Start from a clone

```bash
git clone --branch agent-scratch https://github.com/jackwu-beep/AC215_OtherCandidate.git InspectBeforeBuy
cd InspectBeforeBuy
make run
```

For an existing checkout, run `make run` from its root. Copy `.env.example` to
`.env` only if you want to override ports/settings and `.env` does not exist.
Leave `DEEPSEEK_API_KEY` empty for the MS2 demo. Rules, OCR, retrieval and Vision
run without an LLM key.

`make run` builds all four Python images, imports the frozen Apple/eBay corpus,
installs hash-checked models, starts Qdrant, creates or verifies the index, and
starts the app/backends with readiness checks. It prints a real query/context
response and a prediction for a bundled phone photo. The sample checks are
read-only and do not create tracker records. Startup does not retrain the head.

Open http://localhost:8501. The API defaults to http://localhost:8000.
`docker compose ps` shows the published ports if you changed them in `.env`.
For changes already built into the local images:

```bash
python3 scripts/run_pipeline.py --skip-build
```

This still checks models, index integrity and service readiness. Use `make run`
when source or dependencies change. Assets remain under ignored `data/cache/`,
vectors under `data/processed/`, and databases in project-specific named volumes.
No report or build log is saved automatically. To retain a submission log, use
`make run > docs/evidence/ms2/pipeline-run.txt 2>&1` and check the command's exit
status. Index vector hashes can change
between CPU platforms; rebuilding is expected and the generated hash change
should not be bundled with unrelated source edits.

## Reproduce MS2 in isolation

```bash
make ms2-check
```

The checker copies tracked working files to a temporary directory. It uses no
existing `.env`, cached models, raw dataset or runtime database. It creates an
`ibb-ms2-<random ID>` Compose project and publishes only dynamically assigned
loopback ports, so the normal app can keep running.

It checks cold startup, repeat startup without reindexing, RAG recall, Vision
archive ingestion and grouped preprocessing, head-training reproduction and
held-out evaluation, ten App presets and reply branches, profile/evidence HTTP
workflows, and restart persistence. Training happens only in the temporary copy;
the original checkpoint and model pointer are preserved. It uses simulated
seller interactions and makes no eBay or credentialed LLM calls.

At exit it removes its temporary files and its project's containers, volumes
and generated image tags. It keeps shared BuildKit cache and does not prune
other projects. Results print to the terminal. Docker download/build failures
are failures, not skipped checks. Run this from a terminal with Docker access;
a sandbox socket denial cannot verify a cold start.

## Vision training

After the images are built:

```bash
make data-install
make data-audit
make vision-prepare
make train VISION_ARGS='--run-id resnet18-head-my-run'
make evaluate VISION_ARGS='--run-id resnet18-head-my-run'
```

These jobs run in the locked Vision container. Use a new run ID; existing
experiments are never overwritten. Training leaves the active model pointer
unchanged; explicit activation validates the API's provenance policy and model
assets before restarting Vision. See [Vision baseline](vision_baseline.md) for the split, hyperparameters,
metrics and how to restore the delivered checkpoint.

## eBay and optional LLM configuration

Manual entry, bundled demos, OCR, retrieval and Vision need no LLM or eBay key.
For selected-listing Browse imports, put these values in ignored root `.env`:

```dotenv
EBAY_ENVIRONMENT=production
EBAY_MARKETPLACE_ID=EBAY_US
EBAY_CLIENT_ID=<App ID>
EBAY_CLIENT_SECRET=<Cert ID>
```

Only API receives these credentials. `secret.txt` is ignored/excluded from builds
but is not parsed by the app. This uses application OAuth, not buyer login;
Production keysets still need Browse access. Raw responses and source metadata
stay in the tracking volume. See [app workflow](app_workflow.md#import-a-selected-ebay-listing)
and [import contract](architecture.md#ebay-import-contract).

The original optional extractor uses `DEEPSEEK_API_KEY` and the `LLM_*` settings in
`.env.example`; it is not needed for the selected eBay import or the MS2
demonstration. Current Agent provider configuration, bounded real-response
evidence and remaining quality gates are documented in [the MS3 README](../README.md#milestone-3)
and [Agent architecture](agent-autonomy.md). Host DVC/GCS
credentials are configured separately in [data versioning](data_versioning.md).

## Development checks and service updates

| Command | Effect and prerequisite |
|---|---|
| `make api-check`, `make app-check` | Service-local tests in isolated containers |
| `make rag-unit-check` | RAG unit suite; real-model tests opt in as described in its README |
| `make vision-check` | Ingestion/model tests; needs pinned weights and raw dataset |
| `make service-check` | All four service-local suites |
| `make guided-check`, `make ebay-check`, `make demos-check` | Shared workflow tests with isolated records and fixture eBay responses |
| `make vision-smoke`, `make vision-ui-check` | Read-only model/API and UI checks against a prepared stack |
| `make rag-check` | Build/index/evaluate/restart checks; can affect live RAG/Qdrant availability |
| `make version-check` | Local release/backup boundary tests |

With dependencies already prepared, rebuild only changed services:

```sh
docker compose build api app
docker compose up -d --no-deps --no-build --wait api app
```

Use the analogous service names for RAG/Vision. Refresh the browser after App
updates. Service READMEs document individual jobs; [test organization](../test/README.md)
documents shared fixtures, mutation-test isolation and acceptance runners.

## Native development

Native environments are optional. Use uv matching `.uv-version` for dependency
changes, then sync each service with
`uv sync --project services/<service> --frozen --python 3.11`.
The native HTTP runner requires all four environments,
Tesseract, model assets and a native Qdrant index. It is not a cold-start command.
`make profile-fixes-check` uses temporary native storage and cleans it after
printing its results. Intel Macs should use Docker for the ML services.

Windows users can use WSL2 with Docker Desktop integration and `make run`.
Without make, use `python scripts/run_pipeline.py` and
`python -m test.check_ms2`. Container jobs use the locked Linux environments.

## Stop

```bash
docker compose down
```

This preserves the normal tracking and Qdrant volumes. The cold-start checker
removes only the disposable volumes it creates itself.

## Optional GCP VM execution

The same CPU stack can run on an existing Linux VM with Docker/Compose and the
team's configured secrets. Run `make run` there as locally. AMD64/ARM64 images
and locks are supported; no VM provisioning or Vertex pipeline is implemented.
Keep credentials outside Git and VM startup scripts.

Default ports bind to loopback. To reach an existing VM from your machine:

```sh
gcloud compute ssh VM_NAME --project PROJECT_ID --zone ZONE -- \
  -L 8501:127.0.0.1:8501 -L 8000:127.0.0.1:8000
```

Adapt the API forwarding port if the VM overrides it. Open localhost:8501 after
the tunnel connects; public ingress is unnecessary for this route. CUDA training
requires a separately tested accelerator configuration; the delivered baseline
and package locks are CPU-based.
