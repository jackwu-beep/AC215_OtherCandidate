# Goal working memory

Latest native verification (prior implementation): the five-request native correction campaign passed on implementation commit `b8c6153`. All five role calls succeeded and their exact consumed memory snapshots were audited. The earlier failed three-request run below remains part of the history. See [the current evidence](evidence/goal-working-memory-v2-20261102.json). Full real-market quality and hosted multi-day acceptance remain pending.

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

The authorized native run used all three requests. The coordinator and reviewer succeeded; the planner timed out after ninety seconds and remains UNKNOWN. Although the controlled recommendation and price-withdrawal behavior occurred, the original checker incorrectly accepted attempt counts as completed role calls. The original report is retained for audit, and the corrected outcome is FAILED. The controller fallback that advanced a timed-out planner to review has been blocked. Acceptance now requires exactly one successful receipt per role, no unresolved provider outcomes, and native origin for a native campaign. Offline fault injection verifies that a planner timeout stops before review and recommendation. At that checkpoint these repairs had not had another native-model run and both authorized ledgers were exhausted; the later successful campaign below used a separately approved five-request ledger. Details: `docs/evidence/goal-working-memory-native-20261102/audited-report.json`.

## Five-request native correction acceptance

`scripts/check_goal_memory_five.py` freezes exactly one goal planner, one candidate planner and three independent reviewer requests. Failed and unknown attempts still count, with no automatic retries or allowance resets. The production worker and harness now use the same `goal_role_settings`: planner timeout defaults to 180 seconds unless explicitly overridden, with 4,096 maximum output tokens; the other roles retain their own configurations. Planner instructions require concise changes while still checking the full buyer intent and material risks outside the existing checklist. Historical planner-v4 receipts remain recognized so an unresolved earlier dispatch cannot be bypassed by upgrading the prompt.

The new run succeeded with five fresh native calls, zero unresolved outcomes and zero cached-response substitutions. The planner completed in 2.860 seconds. After budget USD 200 became USD 180, the USD 160 candidate with supplied current-unit battery evidence of 93% was recommended and the USD 250 candidate remained excluded. Replacing the worker and explicitly correcting battery evidence to 87% withdrew the recommendation. A second worker replacement and explicit correction to 94% restored it, using the new source and treating both older observations as superseded. The corrections used reviewer calls only. Finally, a price refresh to USD 190 withdrew the recommendation with zero additional model requests.

The receipt audit independently compared every actual prompt context to its immutable database snapshot, owner/goal scope, focused candidate and requirements revision. All five contained the current USD 180 budget. All 207 frozen source hashes still matched the tested implementation. The new ledger is 5/5 used, 0 remaining; the prior 30-request and one-request ledgers remain unchanged and exhausted. Provider responses reported 88,084 tokens; no dollar charge or cache saving has been verified from billing.

Controlled recall and precision were 1.0. The recall denominator is two positive checkpoints of the same controlled candidate, not two independent market samples. The supplied listings, physical observations and time remain fixtures even though the five decisions used the real model. The optional seller battery claim is absent in this explicit-correction scenario; conflicting independent-source behavior remains a separate offline acceptance case.

Final zero-model-cost regression: 1,025 total tests, 1,024 passed and one historical original-photo test skipped for its missing source asset. Built-image HTTP acceptance with real local PostgreSQL passed for three fixture identities, three goals and six cases, including memory and request-count retention across container replacement. These results do not establish real hosted identities, a multi-day soak or population recommendation quality.

Chinese asynchronous review materials include 40 real captured eBay listings, blank annotation sheets, clearly labelled rule-only screening, the five actual model outputs, Chinese step summaries and reviewer provenance. A human review and another agent's review can be recorded separately. A reviewer who has already seen system outputs can audit those outputs, but cannot supply blind gold labels for the same candidates. Missing same-unit physical evidence stays UNKNOWN. No completed independent real-market quality label set is claimed.

The read-only cloud preflight performed no model requests or resource creation. Authentication succeeded, but six required services were missing and resource reads returned 403. Deployment approval/admin prerequisites, real accounts, hosted recovery and multi-day operation remain open gates. Full evidence: [native report](evidence/goal-working-memory-v2-20261102/native-report.json), [receipt audit](evidence/goal-working-memory-v2-20261102/receipt-audit.json), [cloud preflight](evidence/goal-working-memory-v2-20261102/cloud-preflight.json). [Open the Chinese review package](evidence/goal-working-memory-v2-20261102/chinese-review/00_中文评审说明.html).


## Candidate review feedback

The current decision-board update adds explicit per-listing rejection, scoped rejection rules, meaningful custom notes, reversible preferences and Dive deeper intent to the shared goal context. These are user feedback, not device evidence or cross-user preferences. Deterministic filtering excludes user-rejected options from recommendation and cancels their pending work; late replies are retained without automatically restarting investigation. All roles can read the same owner/goal-scoped feedback on their next request. See [the decision workflow](decision-board-workflow.md) for the UI, remote seller evidence path, routing and billing boundaries. This newer implementation has zero-model-cost regression and local HTTP/browser verification; it has not received a new native-model acceptance run. The five-request native evidence above remains bound to its original freeze.
