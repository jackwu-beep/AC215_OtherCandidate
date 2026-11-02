# Goal working memory

An open goal has durable working memory immediately, without a purchase, a closed goal or user-written experience feedback. Cross-goal experiences remain a separate feature. Workers share the database, not a permanently running model session.

`GoalWorkspace` reconstructs a bounded structured context from the current owner-scoped goal, all saved candidates, investigation records, user-change events, search receipts and communication receipts. It contains the current requirements and strategy, candidate states and exclusion/blocking reasons, historical conclusions, pending and earlier questions, remaining allowances and applicable next steps. All forty saved candidates remain represented; bounded question/blocker excerpts expose their original totals. Full records are retained. The summary is never a device-evidence source, user instruction or message/purchase authorization.

Every coordinator, candidate planner and reviewer call receives this context. Candidate roles identify their focus candidate. A content-addressed context snapshot is persisted when used for model reasoning; both the goal-level and investigation-level request receipts record its ID. Source input revisions remain explicit. A worker replacement reconstructs current memory from the database. Loading or presenting memory uses no model call. User views do not create context snapshots on every poll.

```mermaid
flowchart TD
    D[(Goals, candidates, investigations, events and deliveries)] --> M[GoalWorkspace: scoped structured context]
    M --> G[Goal planner]
    M --> P[Candidate planner]
    M --> R[Independent reviewer]
    G --> S[(Immutable context snapshots and request receipts)]
    P --> S
    R --> S
    S --> A[Owner-scoped audit and history]
```

The current context is available at `GET /v1/goals/{goal_id}/working-memory`. A consumed historical context is available at `GET /v1/goals/{goal_id}/working-memory/{context_id}` and is explicitly marked historical. Both routes check the owner and goal. There is no arbitrary memory-write endpoint. The UI exposes “What this purchase remembers” independently of past-purchase experiences.

Goal and case locks serialize context reconstruction against participating goal/case writers. Immutable snapshots prevent competing workers from overwriting one shared prose summary. The existing requirement-revision, candidate-version and lease-generation checks still control result application. Navigation context can change as sibling investigations progress; it does not invalidate an otherwise unchanged offered-unit evidence review or authorize a saved response against changed requirements.

Evidence updates and requirement rebases archive pending questions before replacing the task list. Question signatures bind the offered unit, relevant criteria, relevant current evidence and declined paths. A renamed or rephrased question does not bypass an unanswered equivalent request; unrelated storage evidence does not erase a sent battery question. Changed criteria, relevant new evidence or an actual reply can change the question state. Already supported facts cannot trigger another seller/human inspection request. Owner-scoped outbox receipts preserve sent, unknown and replied states; an unknown send is never an automatic retry. A sufficient reviewed option can still be compared without waiting for an unnecessary reply.

## Verification matrix

| Scenario | Required observable behavior | Check |
|---|---|---|
| Goal is still open, nothing purchased | Requirements and progress are readable; no feedback required | Offline contract/service test |
| Fresh calls from all three roles | Each actual prompt contains the correct goal/focus/version; its receipt resolves to the same persisted snapshot | Offline captured calls; frozen native campaign |
| Candidate A rejected, B remains worthwhile | Replanning sees A's reason and retains B; no redundant investigation admission | Offline policy journey; frozen native campaign |
| Worker replaced or concurrent readers | State and consumed snapshots survive; immutable IDs are not overwritten; allowances remain monotonic | SQLite/PostgreSQL tests and container HTTP replacement |
| Fourteen days pass | History remains, old listing prices require refresh, no extra allowance appears | Accelerated-time test, not a real fourteen-day soak |
| User lowers the budget | New instructions govern; old approvals are historical; unsuitable or stale options cannot reappear | Offline journey and frozen native campaign |
| Storage evidence arrives while battery reply is pending | The sent battery question remains remembered and is not asked again under different wording | Mock-connector service test |
| Battery evidence arrives and passes | Waiting ends; the good option is recommended; no repeated inspection request | Positive recall service test |
| Send result is unknown | State survives; no new question authorizes a resend | Fault test with mock connector |
| Wrong user, goal or unit | Reads fail or remain scoped; sibling summary cannot support a device assertion | API isolation and attempted unsupported write-back |
| All forty candidates exceed a small investigation allowance | All remain in memory; uninvestigated candidates are explicit | Offline capacity test |
| Closed goal | History remains readable, active next steps stop | Offline lifecycle test |
| SQLite migration and PostgreSQL deployment | Contexts, source history, request counts and owner fences survive | Migration tests and actual local PostgreSQL |

The built-image HTTP acceptance uses three fixture identities and real local PostgreSQL. It verifies unattended background progression and replacement recovery without a browser client. One goal receives two unit-specific inspections over HTTP: battery 93% must produce a reviewed recommendation, while 87% must fail the 90% requirement. All three model roles and their consumed memory snapshots are checked. Recommendations, exclusions, memory and counters survive container replacement. This is online service verification with simulated models, not native-model quality or deployed real-account acceptance.

## Native campaign boundary

`scripts/check_goal_working_memory_live.py` has a hard three-request ceiling: one coordinator, one planner and one independent reviewer. Setup restores a controlled goal with saved history and unit observations using fixtures, then lowers the budget from USD 200 to USD 180. The USD 160 option must still be recommended; a USD 250 option must remain excluded. A later USD 190 price must withdraw the positive option without another model request. Report positive recall and precision on this controlled pool, and verify the memory snapshot actually consumed by each native role. Passing this campaign does not establish population recall, camera quality or multi-week hosted operation.

Before live dispatch, freeze all source hashes, inputs, role configurations, exact request caps and current ledger usage. At the original freeze, 28 of 30 requests were used. The user approved one additional request, combined with the two reserved requests. Native mode refuses to create or spend an extra allowance without explicit approval. There are no automatic retries; failed/unknown requests remain charged and the campaign runtime cannot be silently restarted. The source/code freeze must be regenerated in a new folder after a code change. Full live-market quality, real users and a hosted multi-day soak remain separate acceptance gates.

The authorized native run used all three requests. The coordinator and reviewer succeeded; the planner timed out after ninety seconds and remains UNKNOWN. Although the controlled recommendation and price-withdrawal behavior occurred, the original checker incorrectly accepted attempt counts as completed role calls. The original report is retained for audit, and the corrected outcome is FAILED. The controller fallback that advanced a timed-out planner to review has been blocked. Acceptance now requires exactly one successful receipt per role, no unresolved provider outcomes, and native origin for a native campaign. Offline fault injection verifies that a planner timeout stops before review and recommendation. These repairs have not had another native-model run; both authorized ledgers are exhausted. Details: `docs/evidence/goal-working-memory-native-20261102/audited-report.json`.
