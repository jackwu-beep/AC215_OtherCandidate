# Purchase goals prototype

Development branch: `agent-scratch`, based on `f7cf7b7`.

## Delivery checkpoints

1. Persist owner-scoped goals, events, candidate links, independent requirement revisions, bounded jobs and shared request reservations. Test replay, updates, closure, concurrency and recovery without providers.
2. Add a bounded goal planner and eBay discovery adapter. Preserve explicit requirements and unknown candidates. Reuse the existing Investigator with one-request execution checkpoints. Test discovery, candidate identity, positive recall and stale-result fencing.
3. Expose an isolated authenticated goal API and a unified Investigate workspace. Do not expose unscoped legacy routes through the multi-user service. Test every read/write with two owners, including candidate evidence and trace.
4. Add scoped preference memory, explicit changes, durable notifications and a code-driven watchdog. Test overrides, revision invalidation, deadlines, repeated events, quiet waiting and closure.
5. Package local concurrent workers and a Cloud Run task handler, scheduler dispatcher, PostgreSQL/GCS configuration and deployment instructions. Verify local HTTP/worker/browser journeys and real PostgreSQL where available. Deployment configuration is not a completed cloud deployment or a completed MS3 training pipeline.
6. Freeze the final code and live-test scenario before spending the five newly authorized provider requests. Keep one persistent hard-cap ledger, no automatic model retries, and unchanged raw receipts. Report before starting the paid checks. Never treat fixture responses, marketplace snapshots or typed observations as live seller/device validation.

## Runtime boundaries

One Investigate entry creates a durable goal. Category is input data, not a separate agent implementation. Goals own candidates and bounded work; workers claim short steps from a shared pool. A goal may outlive many worker instances.

```mermaid
flowchart TD
  UI[One Investigate workspace] --> API[Authenticated owner-scoped goal API]
  API --> G[Persistent purchase goals and preference snapshots]
  G --> Q[Durable jobs with leases and generation fences]
  Q --> W[Shared worker pool]
  W --> P[Goal planner: model options and search queries]
  W --> D[Marketplace search, detail and candidate ranking]
  W --> I[Candidate Investigator planner]
  I --> R[Independent read-only reviewer]
  R --> G
  M[Watchdog: deadlines, stalled work and listing freshness] --> G
  S[Explicit category-scoped preference memory] --> API
```

The coordinator is the goal API/service plus persisted scheduling policy. It routes updates to an identified goal, schedules bounded discovery/investigation steps, aggregates reviewed candidates and manages lifecycle, memory snapshots and shared budgets. It does not allocate a permanent process to each item. Local mode starts two workers; cloud admission permits at most four active steps globally, two per owner and two per goal. Goal planner, candidate planner and reviewer have separate instructions, response contracts and independently configurable model settings. The goal planner proposes searches; the reviewer has no tools or write authority. This persistent orchestration, independent verification and scoped memory make up the super-agent layer above the existing per-listing loop.

Requirements have their own revision. Progress does not invalidate unrelated candidate work. A requirement update immediately invalidates goal recommendations before child investigations are rebased. Case/goal/lease versions are checked before publishing and before external actions. Unknown prior provider outcomes block redispatch.

The initial public prototype is read/research only. Seller contact stays an unsent draft unless a separately owner-scoped connection and exact authorization are present. Never inherit a local shared buyer token. Payment is outside this prototype.

Private data is owner scoped. Authentication is server verified; request bodies cannot choose an owner. The secure goal app has separate routes from the backwards-compatible single-workspace API. Public product source caches may be shared, private evidence and recommendations may not.

## Acceptance

- Two owners and multiple goals share workers without data leakage or budget inflation
- Duplicate/reordered events and stale workers cannot publish current recommendations
- High-potential candidates remain investigable when evidence is missing
- Positive evidence can yield a reviewed recommendation; adverse evidence revokes it immediately
- Waiting/GET/watchdog scans do not call a model without a new actionable event
- Deadline, cancellation and exhausted budgets stop automatic work
- Traces keep role, version, usage and request identity; logs exclude private text and credentials
- Five real requests are reserved for final acceptance, not debugging
- Course training, pipeline, hosted API and cloud log evidence are reported independently

## Reproduction and final evidence

`scripts/check_purchase_goals.py --root NEW_DIRECTORY` runs 30 offline API/worker journeys covering 10 owners and 90 candidates. It freezes the gold worlds before execution and counts missed positives and unsafe recommendations separately. It is a deterministic policy regression, not a live-model or population-recall benchmark.

`scripts/check_purchase_goals_live.py` supports prepare/preflight/run, immutable source/input hashes, raw provider response capture and a persistent five-request cap. Preflight reads a public manufacturer page without model inference. Candidate prices and physical inspection facts remain simulated. `scripts/check_purchase_goals_followup.py` uses only the remaining allowance in that same ledger; it cannot reset or expand the allowance.

The initial live journey passed with four requests: one goal planner, two candidate planners and one independent positive review; the failed hard battery criterion rejected the negative directly. The fifth request audited a new positive inspection and returned REVISE. The candidate remained unapproved; no sixth request was sent under that allowance. The misleading evidence-attribute label and seller-path provenance were clarified after inspecting that packet, and review revision reasons are now visible in the UI.

The user then authorized two additional requests. `scripts/check_purchase_goal_review_live.py` exercised the actual candidate planner and reviewer against a superseding inspection. The reviewer returned APPROVE, explicitly recognizing observation support and excluding the superseded observation. The controller still blocked publication because a redundant assertion misquoted `93%` as `93 percent`. That raw end-to-end run remains recorded as failed. The final deterministic fix discards this malformed duplicate only when the same numeric value is already present in an eligible, current, exact-subject observation or buyer confirmation and the full source quote independently validates. It writes no replacement assertion. Other invalid proposals retain their existing handling.

`scripts/replay_purchase_goal_review.py` verifies that the frozen world is unchanged and reuses those exact two native responses against the final controller. The complete API/worker/reviewer/recommendation replay passes with zero additional provider requests. Native and replay results remain separate: seven real requests were authorized and spent in total; there was no fresh paid call after this last controller fix. Population recall, real physical inspection and cloud deployment remain unclaimed.

See [the acceptance report](evidence/purchase-goals-20261101.json) for exact results and [deployment boundaries](purchase-goals-deployment.md) for cloud/MS3 work that has not been executed.
