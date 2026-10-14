# Local setup and architecture paths

## Prerequisites

- Git; Docker Desktop or Docker Engine in Linux-container mode.
- Docker Compose v2.24 or newer, with BuildKit support.
- uv 0.12.23, matching `.uv-version`; Python 3.11 is managed by uv.
- Start Docker Desktop before running the doctor or image build checks.

On macOS, Homebrew users can run `brew install git uv`. Check `uv --version`
against the pin; if Homebrew installed another version, install the project
version using uv's documented versioned installer:

```bash
curl -LsSf https://astral.sh/uv/0.12.23/install.sh | sh
```

Restart the terminal or follow the installer's PATH instructions, then run
`uv --version`. Installing Homebrew or Docker itself is a machine setup action;
this repository does not silently perform it.

## Existing project directory

Use the existing checkout at `~/Downloads/InspectBeforeBuy`. If no checkout exists,
clone the repository to that path using your own GitHub authentication:

```bash
git clone https://github.com/jackwu-beep/InspectBeforeBuy.git "$HOME/Downloads/InspectBeforeBuy"
cd "$HOME/Downloads/InspectBeforeBuy"
```

Preserve uncommitted work and read any existing AGENTS.md instructions before
applying scaffold changes. Use the `milestone2` branch for MS2 work.

## Configuration and validation

Copy `.env.example` to `.env` only if `.env` does not exist. The skeleton does
not make LLM calls, so leave `DEEPSEEK_API_KEY` empty until Step 08. Do not print
or commit secrets; `docker compose config --quiet` checks configuration without
displaying resolved environment values.

```bash
uv python install 3.11
python3 -m test.check_locks
uv run --no-project --python 3.11 -m test.validate_scaffold
python3 -m test.doctor
python3 scripts/build_native.py
docker compose up -d
docker compose ps -a
```

`build_native.py` forces the architecture matching the host and checks that the
Docker server matches it. It writes `test/output/native-build.log` and
`native-build.json`; both are local generated evidence and ignored by Git.
Image manifest availability and dependency resolution are preliminary checks;
they do not replace successfully building and starting images on an M-series Mac.

After successful builds, run the Step01 runtime acceptance check from your Mac
terminal. Python 3.11 or newer is sufficient for this standard-library runner;
service Python and uv versions are checked inside the existing containers.

```bash
python3 -m test.validate_runtime --start
```

This starts the existing images without rebuilding, checks all five container
platforms, backend health, host access, API-to-backend communication, Qdrant
readiness, the actual Streamlit connection button, English Tesseract OCR on a
synthetic image, and each container's pinned uv and lockfile. Results are written
to `test/output/step01-runtime.json`. It preserves data volumes and does
not download model weights or run the listing pipeline.

The host's uv 0.9.25 is different from the project pin. Docker builds use the
uv 0.12.23 binary copied from the pinned image, independently of host uv.
`test/doctor.py` and `test/check_locks.py` report a host version mismatch explicitly.
Use the pinned host version for native dependency commands. A runtime runner
reporting Docker socket permission denial must be run in an environment that
has Docker access; that denial does not establish whether Docker Desktop is running.

For an initial Docker allocation, try 6–8 GB RAM and inspect actual usage. First
package installation may download several hundred MB of CPU wheels; later builds
reuse cache. No embedding/model weights or training datasets are downloaded by
these skeleton entrypoints.

## Native development

Native uv environments are optional. The container path is the main reproducible
route. For each service:

```bash
uv sync --project services/api --locked
uv sync --project services/rag --locked
uv sync --project services/vision --locked
uv sync --project services/app --locked
```

Example API and UI terminals on macOS/Linux:

```bash
cd services/api
PYTHONPATH=src:../.. uv run --locked uvicorn inspectbeforebuy_api.main:app --host 127.0.0.1 --port 8000
```

```bash
cd services/app
API_URL=http://127.0.0.1:8000 uv run --locked streamlit run src/inspectbeforebuy_app/main.py
```

RAG and Vision use the same uvicorn pattern with their package names and ports
8001 and 8002. Native OCR additionally needs Tesseract, for example
`brew install tesseract`; the API Dockerfile installs the English OCR engine.
MPS can be selected for later native Mac training after checking
`torch.backends.mps.is_available()`. Container inference remains CPU.

## Windows and Intel Mac

Windows users can run shell commands in WSL2 with Docker Desktop integration.
PowerShell users without make can run `python -m test.check_locks`,
`python -m test.doctor`, `python scripts/build_native.py`, and
`docker compose up -d`. Quote the local project path. For native Python module
loading from `services/api` in PowerShell set `$env:PYTHONPATH="src;../.."`
before starting uvicorn so the shared `contracts` package is importable.

Intel Mac users use the Docker AMD64 path. The native ML locks deliberately
target Apple Silicon macOS; they do not promise modern Torch wheels for Intel
macOS. Other supported native targets are Windows AMD64 and Linux AMD64/ARM64.

## Stopping and persistence

```bash
docker compose down
```

This preserves Qdrant's named volume. Service names (`api`, `rag`, `vision`,
`qdrant`) work inside Docker. Use localhost URLs from the host browser; native
processes use `127.0.0.1` rather than Docker service names.
