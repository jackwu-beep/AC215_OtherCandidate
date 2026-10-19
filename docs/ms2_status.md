# MS2 status — updated 2026-10-16

The Vision and tracking work from PR #1 is merged into `milestone2` at
`7f08a37`. The branch includes the profile/evidence fixes in `4619532`.
This page records the current implementation and the checks still needed for
submission.

## Implemented

| Area | Current implementation |
| --- | --- |
| Environments | Four service-specific uv projects/locks, pinned Python/uv/base images, native ARM64/AMD64 builds |
| Pipeline | `make run` builds images, installs fixed models, imports frozen corpus, prepares Qdrant and starts App/API/RAG/Vision; real sample responses print to the terminal |
| Versions | Corpus snapshots/hashes, model revisions, index manifest, image review/split and classifier manifests are recorded in Git |
| RAG | 11 documents, 80 sections, 102 chunks, normalized 384-dimensional vectors, scoped retrieval and optional reranking |
| Vision | Archive validation, 391 retained images, 274/59/58 group split, shared preprocessing and frozen ResNet-18 plus a trained linear head |
| App | Listing input, ten demo presets, seller tracking, simulated/manual send and reply, OCR/model evidence, human screen review and assessment history |
| Evidence rules | Required/preferred/unused buyer criteria, material conflict handling, seller capability gates, explicit corrections and revision/idempotency checks |

RAG is general guidance. Vision results are provisional image observations.
Neither independently verifies a seller's phone. A definitive screen result
requires explicit human review and qualified image coverage/association.

Battery values such as 92% and 93% remain visible as a discrepancy but can both
satisfy a 90% minimum. Values on opposite sides of the threshold stay unresolved.
A seller disclosure below a required battery minimum stops outreach without
being promoted to a verified observation. Sealed or inaccessible phones are not
asked to provide settings screenshots.

## Results and reproduction

The delivered Vision run selected epoch 7 and threshold 0.5 using validation
only. Its 58-image test result is 91.38% accuracy and 0.9034 macro F1, compared
with 62.07% majority accuracy. All five errors are false crack predictions.
A repeat training run reproduced its head bytes and epoch history in the same
environment. Small, mixed-domain public data and unknown device identities
limit what these numbers say about real seller photos.

RAG holdout uses 18 frozen English questions. Baseline Hit@3 is 100%, Recall@3
is 92.1%, and MRR@3 is 0.963. Reranking raises holdout MRR to 1.000, but is not
enabled by default because the development selection rule was not met. These
are corpus-derived smoke cases, not an independent real-listing benchmark.

The merged tracking code passed native workflow checks and Docker acceptance
on Apple Silicon on 2026-10-14. Docker logs covered locks/source hashes,
container tests, server retrieval, App/API/OCR communication and restart
persistence. They used simulated listings/replies and real OCR/models.

The new `make ms2-check` runner starts from empty application/model storage in
a temporary copy, uses an isolated Compose project, runs data/preprocessing and
training jobs, then exercises App/profile/Vision workflows and restart checks.
It removes its own files, containers, volumes and generated image tags at exit.
Shared Docker build cache is retained. Full Docker cold-start acceptance passed
on the Mac terminal on 2026-10-14. The final output confirmed restart persistence,
12 profile checks, 12 Vision checks and removal of the isolated project resources.

## Changes from the initial app design

We kept seller requests and replies in one tracking board so several listings
can be followed at once. Missing evidence stays unknown; no reply does not
turn into a negative device fact. Questions are generated only for relevant
buyer criteria and account for what the seller can provide. Screenshots are
usually requested after reviewing a listing rather than assumed to be present
in the initial photos. The app now shows source attribution and before/after
judgments alongside the conversation.

## Before submission

- Cold-start acceptance is complete; retain the terminal result for submission.
- Have another contributor run `make run` from a fresh clone of the final commit.
- Collect running-container and App screenshots, a query/context example, a
  listing/reply example, a short terminal log and the existing Vision results.
- Record the final submission commit. Keep screenshots and submission evidence
  outside the code checkout; they are assembled separately.

## Later work

The post-MS2 [eBay URL importer](ebay_import.md) adds Production Browse previews,
explicit variant/requirement/photo review, source-preserving imports and duplicate
protection on the existing tracking board. It reuses rules/OCR/Vision and keeps
seller contact manual. This extension is separate from the MS2 acceptance recorded above.

eBay search and automated messaging, credentialed DeepSeek extraction,
LLM planning, ranking and price evaluation remain
future work. For Vision, the next useful experiment is an independently reviewed
seller-photo evaluation set before tuning the backbone. Scratch severity and
whole-device condition are outside the current two-class screen model.

See [setup](setup.md), [Vision baseline](vision_baseline.md),
[screen-image assessment](vision_integration.md) and [App testing](app_testing.md).

## Guided workflow update (2026-10-16)

The app now uses six native Streamlit pages and a listing workspace with Overview,
Evidence, Conversation and History tabs. Saved inspection runs automatically
inspect up to 12 gallery photos using two workers and a 120-second deadline.
Photo metadata can be corrected and reprocessed without inventing a seller reply.
Battery OCR adds a label/geometry-checked mode-12 fallback; raw readings, evidence
qualification and requirement outcomes remain separate. All tracker sources now
support confirmed, revision-checked permanent removal and clean reimport.
See [guided workflow](guided_workflow.md) for use, API details and verification.
LLM extraction, agent planning and autonomous discovery remain future work.

The buyer-reference follow-up adds confirmed buyer-profile removal and a saved
profile name/revision/criteria reference on every new inspection. eBay users
choose requirements before fetching; progress/review and photo history show
the saved reference, while the workspace shows current assessment requirements.
Removing a reusable profile preserves pinned tracker and inspection snapshots.
Verification: 253 backend tests, five profile/reference UI checks and the 11
existing guided/eBay UI checks passed with isolated data.
