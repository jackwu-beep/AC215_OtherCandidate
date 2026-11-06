# Super agent execution plan

> Historical implementation plan. Current evaluation boundaries are documented in [evaluation scope](system-limitations.md); historical checkmarks do not establish real-market or hosted acceptance.

Status: phases 0–4 implemented and offline-tested; phase 5 local runtime/communication implemented, hosted gates pending; phase 6 representative provider campaign finished; full live/hosted gates pending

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

- [x] Preserve the current code, regression results, private data and original model receipts as baseline evidence
- [x] Record the audit failure modes as development scenarios before implementation
- [x] Separate development cases from 30 frozen acceptance goals, each with 20–40 candidate snapshots
- [x] Freeze relevant hard requirements, valuable-candidate labels, current-unit evidence scopes, stop reasons and budgets; hidden gold never enters model context
- [x] Record current candidate recall, actual investigation coverage, recommendation completion and necessary user actions on the same inputs
- [x] Perform read-only cloud prerequisite checks early: enabled services, database/bucket/queue availability, runtime identities and TF login requirements
- [x] Record cloud provisioning, training and prediction-service dependencies separately from the agent implementation

Pass condition: reproducible baseline, fixed scoring definitions and an explicit list of cloud dependencies. Missing cloud access must be visible before the final deployment phase. No paid model requests, seller sends or new cloud resources are authorized by this phase.

## Phase 1: complete bounded candidate progression

- [x] Make active concurrency, total distinct investigations and shared model allowance explicit in scheduling and UI
- [x] Schedule the next eligible candidate when active work finishes or waits and total authorization remains
- [x] Keep rejected, unavailable and waiting candidates as history without treating them as running work
- [x] Reserve reviewer capacity for work that still needs review, not permanently for completed deterministic rejections
- [x] Keep admission and result application atomic; preserve case, requirement and lease-generation fencing
- [x] Make budget exhaustion actionable: identify the exhausted limit and preserve promising uninvestigated candidates
- [x] Support explicit allowance expansion only through a versioned user action, with event replay protection and global/user caps

Pass condition: with active capacity one and total candidate allowance two, a failed first candidate is followed by a second investigation; with total allowance one, it stops and explains the exact limit. Waiting A must not prevent B from progressing. Replays, restarts and requirement changes never increase approved allowances. No new model calls are needed to test these mechanisms.

## Phase 2: improve discovery, comparison and bounded strategy changes

- [x] Preserve marketplace search pagination and immutable result snapshots within search and detail allowances
- [x] Separate explicit hard exclusions, investigation priority and final recommendation eligibility
- [x] Compare only compatible known facts, including model/capacity, delivered-price scope, condition and applicable user preferences
- [x] Preserve unknown high-potential candidates; evidence completeness alone must not determine candidate value
- [x] Save explainable priority reasons and reserve some investigation capacity for promising candidates with decision-relevant gaps
- [x] Feed applicable read model information into goal planning; model prior knowledge alone is not a verified product claim
- [x] Add `strategy_revision` independently of `requirements_revision`; include it in goal-planning receipt/cache identity
- [x] Trigger strategy review only on explicit events such as exhausted search results or elimination of the viable pool
- [x] Bound strategy changes, for example at most two under an approved goal allowance; all inference remains charged to that goal
- [x] Preserve hard requirements, quote anchors and unknown prior provider outcomes across strategy changes

Pass condition: a good option is not indefinitely displaced by cheaper unsuitable listings or evidence-complete mediocre listings. Duplicate queries do not create duplicate cases. A valid replan can generate a new search without changing buyer requirements or retrieving the previous strategy from cache. No-progress polling produces zero model calls.

## Phase 3: unify requirements, memory and voice input

- [x] Parse create-goal, update-current-goal, update-reusable-preference and clarify operations into separate typed commands
- [x] Prefer explicit selected-goal identity; ambiguous references need clarification rather than a guessed target
- [x] Present an editable requirements card with hard requirements, soft preferences, beneficiary, delivery scope and aware decision deadline
- [x] Distinguish decision deadlines from arrival deadlines, and identify conflicts between natural-language dates and form values
- [x] Preserve strict versus inclusive comparisons; clarify unsupported logic instead of weakening it
- [x] Add explicit memory scope and source references: current goal, future category goals and named beneficiary where provided
- [x] Offer explicit application of new preferences to existing goals; preserve old snapshots until then
- [x] Define import/compatibility behavior for existing buyer profiles without silently changing current goals
- [x] Connect speech through the same editable input path and expose supported languages
- [ ] Verify real transcription separately; transport fixtures have passed, fresh paid speech is outside the model-request authorization
- [x] Do not activate ambiguous amounts, negations or dates solely from uncertain transcription

Pass condition: “this time USD 250” changes only the selected goal; “future phone purchases” changes reusable phone preferences; a purchase for another person does not inherit unrelated personal preferences. Edited transcription replaces the earlier draft. Seller and webpage text cannot write user memory.

## Phase 4: make supervision advance the goal

- [x] Distinguish healthy external waiting, stalled investigation, exhausted allowance and abandoned queued work
- [x] Derive the next check from the relevant event, freshness, deadline, provider backoff and remaining allowances
- [x] On stalled work, choose a bounded applicable action: another candidate, another search strategy, an explicit user question or a stop reason
- [x] Produce a pre-deadline summary of current recommendations, alternatives, missing evidence and unresolved tradeoffs
- [x] Preserve zero-inference idle scans and deduplicated persistent notifications
- [x] Verify goal-worker failure detection and recovery rather than assuming the legacy worker monitor covers the new runtime

Pass condition: repeated scans do not spend inference budget or repeat notifications; a queued task with no live worker is detectable; deadlines produce a useful saved outcome without relaxing requirements. External push notifications remain optional and are not claimed by an in-page notification center.

## Phase 5: owner-scoped communication and real hosted delivery

- [x] Implement owner-scoped buyer OAuth and refresh coordination without inheriting the legacy shared account token
- [x] Bind authorized drafts and inbound replies to owner, goal, candidate and current input revision
- [x] Preserve exact-message authorization, idempotency and unknown-send blocking; mock connectors verify the complete chain first
- [x] Keep manual transfer as the visible fallback until the real connector has passed its own authorization and platform checks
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

The previous seven requests remain separate and spent. Under the new user authorization, the final campaign used **28 of 30 requests**, leaving **2 unused**. Every stage shared `test/output/super-agent-v2/live/provider-budget.sqlite3`; its policy was never reset or increased. Role requests: goal 6, candidate planner 13, reviewer 9. One initial HTTP-200 throttle envelope had no token usage. The other 27 responses report 343,672 tokens (322,888 input, 20,784 output). Missing usage means this is not a complete invoice total. Only the last two responses reported provider cache usage: 2,560 cached input tokens in total. The other 26 requests have unknown cache usage, so no campaign-wide cache-hit rate or dollar saving can be inferred. USD charges have not been verified against provider billing.

Original failed responses and frozen inputs remain preserved. Real testing exposed provider throttle-envelope classification, reviewer circularity around the pre-audit coverage flag, and overlong explanatory prose. Fixes added durable shared cooldown, clarified the review contract, and bounded explanatory text with raw-response hashes and repair receipts. Requirements, evidence, actions, reviewer issues and approval decisions remain strictly validated. Unknown provider outcomes still cannot be bypassed by explicit continuation.

Three representative native scenarios passed in the main run. Explicit-correction and cancellation failures were repaired and rechecked on cloned unchanged states: the saved root response and saved planner response were revalidated without another provider request, while the required fresh planner/reviewer calls remained charged to the same ledger. The final correction received fresh independent APPROVE on unchanged evidence; the late cancelled planner response was retained without publishing its result. This is representative acceptance across recorded code versions, not a fresh full rerun of 30 goals on the final version.

The original full live-quality gate remains pending. A simple 30-goal/five-candidate native campaign can require approximately 330 requests before research or revisions, exceeding this authorization. Deterministic policy evaluation must not be labelled as that native quality gate. Cloud resources/IAM, real seller sends and fresh speech retain their separate authorization and execution requirements.

Final evidence: `docs/evidence/super-agent-v2-20261102.json`; raw campaign data remain private under `test/output/super-agent-v2/`.

## Reviewable delivery order

1. Freeze baseline and prerequisites
2. Deliver bounded candidate progression
3. Deliver comparison and strategy revision
4. Deliver typed input, memory and voice
5. Deliver supervision and deadline summaries
6. Deliver owner-scoped communication and hosted execution
7. Complete the frozen quality, experience, cost and course evidence checks

The first useful checkpoint is phases 0–2: a goal can keep investigating worthwhile alternatives within explicit allowances and explain its current best choice. Cloud prerequisite and ML-pipeline checks start during phase 0 so deployment access is not discovered only after product work is complete.

## V2 acceptance checkpoints

- Frozen synthetic benchmark: 30 goals, 846 candidates, 90 valuable candidates. Recall@5, actual valuable-candidate investigation coverage and supplied-positive completion each passed at 100%; zero unsafe recommendations. This is candidate-pool policy evidence, not live marketplace/model quality.
- Scripted browser comparison completed both simulated purchase-record journeys: 14 operations with the preserved detailed evidence form and 7 with the compact form, a 50% reduction. Counts include create/confirm and record-outcome operations; this is not a human usability study.
- Three fixture owners advanced three goals and six cases in the built container with PostgreSQL. Container replacement retained case IDs and request usage. Hosted real-account acceptance remains pending.
- Local CPU preparation/training/evaluation pipeline `superagent-v2-local-20261102` succeeded, held-out macro F1 0.90343 on 58 samples. The new checkpoint was not activated. This is not a Vertex pipeline execution.
- Cloud preflight found six missing services and 403 resource-list responses. Cloud resource existence, hosted login/queue/restore, TF access, real messaging, fresh speech and hosted prediction remain unverified.
- Initial final-model request was provider-throttled. HTTP-200 error-envelope recognition and durable shared provider cooldown were added and tested before further requests. Remaining campaign caps are 6/8/7/5/3 (29 total) under the original 30-request ledger. The final evidence report retains every failure and targeted recheck; 28/30 total requests were used.

Evidence directory: `docs/evidence/super-agent-v2-20261102/`. Original baseline receipts and the unrelated RAG manifest were preserved.

Tax-inclusive budgets now have an explicit buyer checkout-confirmation path, bound to the current listing, delivery location and one-hour freshness window. A confirmed USD 173 total can qualify under USD 200 only after independent review; USD 210 deterministically revokes eligibility without another model request. Legacy goals requiring seller-statement price evidence must explicitly update their requirements before using buyer checkout confirmation. Offline API, SQLite and PostgreSQL checks passed. The frozen native-role recheck passed with one planner and one independent reviewer call; the negative and replay paths used zero additional requests. Root setup, listing and checkout observations in this targeted test were explicit fixtures. Freeze and receipts are in `docs/evidence/super-agent-v2-20261102/checkout-*.json`.


Final offline regression: 925 total, 924 passed, one historical original-photo test skipped because its source asset is unavailable. Local browser confirmation completed the all-in USD 173 positive journey; screenshot: `docs/evidence/super-agent-v2-20261102/checkout-reviewed.png`. No seller message, checkout transaction, cloud provisioning or IAM change was performed.


## Real-quality follow-up execution

The next authorized work is zero-model-cost implementation and verification of the quality, allocation, hosted-readiness and episodic-memory plan. The existing global model ledger remains 28/30; its two remaining requests are reserved. No new model allowance, cloud resource or seller send is inferred from this development authorization.

- Section 1: strict finite-pool evaluation contracts and an independent scorer implemented. It preserves missed positives, unknown labels, missing executions, capacity limits and early failure attribution; reports recommendation recall/precision, nDCG@3, value regret and per-category gates. Empty predictions are never perfect precision. Native-only acceptance rejects fixture and stored-response runs. Focused offline contract/scorer tests passed.
- Section 2 tooling implemented: capped Browse HTTP capture, unlabelled review cards/CSV, independent-attestation merge, dispute adjudication and hash-locked public/private bundles. One development pool of 40 real eBay listings was captured using 42 HTTP requests and zero model calls. No actual-unit inspection or independent human label is claimed; the full 30-phone/15-camera dataset remains pending those inputs. Listing/seller split leakage and listing-only physical PASS labels are rejected.
- Section 3 implemented: versioned, explicitly confirmed ordered value priorities; final comparison uses supported current-unit numeric observations bound to case/requirement/snapshot identity. Comparison changes preserve hard requirements and need no extra model request for reviewed candidates. Bounded exploration uses at most one admitted candidate slot and never refunds lifetime usage. Two synthetic controlled contrasts improved recommendation recall 2/3 to 3/3 and mean nDCG@3 0.35490 to 1.0, with zero unsafe recommendations and unchanged admission counts. These are mechanism regressions, not independently labelled market-quality improvements. The frozen 30-goal/846-candidate regression still passed.
- Section 4 local fault/readiness tooling implemented. Duplicate in-flight/completed HTTP delivery, parent/child lease expiry, crash between scoped rebase and evidence application, connector replacement with unknown send, and late replies are tested without model dispatch. Valid lease-expired work remains recoverable; known late child receipts may be revalidated only under exact input revision/fingerprint/state/role and a persisted lease-only recovery marker; raw LATE_RESULT receipts remain intact. Changed/cancelled/unknown outcomes do not gain blind retries. Read-only cloud recheck still found six missing services and 403 resource reads; actual deployment, real identities, 72-hour soak, backup restore and real sends remain pending.
- Section 5 implemented: user-confirmed closed-goal feedback, outcome/lifecycle validation, category/beneficiary/topic-scoped top-three retrieval, explicit future reuse, version/expiry/forget filtering, source links and UI controls. Structured lessons never become current device evidence or hard requirements, and purchase/cancellation alone creates no experience. Old contexts drop revoked/revised lessons; existing goals can explicitly refresh relevant experiences. SQLite and PostgreSQL checks include twenty paired retrieval journeys, API owner isolation and SQLite-to-PostgreSQL migration with active/forgotten experiences. No model-generated summary or additional model call is required. Real independent retrieval relevance and the proposed 30% repeated-question reduction remain unverified.
- Section 6 preflight tooling implemented: reviewed manifest/code hashes, real-source mode, split sizes, independent annotation provenance, complete candidate labels, capacity feasibility and verified positive journeys must be present before a native allowance is considered. The current one-pool pilot correctly reports data_ready=false/native_run_ready=false and leaves 28/30 requests unchanged. Phone/camera default planned validation-plus-test ceilings remain 480/240; these are unapproved future ceilings. The 30-phone/15-camera independent data collection and full blind execution are not complete. Two human reviewers have been arranged; separate pilot review ZIPs are ready under test/output/purchase-quality-v3/real-pilot/.


### Follow-up freshness correction

Browser verification exposed early listing-read exhaustion during long waits. New goals with more than one hour until the decision deadline now reserve up to three existing detail reads for the last thirty minutes; initial discovery stays inside the reduced available detail allocation. Reviewed options waiting for a decision no longer trigger repeated automatic refresh/search cycles. Manual refresh can still use the approved remaining reads. No history or allowance is reset. The local marketplace fixture now returns a current fetch timestamp for an actual re-read. An accelerated 72-hour fixture regression checks quiet waiting, stable duplicate ticks, final refresh, unchanged model usage and bounded detail usage. This is not a hosted 72-hour soak.


Optional comparison facts are now accepted through the compact observation path only for attributes explicitly selected by the user. Current-unit observations can inform ordering after the investigation has a fresh accepted review, even when that optional attribute is not a hard requirement. Numeric quote anchoring, unit/subject/time binding, supersession and conflicting-source checks remain required. Extra comparison facts do not add hard requirements.


The final local release also verifies optional numeric comparison observations without adding hard requirements, memory reuse and immediate revocation through the browser, and three fixture owners surviving PostgreSQL container replacement. The accelerated deadline test clock was aligned to serialized timestamp precision after a reproducible sub-microsecond future-timestamp failure; the original failure result is retained. Runtime evidence rules were not relaxed. Final section-by-section receipts: `docs/evidence/purchase-quality-v3-20261102.json`. Full native frozen-bundle execution and the real-quality/hosted gates remain pending; no new paid-model request has been made.

## Goal working-memory follow-up

The earlier experience-memory section concerns reuse across goals; persistent goal records alone did not provide a complete shared model context. This gap is now addressed by `GoalWorkspace`: open goals immediately expose current requirements, searches, candidate outcomes and reasons, questions, delivery states, strategy history and remaining allowances. Every coordinator/planner/reviewer call receives an immutable, owner-scoped context snapshot recorded by ID in its request receipt. Source records remain authoritative; summaries never supply offered-unit evidence or action permission. Question history survives input updates, unchanged sent requests are not repeated, and new supported evidence ends unnecessary waiting. The UI exposes this goal memory separately from past-purchase experiences.

Final offline verification: 1,017 total checks, 1,016 passed, one unavailable historical-photo skip. Built-image HTTP verification with local PostgreSQL retained three owners, three goals and six cases through container replacement; a controlled 93%/87% battery pair produced the expected positive recommendation and negative exclusion with all three model roles and memory receipts observed. This is fixture-model service acceptance. Fresh native acceptance is frozen at three requests (one per role), requires the two remaining original requests plus one separately approved request, and has not run. No extra allowance is inferred. Detailed design, test matrix and limits: `docs/goal-working-memory.md`; receipts: `docs/evidence/goal-working-memory-20261102.json`.

The subsequent native run was authorized for that one extra request and consumed exactly three requests in total. Coordinator and reviewer succeeded; planner timed out after ninety seconds and remains UNKNOWN. The original attempt-count checker reported success despite the missing planner completion; the original report is retained and the audited native outcome is FAILED. A controller fallback had advanced the timed-out plan to review. The follow-up fix blocks unknown planner outcomes before fallback/review, and the checker now requires all three successful role receipts, resolved outcomes and native origin. Targeted fault injection passed without additional provider dispatch. Full native acceptance of the repair remains pending; the original ledger is 30/30 and the additional ledger is 1/1. Audit and post-fix offline receipts: `docs/evidence/goal-working-memory-native-20261102/audited-report.json`.


## Goal working memory: five-request final recheck

The fresh native campaign on `b8c6153` passed all five frozen calls: goal planner 1, candidate planner 1, independent reviewer 3. Current budget USD 180 survived every role's reconstructed memory; USD 160 with battery 93% was recalled, 87% withdrew it after worker replacement, and explicit correction to 94% restored it after another replacement. Refreshing price to USD 190 withdrew the recommendation without another call. All five prompt contexts matched immutable owner/goal-scoped snapshots, with successful native-origin receipts. This is one controlled phone scenario; its two positive checkpoints are not population recall. The earlier timeout/false-green audit remains preserved.

The harness and production worker now share role settings, including planner default timeout 180 seconds and maximum output 4,096 tokens. Full buyer intent and independent-review criteria remain enforced. The actual planner completed in 2.860 seconds. Final zero-model-cost regression: 1,025 total, 1,024 passed, one historical missing-photo skip. Real local PostgreSQL and built-image replacement verification passed with three fixture identities and six cases. The new five-request ledger and prior 30/1 ledgers are all exhausted, unchanged and separate.

Chinese asynchronous review materials now contain actual outputs before asking for review: Chinese step summaries, original five model outputs, 40 raw real eBay listing cards, blank annotation sheets, separately labelled rule screening and reviewer-provenance fields. Human and agent review remain distinct; output-first review does not become blind gold. Returned independent annotations and actual-unit evidence are still needed for real-market Recall/Precision/nDCG and missed-positive attribution, including camera datasets.

Cloud authentication succeeded, but read-only preflight found six missing services and resource access 403. No resource, IAM grant, real seller send or hosted account was created. Actual deployment, real identities, multi-day operation and hosted backup/recovery remain pending explicit resource/admin prerequisites. No additional model allowance is requested on the basis of this passed controlled run.

Evidence: [latest audit](evidence/goal-working-memory-v2-20261102.json), [goal-memory verification](goal-working-memory.md), [Chinese review materials](evidence/goal-working-memory-v2-20261102/chinese-review/00_中文评审说明.html).


## Decision board and goal-scoped human review

The next prototype increment implements the visual shortlist, user rejection/custom reason, current-goal feedback memory, reversible rules, and progressive investigation routing described in [the decision workflow](decision-board-workflow.md). Seller battery drafts request the buyer threshold for the exact delivered unit and a matching screenshot; sending continues through the existing exact-message authorization and outbox. Invalid placeholder feedback does not become a preference. Known listing storage/battery failures are excluded before admission, with fresh reviewed unit evidence allowed to correct an advertised mismatch. The older native test evidence is retained as historical; this increment uses zero new native requests. Real-market positive recall, cloud operation and real seller acceptance remain separate open gates.

The marketplace handoff increment now binds each displayed candidate/evidence revision to its validated official listing and exact variant. Actual redirects are logged separately from link preparation and unknown purchase outcome, with immutable decision receipts, owner isolation, shared goal navigation memory and SQLite/PostgreSQL migration coverage. Four fresh real eBay sources and one actual browser destination were verified without native-model dispatch; no fabricated battery observation was attached. The UI was restyled around source photos, evidence and a single clear eBay action. This closes the local evidence-to-marketplace navigation flow; conversion attribution and the earlier real-quality/hosted gates remain open. Details and receipts: [marketplace handoff](marketplace-handoff.md).
