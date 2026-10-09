# InspectBeforeBuy

Evidence-first AI assistance for evaluating used iPhone listings. The project
will combine listing text, images and supplemental seller evidence to report
whether claims are supported, conflicting or unknown, and whether buyer
requirements are met, unmet or unknown.

Harvard AC215 project · current branch: `milestone2`.

## Current scope

| Milestone step | Implemented |
| --- | --- |
| MS2 Step01 | Docker Compose infrastructure, isolated service dependencies, pinned images, health endpoints, App/API communication and Tesseract setup |
| MS2 Step02 | Shared Pydantic contracts, ten generated JSON schemas, source integrity checks, synthetic fixtures and regression tests |

Step01 runtime and Step02 container checks passed locally on Apple Silicon.
The app currently provides an API connection check. Listing extraction,
retrieval, classifier training, seller outreach and the evidence verification
loop are future work. Synthetic fixture bundles are hand-authored expected
contracts; they are not outputs from an implemented analysis pipeline.

## Services

| Service | Role in the skeleton |
| --- | --- |
| `app` | Streamlit UI, connects to API |
| `api` | FastAPI, shared contracts and Tesseract runtime |
| `rag` | Retrieval service scaffold, connects to Qdrant |
| `vision` | CPU vision service scaffold |
| `qdrant` | Vector database with a persistent named volume |

## Run locally

Install Docker Desktop or Docker Engine with Compose v2.24+, and start Docker.
The host scripts require Python 3.11+. Run from the repository root:

```bash
git clone --branch milestone2 https://github.com/jackwu-beep/InspectBeforeBuy.git
cd InspectBeforeBuy
```

Copy `.env.example` to `.env` only if `.env` does not already exist. No LLM API
key is required for the current skeleton.

```bash
python3 -m test.validate_scaffold
make build
make validate-runtime
make contracts-check
```

`make build` checks the Docker server architecture and builds native Linux
images. Apple Silicon uses ARM64; x86 hosts use AMD64. `make validate-runtime`
starts the existing images and checks container health, service communication,
the App connection button, actual Tesseract OCR, and container dependency locks.
`make contracts-check` builds API and validates the contracts and fixtures using
the locked container environments. Run Docker checks in a terminal with access
to the Docker daemon.

Open [App](http://localhost:8501) and select **Check API connection**.
The [API health endpoint](http://localhost:8000/health) reports process health.

```bash
make infra-logs
make infra-down
```

`infra-down` preserves Qdrant data. `make infra-up` rebuilds and starts services
when needed.

## Dependency environments

Each Python service has its own `pyproject.toml` and `uv.lock`, targeting Python
3.11. Dockerfiles pin the base images and uv **0.12.23**. A shared course virtual
environment is not required to run or validate the containers.

For optional native development, use uv matching `.uv-version`:

```bash
make lock-check
uv sync --project services/api --locked
```

Repeat `uv sync` for each service being developed. A different host uv version
can affect native dependency commands; Docker uses its own pinned uv version.
Native macOS ML locks target Apple Silicon. Intel Macs should use Docker.

## Repository layout

| Path | Contents |
| --- | --- |
| `services/` | API, App, RAG and Vision service code, Dockerfiles and lockfiles |
| `contracts/` | Shared models, generated schemas and source validation |
| `config/` | Shared configuration and image pins |
| `scripts/` | Native image build and schema generation |
| `test/` | Tests, validation commands and synthetic fixtures |
| `test/output/` | Local reports, logs and temporary test environments; Git-ignored |
| `data/` | Reserved corpus and provenance directories |
| `artifacts/vision/` | Reserved reviewed classifier artifacts |
| `docs/` | Local and GCP setup instructions |

Secrets, `.env`, raw datasets, caches, local environments and full model
checkpoints are ignored by Git. Docker contexts also exclude secrets, tests and
training assets. Small synthetic fixtures remain versioned under `test/fixtures/`.

See [setup](docs/setup.md), [GCP setup](docs/gcp.md),
[contract semantics](contracts/README.md), and [image pins](config/images.lock.json).
