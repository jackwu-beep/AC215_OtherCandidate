# MS4 local application

Requirement: **A user-facing app that integrates all components, running locally
with a single command.**

## Start

Prerequisites: Docker Desktop (running) or Docker Engine with Compose v2 or later,
Python 3.11 or later, and Make. The first build needs internet access for pinned
images, packages and model weights. Models run on the CPU; a GPU is not required.
Run from the repository root:

```sh
make demo
```

This checks Docker access, verifies the serving assets, builds the four service
images, initializes PostgreSQL and the retrieval index, and waits for service
readiness. Startup progress is printed while it works. No manual `uv sync`, database
creation, `.env` editing, provider key or cloud login is needed.

Open the printed application URL (normally <http://127.0.0.1:18590>) and paste the
printed **Demo access token** into **Private access token**. The API reference is
normally <http://127.0.0.1:18090/docs>. Login is a UI step; the services are all
started by the single command above.

## Walk through the UI

Expand **Try the local demo** to see these steps and download sample screen photos
directly from the app.

| Step | Action | What to check |
| --- | --- | --- |
| Purchase request | Enter `iPhone 13 at most USD 200 before tax`; select **Review new purchase**, then **Apply confirmed instruction** | A saved purchase goal and candidate results appear |
| Reference retrieval | Expand **Reference guidance** on the purchase board | Retrieved reference titles and source links are visible |
| Candidate investigation | Open **Meets conditions**, then **Review investigation** | The selected candidate's conditions, evidence and investigation appear |
| Vision | Expand **Questions and evidence**, then **Inspect a phone screen photo**; upload a downloaded sample under **Photo of the offered unit** and select **Check screen photo** | The cracked sample gives `crack`; the intact sample gives `no_crack` |
| Saved outcome | Close the investigation dialog; expand **Optional purchase history**, select **I bought this item on eBay**, then **Save purchase outcome** | The goal records the selected purchase outcome |
| Persistence | Run `make demo-stop`, then `make demo`; log in with the same token | The saved goal, outcome and uploaded photo remain available |

The bundled samples also live at
`services/app/src/inspectbeforebuy_app/demo_assets/screen_cracked.jpg` and
`services/app/src/inspectbeforebuy_app/demo_assets/screen_intact.jpeg`.
Uploads accept PNG/JPG/JPEG up to 4 MiB. A sample demonstrates the image checker;
it does not provide evidence about a real seller's item.

## Connected components

| Component | Connection and role in this local application |
| --- | --- |
| Streamlit UI | Calls the API over HTTP using the entered owner token |
| API and background workers | Save and advance purchase goals, serve evidence and coordinate retrieval and photo inspection |
| PostgreSQL | Stores goal state and durable workflow records; API readiness checks a real database connection |
| RAG service | Receives API retrieval requests and runs the frozen embedding/retrieval pipeline |
| Qdrant | Stores the RAG vectors; the initialization service creates or verifies the index before RAG becomes ready |
| Vision service | Receives uploaded images through the API and runs the frozen ResNet checkpoint |
| Persistent Docker volumes | Keep the database, original photos, retrieval files and vector index across ordinary restarts |

The local catalogue and goal/investigation planning responses are **fixed demo
fixtures**. The UI labels the demo, and downloaded photos are explicitly examples.
Vision inference, reference retrieval, HTTP transport, authentication, PostgreSQL
and photo storage are real running components. This mode makes the integrated UI
reproducible without external credentials. It does not exercise a live LLM, live
marketplace search or seller messaging. Existing real-provider configuration is
documented in [cloud release](cloud-release.md) and [Vertex LLM](llm-vertex.md);
no paid-provider or seller actions are started by `make demo`.

## Automated acceptance

```sh
make e2e
```

This separate verification command requires `uv`, installs the locked Playwright
environment and Chromium, starts its own isolated copy of the same complete stack,
runs browser and HTTP tests, and cleans up its own containers and volumes. It does
not remove the ordinary demo's data. This is verification; it is not a prerequisite
for launching the application.

The browser suite covers the full purchase flow, exact sample-download bytes,
photo inference, validation and owner isolation, failed Vision/RAG recovery,
duplicate/stale requests and persistence after restarting the stack. Any failure,
error or skip fails browser acceptance. Reports, screenshots, traces and service
logs are saved under `test/output/ci/e2e/` and uploaded by GitHub Actions.
See [test scope and commands](../test/README.md#continuous-integration).

CI runs lint, API coverage (minimum 50%), service tests, four container builds and
the browser acceptance on every branch push and pull request. A push triggers CI
for the pushed revision; commits kept only on a laptop cannot trigger GitHub
Actions. A newer push may cancel an older in-progress run on the same branch.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Unsure whether Docker is usable | Run `make demo-doctor`; it only checks Docker and creates no demo state |
| Docker Engine is unavailable | Start Docker Desktop or Docker Engine, then retry `make demo` |
| Docker socket access is denied | Run from a terminal/session authorized to access Docker; restarting Docker does not change the current process's permissions |
| Compose is missing | Install/update Docker Compose v2 or later |
| A default port is occupied | Use `python3 scripts/run_local.py up --app-port 0 --api-port 0`; open the printed URL |
| First build takes time | Follow the printed build progress; initial model/image downloads need internet access |
| Startup or a service fails | Run `make demo-status` and `make demo-logs`; fix the reported problem and retry |
| Need to stop the demo | Run `make demo-stop`; stored data and generated credentials are retained |

Only the UI and API publish host ports, bound to loopback. Generated tokens and
database credentials stay in private ignored files under `.cache/local/ibb-local/`;
do not commit or share that directory. Starting again reuses the same credentials.
