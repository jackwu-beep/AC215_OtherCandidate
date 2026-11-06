# InspectBeforeBuy

A purchase assistant for used electronics. Describe what you want, see actual eBay candidates, investigate the evidence, compare options, and open the exact listing when ready to decide.

**Development branch: `agent-scratch`. Current status: a working local prototype with bounded real-market checks, not a production launch or a completed Milestone 3 submission.**

Taking over development? Start with the [中文交接说明](docs/HANDOFF.md), then the [known issues and acceptance backlog](docs/KNOWN_ISSUES.md). These documents supersede older implementation-status checklists; historical evidence remains unchanged.

## What works

- Optional budgets and decision deadlines; editable product, storage/RAM, battery, shutter and price conditions, including strict/inclusive comparisons and closed ranges.
- Real eBay search, listing photos, prices and exact-variant links. Candidates appear before deeper investigation; progress and findings update on the same board.
- Automatic listing assessment. Unambiguous advertised metadata such as 256GB can satisfy a matching specification condition. Conflicting/unselected variants stay unresolved. Seller claims do not become physical-device observations.
- Background candidate investigations, unsent evidence questions, explicit evidence corrections and an independent reviewer role before purchase eligibility.
- A side-by-side comparison table, multi-reason rejection, custom notes and explicit goal-scoped feedback. Wi-Fi-only operation and a missing SIM tray are disclosed trade-offs until the user's requirements or feedback rule them out.
- Durable goals, shared goal working memory, reusable preferences and separate experience records. Multiple goals/users share workers while retaining scoped state, budgets and receipts.
- Edit, pause, stop and archive a purchase goal. Open the original listing through a recorded redirect; a visit is not a purchase confirmation.

Default per-goal limits are **40 detail reads, 8 distinct deep investigations, 2 concurrent investigations and 24 shared model requests**. Detail reads include freshness reservations. These are ceilings, not a promise to fully investigate every search result. Waiting releases execution capacity; it does not refund model or lifetime admission usage.

## How the agent works

```mermaid
flowchart TB
    POOL["Shared worker pool"]
    POOL --> GOAL_PLANNER["Goal Planner · LLM<br/>Product selection and search strategy"]
    POOL --> DISCOVERY["Search, read listing details<br/>and rank candidates"]
    POOL --> PLANNER["Candidate Planner · LLM<br/>Plan and advance the investigation"]
    USER["User input<br/>Text or confirmed speech transcript"] --> ENTRY["Unified Investigate entry"]
    ENTRY --> COORD["Goal Coordinator · code<br/>Identity, command routing, lifecycle and budgets"]
    MEMORY["Scoped preferences<br/>User / category / beneficiary"] --> COORD
    COORD --> GOALS[("Persistent goals and working memory<br/>Phone, camera and other purchase goals")]
    GOAL_PLANNER --> GOALS
    DISCOVERY --> GOALS
    PLANNER <--> TOOLS["Tool execution<br/>and evidence logging"]
    PLANNER --> REVIEWER["Independent Reviewer · LLM<br/>Read-only audit"]
    REVIEWER --> CONTROL["Deterministic Controller · code<br/>Validate evidence, revisions, price and review"]
    CONTROL --> GOALS
    CONTROL -->|REVISE: queue a correction| QUEUE
    GOALS --> WATCH["Watchdog · code policy<br/>Stalls, deadlines, freshness and recovery"]
    GOALS --> RESULTS["Recommendations, alternatives,<br/>missing evidence and stop reasons"]
    GOALS --> QUEUE[("Persistent task queue<br/>Revisions, leases and execution receipts")]
    WATCH --> QUEUE
    QUEUE -->|Asynchronously claim one short step| POOL
```

[PNG](docs/figures/agent-workflow-en.png) · [SVG](docs/figures/agent-workflow-en.svg) · [Editable Mermaid source](docs/figures/agent-workflow-en.mmd)

A goal is a saved long-running purchase objective. The code coordinator routes commands and manages lifecycle and budgets; shared workers claim short leased steps. Goal Planner, Candidate Planner and Reviewer have separate prompts, output contracts and independently configurable model settings. All three receive owner/goal-scoped working memory, with a candidate focus for investigation and review.

The reviewer has no tools or write authority. The controller validates and persists results; a REVISE outcome queues a bounded correction. Waiting and watchdog scans do not require model calls without a new actionable event. See [implementation](docs/purchase-goals-prototype.md), [working memory](docs/goal-working-memory.md) and [historical execution plan](docs/super-agent-execution-plan.md).

## Run a zero-provider demo

Requires Python **3.11**, [uv](https://docs.astral.sh/uv/) and two terminals. This demo uses labelled synthetic marketplace/model data, makes no paid model calls and does not send seller messages. It does not need Vision/RAG model assets.

```sh
git clone --branch agent-scratch https://github.com/jackwu-beep/AC215_OtherCandidate.git InspectBeforeBuy
cd InspectBeforeBuy
uv sync --locked --project services/api
uv sync --locked --project services/app
```

Terminal A, from the repository root:

```sh
export IBB_ENV_FILE=/dev/null
export LLM_PROVIDER=offline
export IBB_GOAL_AUTH_MODE=token
export IBB_DEMO_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export IBB_GOAL_USER_TOKENS="{\"teammate\":\"$IBB_DEMO_TOKEN\"}"
printf 'Local demo login token: %s\n' "$IBB_DEMO_TOKEN"
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/run_goals_fixture.py \
  --root test/output/team-demo --port 18090
```

Terminal B:

```sh
IBB_GOALS_UI=1 API_URL=http://127.0.0.1:18090 \
GOALS_PUBLIC_API_URL=http://127.0.0.1:18090 PYTHONPATH=services/app/src \
services/app/.venv/bin/streamlit run services/app/src/inspectbeforebuy_app/main.py \
  --server.address 127.0.0.1 --server.port 18590 --server.headless true \
  --browser.gatherUsageStats false
```

Open **http://127.0.0.1:18590**, enter Terminal A's generated token, and create a purchase goal. Demo listings and observations are synthetic; do not treat their links or recommendations as real buying advice. The API schema is at **http://127.0.0.1:18090/docs**.

## Run with real eBay listings

Use your private `.env` with eBay Production application credentials; see [deployment and authentication](docs/purchase-goals-deployment.md). Do not commit `.env`, buyer OAuth tokens or service-account files. Run one API configuration at a time on a given port.

```sh
unset IBB_ENV_FILE
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/run_live_purchase_goals.py \
  --root data/runtime/team-live --port 18090 \
  --ebay-http-limit 60 --model-call-limit 0
```

Export the same authentication settings as for the demo. The frontend command above is unchanged. With `--model-call-limit 0`, actual listings can load but model investigation is explicitly paused. To enable paid investigation, remove any demo-only `LLM_PROVIDER=offline` override, configure the provider and a finite allowance, choose `--analysis-goal-id` or `--all-goals`, and set a cost ceiling; do not reset or replace the persistent ledger to regain allowance. The guarded monetary estimate currently supports the configured Vertex DeepSeek Flash model only. [Model configuration](docs/llm-vertex.md) and [handoff instructions](docs/HANDOFF.md) explain the current trial settings.

The local trial settles successful requests using returned input/output usage at uncached prices; unfinished, failed or invalid-usage requests retain their full reservation. Original reservations and every attempted call remain in the ledger. `reserved_usd` is the historical reservation sum, while `committed_usd` controls the test ceiling; neither is a provider invoice. This trial wrapper is absent from the Cloud Run entry points. See [allowances and deployment readiness](docs/purchase-goals-deployment.md#allowances-and-deployment-readiness) and the [2026-11-06 real button test](docs/evidence/dive-deeper-20261106/verification.json).

For the PostgreSQL Docker goal workspace, configure private `IBB_GOAL_DB_PASSWORD` and `IBB_GOAL_USER_TOKENS`, then:

```sh
docker compose -f config/compose.goals.yaml up --build -d
```

This exposes UI **18590** and API **18090**; models default to offline. It is separate from the older `make run` stack on 8501/8000. See [setup](docs/setup.md) for that full Vision/RAG/Qdrant stack and its data assets. A shared token selects one shared identity; it neither merges databases nor demonstrates multi-user isolation. Use distinct private credentials for real users.

## Checks and evidence

Latest clean-clone shared regression with real **PostgreSQL 15.15**: **1,139 tests, 1,138 passed, 1 skipped, 0 errors/failures**. All **80 PostgreSQL-gated tests passed**; the only skip is the unavailable historical original photo4. Temporary schemas were cleaned up and the isolated database stopped. See [results and individual database test IDs](docs/evidence/postgres-regression-20261105/verification.json) and [reproduction commands](docs/postgres-tests.md). This is source/runtime verification, not a market-quality score.

The earlier no-database run skipped 80 PostgreSQL tests; that [historical record](docs/evidence/test-portability-20261105/verification.json) is preserved. Four hidden-file dependency errors were fixed: memory fixtures avoid live budget ledgers, and generalization baselines are committed with original-byte hashes. Runtime budget databases remain private and are not required for unit tests. Previously recorded separate service checks: App **34 passed**, API **6 passed**, **18 schemas current**.

Latest bounded real-listing check: **5 available matching candidates**, all with automatic first-pass investigation, 256GB satisfied, an explicit ≥90% battery-evidence question, and no repeated capacity request in either task bindings or displayed draft text. **6 new native model calls, estimated $0.0599028** from reported usage. Stored-response reconciliation afterwards added no model calls. No seller message or purchase occurred. [Result and screenshots](docs/evidence/automatic-listing-v1-20261103/验收说明.md).

The independent-review pilot has **0 PASS / 9 FAIL / 31 UNKNOWN** across 40 historical listings. It has no verified purchase-positive denominator: representative real-market recommendation Recall/Precision are **not established**. Controlled positive tests must not be presented as market Recall. See [reviewer records](docs/evidence/reviewer-handoff-20261103/README.md) and [quality backlog](docs/KNOWN_ISSUES.md).

For a focused, zero-model-cost workflow check after installing both service environments:

```sh
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest test.test_automatic_listing_assessment -v
```

This particular suite uses Streamlit's test runner; install the App's locked Streamlit/httpx dependencies into the disposable test environment too. Full cross-service test setup, optional PostgreSQL/Google-auth dependencies and separate service commands are in the [handoff runbook](docs/HANDOFF.md#零费用验证命令) and [test guide](test/README.md). Asset-dependent Vision/RAG, container, speech and hosted tests have additional prerequisites.

## Current gaps and next work

1. Fix the reproduced fallback-question limit when more than three requirements are simultaneously missing; the exact reproduction and acceptance are in [G01](docs/KNOWN_ISSUES.md#g01-同时缺失超过三个硬条件时兜底追问失败).
2. Finish the external-evidence path and real positive candidate pool. Automatic scraping cannot invent battery screenshots, unit identity, shutter count or undisclosed repairs. Listing-photo collection is not automatic visual inspection of every item.
3. Validate recommendation Recall/Precision, ranking/value regret and investigation allocation on independent labelled pools for phones and cameras; preserve why each positive was missed.
4. Deploy and verify real multi-user/background operation, account messaging, restore and cloud monitoring. Configuration and local/container acceptance are not hosted acceptance.
5. Complete voice acceptance, cross-goal lesson relevance, mobile/accessibility testing and the course training/serving/pipeline evidence with the responsible teammates.

The complete open/completed/blocked matrix is [KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md); recommended ownership and the first three work packages are in [HANDOFF.md](docs/HANDOFF.md).

## Repository and service layout

| Location | Responsibility |
| --- | --- |
| `contracts/` | Typed buyer requirements, goal/planner/reviewer decisions and generated schemas |
| `services/api/src/inspectbeforebuy_api/` | Goal scheduling, marketplace reads, evidence, memory, tools, eligibility, messaging and persistence |
| `services/app/src/inspectbeforebuy_app/` | Streamlit purchase board, conditions, comparison, evidence and goal controls |
| `services/vision/`, `services/rag/` | Separate image-model and retrieval services; training/data dependencies stay explicit |
| `scripts/` | Local guarded trials, evaluation, migration and deployment tools |
| `test/`, `services/*/tests/` | Shared workflow suites, service tests, frozen fixtures and fault/recovery checks |
| `config/` | Compose overlays and cloud configuration |
| `docs/evidence/` | Selected versioned reports/screenshots; raw runtime databases and credentials are excluded |

## Milestone 3

This project is for Harvard AC215. Continue this handoff on **`agent-scratch`**; merge into a submission branch only through the team's agreed review process. No merge into `milestone3` is part of this delivery.

The Vision training run/experiment record, hosted prediction API, automated ML pipeline, real Cloud Logging/TF access and final submission evidence still need team verification. An agent's runtime job graph does not satisfy the course ML-training pipeline requirement. Dates and submission rules must be checked against the course's current instructions.

<a id="submission-checklist"></a>
<a id="prepare-train-and-activate"></a>

Historical references: [MS2 report](docs/InspectBeforeBuy_MS2.md), [Vision baseline](docs/vision_baseline.md), [runtime durability](docs/runtime-durability.md), [observability](docs/observability.md). Historical reports preserve their original test counts and failures; use the handoff and latest dated evidence for current status.
