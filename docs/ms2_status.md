# MS2 branch handoff — 2026-10-10

This records the `jack` working branch after the Vision baseline implementation. Vision commit `aee4f43` was published to both `jack` and `milestone2`; the subsequent Makefile fix is also committed on `jack`. This is a handoff status, not a declaration that every original MS2 acceptance criterion has passed. The roadmap below describes proposed work, not implemented features.

## Completed Vision work

- Reviewed all 520 source-image thumbnails, retaining publisher labels for suitable images and recording exclusions. The final dataset contains 391 images after unsuitable/conflicting examples and exact pixel duplicates are removed.
- Froze a reproducible, approximately 70/15/15 group split: 274 training, 59 validation, 58 test images. Known hash/perceptual groups do not cross partitions. Original device identities remain unverified.
- Implemented shared RGB, aspect-preserving resize/padding and ImageNet normalization, with no random crop or augmentation.
- Trained a two-class linear head on fixed ImageNet ResNet-18 features. Backbone weights and batch-normalization state stayed frozen; the head's parameters changed. This is head-only transfer learning, not backbone fine-tuning.
- Selected epoch 7 and confidence threshold 0.5 using validation data. The held-out test result is 91.38% accuracy and 0.9034 macro F1; majority-baseline accuracy is 62.07%. All five errors are false crack predictions on publisher-labelled no-crack images.
- Reloaded the actual persisted checkpoint for evaluation/inference. A second training run reproduced its training history and byte-identical head.
- Added Vision `/predict` and `/ready`, the API `/vision/predict` proxy, and actual model readiness in `/capabilities`. Missing assets return unavailable; invalid views/images abstain or are rejected appropriately.
- Added the app's **Screen crack model preview**. It uploads an image through the API to the real model and displays the image-scoped finding, uncalibrated score and provenance.
- Completed 13 Vision tests, 45 API/contract tests, five archive/audit tests, seven Compose/native-build checks, scaffold validation, and live HTTP/UI checks.

The [Vision runbook](vision_baseline.md) contains the setup/development commands, exact upload examples, metrics, artifact locations and limitations. The small head and its JSON reports are intended for Git. Raw photos, the large ImageNet backbone, caches, local logs and error galleries remain ignored and can be regenerated.

## Existing application components

The repository already has frozen Apple/eBay guidance, chunking/embedding and Qdrant retrieval; deterministic buyer-goal/claim/gap/request logic; SQLite seller tracking and revision history; manual or explicitly simulated send/reply recording; and real Tesseract OCR for supported settings images. The app exposes those tracking workflows separately from the new Vision preview.

RAG passages remain guidance, not proof about a seller's phone. Vision preview results currently do not enter tracker observations or change tracker decisions. The runtime tracking models also differ from the canonical `contracts/` evidence models; the new prediction response is not yet an exported canonical `VisualEvidence`/`EvidenceBundle`.

## Next implementation: Vision evidence in the tracking loop

1. Add explicit `front_screen` and `back` attachment views to the runtime tracking inputs/UI, preserving existing `exterior` images and their buyer-review history. Do not automatically assume every exterior image is a screen photo.
2. Run Vision for eligible front-screen attachments during initial analysis and reply processing. Preserve attachment/image IDs, source hashes, model/dataset versions, score type, threshold and image association (`sample`, seller-asserted unit, or unknown).
3. Store image-scoped model observations with revision/idempotency protection and an abstention/error reason. Unavailable inference must leave the relevant requirement unknown while preserving other analysis.
4. Connect those observations to the verifier and UI. A crack prediction is a model finding, not independently verified ground truth; a no-crack result does not establish an undamaged whole device. Sample images cannot satisfy evidence requirements for the offered unit, and competing seller claims/observations must remain visible.
5. Test the complete listing -> image analysis -> request/reply -> new observation -> revised judgment path, including wrong views, sample/unlinked images, unavailable model, conflicts, repeated events and revision changes.

This is the next integration step. Another model training run or backbone fine-tuning is not required to start it.

## Remaining quality and original-plan delivery work

- Independently review full-resolution labels and create a separately frozen seller-photo evaluation set, including real iPhone photos, reflections, dark screens and ambiguous damage. The current public dataset mixes stock/render and damaged-photo domains; its score does not establish seller-photo reliability.
- If model improvements are needed, compare new training configurations or backbone fine-tuning in versioned experiments using training/validation data. Keep held-out data for reporting; do not select a threshold by inspecting the five test errors. The current threshold gives no confidence-based rejection for nonblank front-screen images.
- Reconcile the current tracker workflow with the original plan's canonical evidence contracts, verifier coverage and automatic staged demo. Existing tracking/OCR functionality is implemented, but a unified artifact showing real RAG + trained Vision + OCR in one revisioned evidence loop is still needed.
- Provide the original plan's one-command demo/evidence export, with before/after results, retrieval output, run manifest and structured stage logs. Current `make vision-smoke`/`make vision-ui-check` are component checks, not that full MS2 demo.
- Confirm the original plan's broader frozen listing-case coverage and retain a validated live language-extraction example if required. The optional DeepSeek adapter exists; this Vision work did not verify a live call or its credentials.
- Have another contributor reproduce from a fresh clone with independent Compose volumes/cache, then assemble the evidence index, UI screenshots and presentation material against the final implementation.
- After completing the integration and fresh-clone evidence, freeze the final delivery commit on `milestone2` and record its full hash. The Vision baseline has already been published to both branches; final MS2 submission evidence must match the final delivery commit.

The RAG manifest modifications (`iphone_guidance_v2.json`, `rag_index_v2.json`) were already present before the Vision work. They should be reviewed as part of the branch's earlier RAG changes when preparing commits; they are not Vision training outputs.

## Current architecture

Solid arrows show existing paths. The dashed arrow is the next integration.

```mermaid
flowchart TD
    Inputs["Listing, buyer goals, seller replies"] --> API["API tracking workflow"]
    API --> Claims["Rule extraction + optional DeepSeek"]
    API --> OCR["Settings-image OCR"]
    Claims --> Ledger["SQLite claims, observations, revisions"]
    OCR --> Ledger
    Ledger --> Rules["Verifier, gaps, request selection"]
    Rules --> Board["Tracking board and question drafts"]
    Rules --> RAG["RAG reference passages for selected gaps"]
    RAG --> Board
    Preview["App image preview"] --> Vision["Trained screen-crack classifier"]
    Vision --> Preview
    Vision -. "proposed image evidence" .-> Ledger
```

RAG currently adds reference passages after request selection. It does not change the verifier's judgments. Vision currently serves the preview and does not populate the ledger. The existing planner is deterministic; optional DeepSeek extraction does not turn it into an autonomous tool-planning agent.

## Ordered expansion

| Priority | Work | Concrete completion signal |
|---|---|---|
| 1 | Shared evidence contract and Vision-to-tracker integration | A listing/reply screen image creates a versioned, image-scoped observation; model outages, unsupported views, sample images and conflicts have explicit outcomes. Canonical contracts and runtime models agree through adapters. |
| 2 | Scenario evaluation harness and one-command integrated demo | Frozen scenarios run in isolated stores; reports show assertions, traces, before/after state, versions and latency. A demo exercises real RAG, Vision and OCR together. |
| 3 | Buyer-budget and product-variant checks | Buyer maximum price/currency and target model/storage become actual predicates with provenance. Asking price is currently stored, but runtime buyer goals have no budget predicate. |
| 4 | Evidence review and explainable candidate comparison | Users see source image, OCR region/model finding, conflicts, review history and transparent comparison criteria; missing evidence remains visible. |
| 5 | Bounded agent planning experiment | A tool-selecting LLM operates through typed tools, bounded retries/calls and replayable traces; it is compared with the deterministic workflow on the same frozen scenarios. |

Independent seller-photo evaluation and full-resolution label review can proceed alongside priorities 1–2. Backbone fine-tuning should be motivated by measured generalization failures and assessed as a separately versioned experiment.

## Evaluation harness proposal

The current `test/check_agent.py` already runs a staged tracking/RAG/OCR/UI loop and persistence checks. Extend that work into a scenario runner rather than interpreting a few successful demos as product-quality validation.

Start with 20 human-reviewed scenarios spanning missing information, irrelevant evidence, 87%/92% battery replies, charge-versus-capacity confusion, crack findings, seller/model conflicts, sample or unlinked images, unavailable tools, sealed/batch inventory, refusal, no reply, duplicated events and changed variants. Store expected evidence scope, policy-dependent requirement states, appropriate requests and terminal conditions. Freeze development and held-out cases separately.

Each run should:

1. Create an isolated SQLite store and reproducible service/model configuration.
2. Submit the listing and buyer goals, then apply frozen seller responses and attachments across turns. Begin with scripted sellers; later add controlled paraphrases or an LLM seller constrained by fixed facts and a human-checked oracle.
3. Record structured tool inputs/outputs, concise decision reasons, errors, versions, latency and any actual token/cost usage. Keep `live`, `replay` and simulated interactions distinguishable.
4. Grade persisted state and revision changes as well as visible output. Check source spans, IDs, scope, association, supported status, conflicts, appropriate questions, request limits, idempotency and stopping behavior.
5. Aggregate per-scenario results and publish failure examples. Repeat stochastic LLM variants to measure reliability rather than reporting only a selected successful trial.

Use code-based checks for facts, policy decisions and persistence. Human-reviewed rubrics, optionally assisted by calibrated model graders, can assess clarity and usefulness of questions. This separation of tasks, trials, traces, outcomes and graders follows the terminology in [Anthropic's agent evaluation guidance](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents); the scenarios and metrics here are project-specific proposals.

| Layer | Measurements |
|---|---|
| Extraction/OCR | Field-value accuracy, source-span correctness, capacity/charge errors, unreadable-image handling |
| RAG | Scoped retrieval recall, reference applicability/citation support, unsupported use of program/grade rules |
| Vision | Per-class precision/recall/F1, false-positive rate, abstention coverage and performance on independent real photos |
| Verification | Policy- and scope-correct MET/UNMET/UNKNOWN states; false passes; retained conflicts |
| Requests | Actionable-question precision, critical-gap recall, unnecessary/duplicate requests and evidence requests a seller cannot fulfill |
| Workflow | Correct final state, useful uncertainty reduction, appropriate refusal/unknown outcomes, turn/tool counts, latency and repeat-run reliability |

Compare the rules/OCR baseline, the Vision-integrated workflow, an explicitly specified use of RAG for cited explanations or applicable-rule interpretation, and optional LLM extraction/planning. Toggle one contribution at a time on identical inputs and frozen responses. Current RAG-on/off judgments should be unchanged by design because RAG only annotates guidance; initially measure its reference/explanation usefulness. A future policy-consumption change needs separate validation. Adding Vision should be evaluated on its actual image evidence and downstream behavior, including false-positive handling.

An agent harness is the runtime that exposes tools, validates actions, maintains state, enforces budgets and handles failure. An evaluation harness runs and grades that runtime. Keep evidence verification deterministic while testing an LLM's choice of useful inspection/retrieval actions. Continue using explicitly confirmed manual outreach or simulated conversations during evaluation.
