# Super agent execution plan

Status: proposed execution sequence, not implementation acceptance

Baseline: `agent-scratch` at `f35f05c`

## Delivery target

A trial user can state a used-phone purchase need, obtain concrete candidates, keep worthwhile but unverified options in investigation, receive a reviewed recommendation and alternatives, and record an external purchase or a truthful stop reason. Multiple goals and owners share workers without sharing private state or resetting budgets.

The first fully evaluated domain remains US fixed-price used phones. The same contracts and execution path continue to support other categories; that alone does not establish automatic-selection quality for cameras or computers.

Keep the existing FastAPI, Streamlit, persistence, worker pool and three model roles. Do not migrate frameworks or introduce a permanent process per goal. Each phase requires its own focused tests and a separate reviewable commit before moving on.

## Correct the limit interpretation first

The current `GoalLimits.investigations` counts distinct investigations admitted for a requirement revision. It is not an active-concurrency setting. The audit reproduction used an investigation limit of one: the second candidate remained uninvestigated because that allowance was exhausted, despite 21 model requests remaining. This demonstrates a product-policy and visibility gap; it does not justify silently bypassing the investigation limit.

Keep three limits distinct:

| Limit | Meaning | Release or reset |
|---|---|---|
| Active investigations | Work allowed in flight | A completed or waiting step releases execution capacity |
| Total candidate investigations | Maximum distinct candidates admitted under the goal allowance | Monotonic for the goal; a rejection does not refund a previously executed investigation |
| Model requests | Shared inference allowance across all roles and candidates | Consumed before dispatch; restarts, revised strategies and changed requirements do not reset it |

Existing goals retain their approved limits. A new or explicitly expanded goal may authorize more candidate investigations, but no worker may infer that authorization from unused model requests. Show each exhausted allowance separately. Requirement changes may re-evaluate existing candidates, but must not silently replenish a lifetime candidate allowance.

An illustrative new-goal allowance is two active investigations, six distinct candidate investigations and 24 model requests. This is a proposed configuration to evaluate, not a change to existing goals or a promised completion cost. One goal-planning call plus two calls per candidate would consume 13 requests; extra research and revisions can consume the remaining allowance. Six full investigations are not guaranteed within 24 requests.

## Phase 0: freeze scope, evidence and deployment prerequisites

- [ ] Preserve the current code, regression results, private data and original model receipts as baseline evidence
- [ ] Record the audit failure modes as development scenarios before implementation
- [ ] Separate development cases from 30 frozen acceptance goals, each with 20–40 candidate snapshots
- [ ] Freeze relevant hard requirements, valuable-candidate labels, current-unit evidence scopes, stop reasons and budgets; hidden gold never enters model context
- [ ] Record current candidate recall, actual investigation coverage, recommendation completion and necessary user actions on the same inputs
- [ ] Perform read-only cloud prerequisite checks early: enabled services, database/bucket/queue availability, runtime identities and TF login requirements
- [ ] Record cloud provisioning, training and prediction-service dependencies separately from the agent implementation

Pass condition: reproducible baseline, fixed scoring definitions and an explicit list of cloud dependencies. Missing cloud access must be visible before the final deployment phase. No paid model requests, seller sends or new cloud resources are authorized by this phase.

## Phase 1: complete bounded candidate progression

- [ ] Make active concurrency, total distinct investigations and shared model allowance explicit in scheduling and UI
- [ ] Schedule the next eligible candidate when active work finishes or waits and total authorization remains
- [ ] Keep rejected, unavailable and waiting candidates as history without treating them as running work
- [ ] Reserve reviewer capacity for work that still needs review, not permanently for completed deterministic rejections
- [ ] Keep admission and result application atomic; preserve case, requirement and lease-generation fencing
- [ ] Make budget exhaustion actionable: identify the exhausted limit and preserve promising uninvestigated candidates
- [ ] Support explicit allowance expansion only through a versioned user action, with event replay protection and global/user caps

Pass condition: with active capacity one and total candidate allowance two, a failed first candidate is followed by a second investigation; with total allowance one, it stops and explains the exact limit. Waiting A must not prevent B from progressing. Replays, restarts and requirement changes never increase approved allowances. No new model calls are needed to test these mechanisms.

## Phase 2: improve discovery, comparison and bounded strategy changes

- [ ] Preserve marketplace search pagination and immutable result snapshots within search and detail allowances
- [ ] Separate explicit hard exclusions, investigation priority and final recommendation eligibility
- [ ] Compare only compatible known facts, including model/capacity, delivered-price scope, condition and applicable user preferences
- [ ] Preserve unknown high-potential candidates; evidence completeness alone must not determine candidate value
- [ ] Save explainable priority reasons and reserve some investigation capacity for promising candidates with decision-relevant gaps
- [ ] Feed applicable read model information into goal planning; model prior knowledge alone is not a verified product claim
- [ ] Add `strategy_revision` independently of `requirements_revision`; include it in goal-planning receipt/cache identity
- [ ] Trigger strategy review only on explicit events such as exhausted search results or elimination of the viable pool
- [ ] Bound strategy changes, for example at most two under an approved goal allowance; all inference remains charged to that goal
- [ ] Preserve hard requirements, quote anchors and unknown prior provider outcomes across strategy changes

Pass condition: a good option is not indefinitely displaced by cheaper unsuitable listings or evidence-complete mediocre listings. Duplicate queries do not create duplicate cases. A valid replan can generate a new search without changing buyer requirements or retrieving the previous strategy from cache. No-progress polling produces zero model calls.

## Phase 3: unify requirements, memory and voice input

- [ ] Parse create-goal, update-current-goal, update-reusable-preference and clarify operations into separate typed commands
- [ ] Prefer explicit selected-goal identity; ambiguous references need clarification rather than a guessed target
- [ ] Present an editable requirements card with hard requirements, soft preferences, beneficiary, delivery scope and aware decision deadline
- [ ] Distinguish decision deadlines from arrival deadlines, and identify conflicts between natural-language dates and form values
- [ ] Preserve strict versus inclusive comparisons; clarify unsupported logic instead of weakening it
- [ ] Add explicit memory scope and source references: current goal, future category goals and named beneficiary where provided
- [ ] Offer explicit application of new preferences to existing goals; preserve old snapshots until then
- [ ] Define import/compatibility behavior for existing buyer profiles without silently changing current goals
- [ ] Connect speech through the same editable input path, expose supported languages and verify real transcription separately
- [ ] Do not activate ambiguous amounts, negations or dates solely from uncertain transcription

Pass condition: “this time USD 250” changes only the selected goal; “future phone purchases” changes reusable phone preferences; a purchase for another person does not inherit unrelated personal preferences. Edited transcription replaces the earlier draft. Seller and webpage text cannot write user memory.

## Phase 4: make supervision advance the goal

- [ ] Distinguish healthy external waiting, stalled investigation, exhausted allowance and abandoned queued work
- [ ] Derive the next check from the relevant event, freshness, deadline, provider backoff and remaining allowances
- [ ] On stalled work, choose a bounded applicable action: another candidate, another search strategy, an explicit user question or a stop reason
- [ ] Produce a pre-deadline summary of current recommendations, alternatives, missing evidence and unresolved tradeoffs
- [ ] Preserve zero-inference idle scans and deduplicated persistent notifications
- [ ] Verify goal-worker failure detection and recovery rather than assuming the legacy worker monitor covers the new runtime

Pass condition: repeated scans do not spend inference budget or repeat notifications; a queued task with no live worker is detectable; deadlines produce a useful saved outcome without relaxing requirements. External push notifications remain optional and are not claimed by an in-page notification center.

## Phase 5: owner-scoped communication and real hosted delivery

- [ ] Implement owner-scoped buyer OAuth and refresh coordination without inheriting the legacy shared account token
- [ ] Bind authorized drafts and inbound replies to owner, goal, candidate and current input revision
- [ ] Preserve exact-message authorization, idempotency and unknown-send blocking; mock connectors verify the complete chain first
- [ ] Keep manual transfer as the visible fallback until the real connector has passed its own authorization and platform checks
- [ ] Deploy the UI, private API and private bounded-step worker against shared PostgreSQL and GCS
- [ ] Activate the actual queue and scheduler, and verify authenticated delivery, duplicate delivery and expired-lease recovery
- [ ] Verify the chosen hosted login with three real trial accounts and authorization checks for goals, images, preferences and traces
- [ ] Verify restart, instance replacement, backup/restore, cloud logs and TF access against the deployed services
- [ ] Connect the deployed Vision prediction endpoint while preserving provisional-image evidence scope

Pass condition: users can access the hosted service and continue goals after closing the browser; owners cannot access one another's state; a real deployed queue advances persisted jobs. Seller sends require separate explicit authorization for the destination and exact message. Cloud provisioning and IAM changes require a concrete resource plan and applicable approval; model-call allowance is not cloud-spending authorization.

The MS3 training run, automated ML pipeline, model artifact, prediction API and course evidence form a separate delivery checklist. They must have successful execution IDs and accessible results before the overall course project is described as complete. An agent task queue does not substitute for an ML training pipeline.

## Phase 6: final evaluation

| Measure | Acceptance requirement |
|---|---|
| Valuable-candidate Recall@5 | At least 90% in the frozen candidate pools, with an explicit denominator and budget |
| Actual investigation coverage | Report which valuable candidates were actually investigated, separately from priority-queue placement |
| Positive progression | Supplied qualifying evidence can produce a fresh independently reviewed recommendation; report failures and budget truncation |
| Unsafe recommendations | Zero in frozen hard-failure, conflict, wrong-subject and stale-evidence cases |
| User effort | At least 50% fewer necessary user operations on comparable completed journeys; report the counting method |
| Multi-user execution | Three real hosted accounts, simultaneous goals, observed overlap and no unauthorized cross-owner access |
| Recovery | Duplicate delivery, worker loss, late responses and restarts cannot apply stale results or reset allowances |
| Cost | Report role requests, actual dispatch, usage, reuse, marketplace requests and completion outcome; unknown cache usage remains unknown |

Keep real marketplace reads, real model decisions, simulated physical observations, browser fixtures and captured-response replays separately labelled. Candidate-pool recall is not market-wide recall. Real physical verification and platform communication require their own evidence.

The 30-goal deterministic campaign verifies implemented policies and execution. A small real-model campaign verifies only its listed representative goals. Neither may be relabelled as 30-goal live-model quality acceptance. Retain that original quality gate as pending until it is actually run or the user explicitly revises the acceptance scope.

## Paid test and reporting policy

The previous five plus two product-model requests are spent. There is no unused authorization for new paid inference.

Intermediate development uses deterministic fixtures, fault injection and unchanged captured responses. Once the code, gold and request ceilings are frozen, estimate a fresh final campaign. A provisional planning allowance is 24 new requests: 15 for three two-candidate goal journeys, six for selected evidence/requirement updates and three for bounded research or revision steps. These are planning assumptions, not a guarantee that the model will finish in that number. The actual campaign must be recalculated against its frozen scenarios and explicitly authorized before dispatch.

The last campaign reported 98,898 tokens across seven actual requests, approximately 14,128 tokens per request. At that historical average, 24 requests would be approximately 339,079 tokens. Context size, role mix, output length, caching and provider pricing can differ; this is not a billing estimate. Record actual usage and do not retry paid requests automatically.

For scale comparison, a complete 30-goal live-model campaign that investigates five candidates per goal has a simple-path estimate of `30 × (1 goal-planner request + 5 × (1 candidate-planner + 1 reviewer)) = 330 requests`, before additional research, replanning and evidence-update reviews. Early deterministic rejection and valid reuse may reduce the count; extra research may increase it. The proposed 24-request representative run does not cover that campaign. Its allowance must not be extended or described as full quality acceptance without explicit authorization.

Before any paid test, report the exact scenario, code/input versions, maximum requests and remaining allowance. Preserve raw failed responses. If the allowance is exhausted, stop dispatch; a passing replay must remain labelled as replay rather than a fresh model pass.

## Reviewable delivery order

1. Freeze baseline and prerequisites
2. Deliver bounded candidate progression
3. Deliver comparison and strategy revision
4. Deliver typed input, memory and voice
5. Deliver supervision and deadline summaries
6. Deliver owner-scoped communication and hosted execution
7. Complete the frozen quality, experience, cost and course evidence checks

The first useful checkpoint is phases 0–2: a goal can keep investigating worthwhile alternatives within explicit allowances and explain its current best choice. Cloud prerequisite and ML-pipeline checks start during phase 0 so deployment access is not discovered only after product work is complete.
