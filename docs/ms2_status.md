# MS2 branch handoff — 2026-10-10

This records the local `jack` branch after the Vision baseline implementation. The implementation and documentation changes are still uncommitted; this work has not been pushed. This is a handoff status, not a declaration that every original MS2 acceptance criterion has passed.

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
- Commit and push the reviewed changes to the agreed delivery branch and record its full commit hash. The current branch is `jack`; the original plan names `milestone2` as the submission branch, so branch promotion is still a delivery task.

The RAG manifest modifications (`iphone_guidance_v2.json`, `rag_index_v2.json`) were already present before the Vision work. They should be reviewed as part of the branch's earlier RAG changes when preparing commits; they are not Vision training outputs.
