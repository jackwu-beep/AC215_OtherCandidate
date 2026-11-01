# Agent observability and deployed journey acceptance

The current local deployment now includes full state history, automatic backups,
log rotation and an independent worker watchdog. Its database uses a Docker
native volume; follow [the newer durability guide](runtime-durability.md) for
current storage locations and policies. The acceptance below describes the
earlier November 1 deployment and its preserved evidence.

Implemented and tested on November 1, 2026 at source revision
`024997018d253dbf16690814c2e23d060dc28ad3`. See the
[acceptance record](evidence/ms3-observability-20261101.json).

## What is monitored

API and worker processes emit structured JSON to stdout/stderr. Each event has
UTC timestamp, severity, service, `code_ref` and `revision_name`. HTTP completion
includes a generated or validated `request_id`, route template, method, status,
duration and exception type. Responses return `X-Request-ID`.

Queued jobs persist `origin_request_id`, trace context and enqueue time. Worker
events bind case ID, revision, job ID and generation; tools inherit context across
threads. `job.started` reports queue delay, `job.finished` processing duration.
Seller waiting time is not reported as model or worker processing time.
Message approval, send, receive and result invalidation have distinct events.
Native SQLite audit/receipts remain the detailed, private execution record.

| Question | Fields and records |
|---|---|
| Which request started this investigation? | `case.created`, `request_id`, persisted job `origin_request_id` |
| Which process and source version executed it? | `service`, `code_ref`, `revision_name`, `job_id`, `generation` |
| Where did time go? | HTTP/tool/model `duration_ms`, job `queue_ms`, persisted start/finish timestamps |
| Did a provider request actually leave the process? | `model.dispatched`, unique `model_call_id`, explicit `origin`, `dispatched` |
| Did the application accept the response? | Provider completion/error and separate native receipt acceptance |
| What was used? | `provider_request_id`, prompt/completion/total token fields and per-field unknown counts |
| Why did execution fail or wait? | Error code/type, job/case status, inbox/outbox status, expired leases |

One budget reservation is not proof of a network dispatch. A timed-out dispatch
remains charged against the request allowance, with usage unknown if unavailable.
Malformed or truncated responses preserve any provider request ID and usage;
their content cannot become an accepted decision merely because it was billed.
Fixture completions, cached tool calls and response revalidation are separate
from new provider requests. Historical rows without dispatch metadata remain
unknown. Known token subtotals are not a GCP billing reconciliation.

`monitor_agent.py` opens the existing SQLite database in read-only mode. It does
not initialize or migrate a workspace and does not invoke a model:

```sh
python scripts/monitor_agent.py --root /path/to/runtime
python scripts/monitor_agent.py --root /path/to/runtime --case-id inv_CASE_ID
python scripts/monitor_agent.py --root /path/to/runtime --budget /path/to/provider.sqlite3
```

The optional budget path enables physical reservation/dispatch accounting. Without
it, the snapshot uses native receipts; it is not a complete ledger of every
historical failed attempt. Workspace mode includes old records; per-case mode
avoids mixing them with a new acceptance run. The CLI currently supports SQLite,
not PostgreSQL reporting or a hosted dashboard. Model adapter instrumentation
also applies to older callers, but cross-process case correlation is demonstrated
for the current Investigator path, not every historical Agent implementation.

## Privacy and failures

Logs use an explicit field allowlist. They exclude message/prompt bodies, evidence
text, credentials, raw query strings, authorization headers and raw exception
messages. Uvicorn access logs are disabled; framework error formatting retains
exception type without serializing private error text. Detailed traces can contain
private inputs and must remain in protected storage, separate from cloud logs.
Restrict access to case identifiers and operational metadata as well.

Tests exercise simultaneous request/job contexts, child threads, 422 and 500
responses, authentication failure before dispatch, provider errors/timeouts,
partial and missing usage, invalid JSON, token truncation, exhausted budgets,
logging failure and read-only reporting. A deployed query/header/body marker was
absent from API/worker logs; seven browser-journey jobs were correlated back to
their HTTP origin and timed tool executions.

## Reproduce the isolated local deployment

This is a loopback-only Docker acceptance environment, not Cloud Run. It runs an
API, a separate worker and the App with an isolated persistent bind directory.
It passes no real eBay or model credentials. The fixture mode refuses live-model
configuration, non-simulated cases and real listing imports. Keep these flags out
of real-user deployments.

```sh
export IBB_CODE_REF=024997018d253dbf16690814c2e23d060dc28ad3
export IBB_STAGING_RUNTIME="$PWD/test/output/my-ms3-staging/runtime"
export IBB_RUNTIME_UID="$(id -u)"
export IBB_RUNTIME_GID="$(id -g)"
mkdir -p "$IBB_STAGING_RUNTIME"
docker compose -f config/compose.staging.yaml build api app
docker compose -f config/compose.staging.yaml up -d --no-build --pull never --wait
python scripts/check_deployed_journeys.py \
  --api http://127.0.0.1:18080 --expected-code-ref "$IBB_CODE_REF" \
  --output test/output/my-ms3-staging/journeys
docker compose -f config/compose.staging.yaml logs --no-color api worker
```

Open `http://127.0.0.1:18501`. The driver refuses to overwrite an existing evidence
directory and checks the deployed source reference before creating cases. For
browser acceptance, cases were seeded through the public API, then all message
approvals, simulated sends and final decisions were exercised in the actual UI.
Screenshots are in [the evidence folder](evidence/ms3-observability-20261101/).
Shareable synthetic request/response mutations, stage snapshots, complete native
traces and inbox/outbox receipts are saved in its
[api-journeys folder](evidence/ms3-observability-20261101/api-journeys/).
Repeated polling responses and full test/build logs remain in the ignored local
evidence directory, with hashes in the acceptance record.

| Path | Observed result |
|---|---|
| Purchase | Missing evidence → approved simulated question → seller 92 + observation 92 → suitable → UI records PURCHASED |
| Decline | Missing evidence → approved simulated question → seller 87 + observation 87 → unsuitable → UI records DECLINED |
| Clarify and continue | Seller 88 + observation 92 retained as conflict → no purchase action → new approved clarification → second reply/observation 92 → suitable, OPEN for buyer decision |

All products, seller replies, observations and model outputs here are deterministic
fixtures. Observations are typed simulated evidence, **not actual OCR or Vision
results**. The runtime HTTP, persistent queue, worker, inbox/outbox, reassessment
and UI transitions are real application execution. No platform send, order,
payment or fresh DeepSeek request occurred. Restarting the deployed worker and
subsequent idle reads left case state, trace and messages unchanged. This clean
restart complements unit fault-injection tests; it is not a cloud outage test.

## Cloud status and planned log access

Cloud Run service listing returned `SERVICE_DISABLED` for `run.googleapis.com`
in project `ac215-508614`. Automatic approval review rejected the proposed API
enablement before execution because modifying that educational project's cloud
configuration was not approved for this phase. No service or Cloud Logging sink
was created; cloud ingestion, TF access, cloud persistence and cloud journeys
remain unverified. Do not claim that JSON output alone demonstrates cloud monitoring.

Once an approved deployment exists, stdout JSON is intended for Cloud Logging.
The formatter supports `logging.googleapis.com/trace` when the supplied trace ID
and project are valid. These are **query templates, not verified deployed queries**:

```text
resource.type="cloud_run_revision"
jsonPayload.case_id="inv_CASE_ID"

jsonPayload.origin_request_id="REQUEST_ID"

severity>=ERROR
jsonPayload.event="job.failed"

jsonPayload.event="model.completed"
jsonPayload.origin="live_provider"
```

Provision Cloud Run, persistent storage and worker execution/access deliberately;
do not copy a continuously running SQLite Docker worker into an ephemeral service
and call it durable. Cloud alarms, dashboards and log retention/IAM still need
deployment-level acceptance.
