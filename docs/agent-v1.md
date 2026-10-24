# Purchase agent V1

V1 behavior is retained in [Agent V2](agent-v2.md), which adds optional PostgreSQL/GCS persistence, durable attempts and migration/recovery tooling.

V1 adds an event-driven purchase lifecycle to the existing listing, OCR and requirement-assessment services. It runs without an LLM key. Automatic evidence processing and action selection use explicit offline rules until a model provider is configured.

## Run the offline lifecycle

From the repository root:

```sh
uv run --project services/api --locked python scripts/agent_demo.py
```

The demo uses staged seller messages and a bundled battery screenshot. It creates a purchase task, prepares one seller request, records a simulated send, accepts a photo without asking the buyer for image metadata, runs real local OCR, produces a recommendation, processes a later seller update, and closes the task on the buyer's decision. Model calls and model budget consumption must both be zero. Add `--storage-root data/runtime/agent-demo` to retain its database and audit.

The later seller update changes the active seller declaration from 92% to 87%. The earlier 92% image remains in the evidence ledger. Any remaining image/declaration discrepancy keeps the recommendation unresolved rather than concealing a conflicting observation.

## Start the Dashboard with the embedded worker

Terminal 1, in the repository root:

```sh
PYTHONPATH=services/api/src:. LLM_PROVIDER=offline AGENT_EMBEDDED_WORKER=1 \
RAG_URL=http://127.0.0.1:9 VISION_URL=http://127.0.0.1:9 \
uv run --project services/api --locked uvicorn inspectbeforebuy_api.main:app --host 127.0.0.1 --port 8000
```

Terminal 2:

```sh
API_URL=http://127.0.0.1:8000 \
uv run --project services/app --locked streamlit run services/app/src/inspectbeforebuy_app/main.py
```

The first command intentionally runs without the optional RAG and Vision services. Their absence remains visible; no missing model output is fabricated. To use those services, supply their actual URLs. Compose instead starts `agent-worker` separately and shares the existing runtime volume. Do not also enable its embedded worker for the API.

## Lifecycle and triggers

`run_id` identifies the entire single-listing purchase task. Its lifecycle is `OPEN`, `PURCHASED`, `DECLINED` or `CANCELLED`. A recommendation is an immutable result version while the task remains open. Changing requirements and adding evidence keep the same task; reopening is explicit.

`execution_id` identifies a short, leased worker execution. Domain changes and their queued wake-up events are committed in the same database transaction. Multiple queued events for a case can be coalesced into one execution. Events remain individually inspectable. The worker loads the newest committed case snapshot and checks both the lease generation and case revision before publishing.

Creating a listing, importing eBay data, recording a send, adding a reply, updating requirements, linking a buyer profile, completing visual review and applying an image inspection all wake the task. Dashboard GET requests do not create work or call a model. New evidence marks the old recommendation out of date immediately. Closed tasks archive incoming evidence without running another review; reopening wakes the same task.

Pending tasks are independent rows in the task projection, each with an owner and scope. `seller_reply` and `screen_review` can coexist. Receiving one party's answer advances the affected checks while preserving the other wait. A decisive required failure removes unnecessary further review and moves to the buyer's purchase decision.

## Automatic work and the buyer boundary

The executor performs source reading, bounded gallery inspection, OCR retries with automatic settings-page detection, offered-unit evidence qualification, natural seller-update handling, assessment, action selection, draft assembly and final verification. It reuses prior OCR and batches up to three seller questions and two photo types. All device conclusions continue to come from assessment rules.

A clear, admissible OCR reading is accepted automatically. An applicable photo supplied in a single-unit seller conversation establishes an attributable seller assertion of association, with its source retained. Batch inventory, sample images and ambiguous association retain their evidence limitations. This does not authenticate the physical device independently.

Unambiguous current seller answers can supersede earlier seller declarations in the same case, including a bare percentage answering a battery question. Historical, conditional and other-device language cannot do so. Seller text never supersedes image observations. Old sources remain available in the audit.

Only three categories reach the buyer: transfer a prepared message until a sending connector exists, make an indispensable consolidated visual check, and record the purchase outcome. Front-photo type can be proposed from the seller's requested-photo context; coverage is not inferred from that context. The visual-check choices explicitly include `cannot_judge`, which leaves the fact unresolved and prevents repeated requests to review the same image.

The current uncalibrated crack classifier remains a provisional image signal. Automatic positive screen certification requires a separately validated evidence policy and is outside V1.

## Model providers

The shared `JsonModel` boundary supports `offline`, `openai`, `deepseek` and `openai_compatible`. Both the existing optional seller extractor and the purchase action planner use this boundary. The new evidence-ingestion endpoint initially uses rule extraction; its worker automatically handles the supported current-update patterns. Broad semantic extraction remains a later quality extension.

Example configuration for later use, in an untracked local `.env`:

```dotenv
LLM_PROVIDER=deepseek
LLM_MODEL=YOUR_CHOSEN_MODEL_ID
DEEPSEEK_API_KEY=YOUR_KEY
LLM_JSON_MODE=1
```

For OpenAI, use `LLM_PROVIDER=openai` and `OPENAI_API_KEY`. A custom compatible service uses `LLM_PROVIDER=openai_compatible`, `LLM_BASE_URL` and `LLM_API_KEY`. Base URLs include any required API prefix; the adapter appends `/chat/completions`. Model IDs are always configurable. No temperature or reasoning-mode parameter is imposed on all model families. JSON mode can be disabled for providers that do not support that parameter; the response still must parse as valid JSON and pass local validation.

Compose reads the root `.env`. Native `uv run` commands need `--env-file .env` to load it; remove the explicit `LLM_PROVIDER=offline` prefix when enabling a paid provider. Keep `AGENT_EMBEDDED_WORKER=1` for the native single-process worker setup. Custom compatible endpoints require their own `LLM_API_KEY`; an OpenAI key is not silently reused for an unrelated endpoint.

Missing configuration, invalid JSON, unknown actions, output truncation, timeouts and upstream errors cause a recorded rules fallback. A model cannot set device facts, modify requirements, send a message, approve evidence or close the purchase task. Real provider access, model quality and actual prices require validation after credentials are supplied.

Model requests reserve `LLM_CALL_COST_CEILING_USD` against the task's $1 budget and 20-call limit. Unknown request outcomes keep that reservation consumed. This is conservative configured accounting, not a measured billing guarantee: calibrate the per-call ceiling against the chosen model, input sizes and output limit before enabling paid calls. The offline path consumes no reservation. `reserved_cost_usd` is not presented as actual invoiced cost.

## Persistence and audit

V1 deliberately reuses the existing SQLite WAL database on one host. It adds `agent_runs`, `agent_events`, `agent_jobs`, `agent_results` and `agent_audit`; attachments remain in the existing content-addressed store. It supports a separate worker process sharing the runtime volume and recovery of expired leases. Network, model and OCR calls occur outside case-write transactions. Run closure fences in-flight workers. Result publication, any domain mutation, checkpoint and job completion commit atomically.

Every tool records its logical call key, attempt, execution generation, input and result. Model calls retain sent messages, safe model configuration, output, usage and provider request ID when available. Credentials are excluded. The trace endpoint returns all event, call and result versions. This is application audit, not sampled telemetry.

This storage configuration is for the native/single-host prototype. PostgreSQL migration, GCS artifact storage, multi-host deployment, tenant authorization and capacity/fairness limits remain explicit deployment work. Do not mount the SQLite file across independent Kubernetes nodes or describe this V1 as a multi-tenant production deployment.

## API entry points

| Endpoint | Purpose |
| --- | --- |
| `POST /agent/runs` | Start an existing tracker or explicitly schedule a retry |
| `GET /agent/trackers/{tracker_id}` | Read the task projection without scheduling work |
| `GET /agent/runs/{run_id}` | Read lifecycle, current result, freshness and pending tasks |
| `GET /agent/runs/{run_id}/trace` | Read persisted events, tool calls and result versions |
| `POST /agent/runs/{run_id}/evidence` | Accept requested or unsolicited seller evidence and atomically queue work |
| `POST /agent/runs/{run_id}/human-response` | Complete the specifically scoped visual task |
| `POST /agent/runs/{run_id}/decision` | Record purchase, decline, cancellation or reopening |
| `GET /agent/capabilities` | Inspect the active provider mode and runtime capabilities |

Mutation requests use event IDs and expected revisions. Tracker mutations use the tracker revision; lifecycle decisions use the run revision. Reusing an event ID with different content is rejected. No endpoint sends seller messages or places orders.

## Evaluation and next stages

The unit suite replays time-ordered episodes for six-criterion completion, natural seller updates, automatic OCR/association, concurrent waits, response order, inability to judge, immediate recommendation invalidation, requirement changes, closure/reopening, lease recovery, stale-worker fencing, plan rejection and budget fallback. Provider contracts use mocked HTTP transports rather than paid calls. Synthetic text images verify workflow and OCR integration; they do not measure real-world visual accuracy.

Next compare the rule baseline and model planner on the same prefix-by-prefix event episodes, tool set and budgets. Freeze gold requirement outcomes, acceptable next actions, necessary human checks and the correct stopping point before running either system. Report case-level false recommendations, coverage, unresolved cases, repeated questions, buyer actions, seller requests, per-task cost, active latency and external wait time separately. Keep real source/device groups separate across development and evaluation, and do not expose later replies to earlier decisions.

The next deployment stage is PostgreSQL/GCS persistence and multi-worker failure testing. Subsequent product stages add cross-listing comparison under a shared purchase goal and verified message connectors. A conflict subagent stays disabled until an ablation demonstrates a benefit.
