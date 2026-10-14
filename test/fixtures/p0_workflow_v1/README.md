# InspectBeforeBuy Phase 0 workflow fixtures v1

This pack contains **36 synthetic workflow families** (24 development, 12 heldout), **three separate synthetic ranking controls** (2 development, 1 heldout), and **zero real listing snapshots**. It prepares data for later P0 work. Every outcome is a **future expectation**; application assertions and model inference have not been executed.

## Contents

- `cases.jsonl`: buyer profiles, selected snapshots, pipeline-visible evidence, manual contact/reply events, isolated gold annotations, and expected future decisions.
- `evidence_policy.json`: proposed versioned evidence and ranking policy; review before implementation.
- `dataset.json`: provenance, split rules, explicit expected group counts, metric definitions, and limitations.
- `image_specs.json`: tiny rendering specifications for future OCR/UI smoke assets, not classifier truth. No PNGs included.
- `ranking_scenarios.json`: three multi-candidate controls for hard filtering, known-total-price ordering, reassessment after replies, and variation-aware deduplication.
- `manifest.json`: exact file hashes and canonical case/scenario hashes. The manifest excludes itself.

## Three primary approaches and isolated gold labels

1. **Listing text only:** initial structured listing metadata and initial text claims.
2. **Listing text + OCR + Vision:** the same initial listing snapshot, plus initial image inputs and simulated automatic OCR/Vision outputs. **No human-review findings.**
3. **Full evidence-seeking:** exactly the same initial automated inputs as approach 2, plus explicitly declared questions and additional seller responses/images. **No hidden initial human review, manual/gold label injection, or unrelated listing refresh.**

`evidence` and `events` contain pipeline-visible simulated inputs. `gold_manual_annotations` are separate manual/truth labels excluded from all three primary modes. An explicitly named fourth **supplemental functional control**, `human_reviewed_functional_control`, uses declared reviews and listing refreshes to exercise future manual-review integration. Its outcomes and `supplemental_control_events` must be reported separately, never as automatic text+OCR+Vision results.

All OCR/Vision labels are simulated annotations, not measured Tesseract/ResNet output. Gold values are author-defined, not real-device validation. Input image specifications reveal view/association/coverage where declared but not the hidden crack label. `example.invalid` URLs and synthetic item IDs must never be fetched.

## Conservative policy and denominator caveats

Seller assertions alone do not verify battery/carrier/screen. Uncalibrated Vision findings are provisional; no-crack alone cannot prove absence of cracks or complete coverage. Thus many profiles requiring verified crack-free screens intentionally abstain in all primary automated modes. Cases 2, 5, and 34 explicitly make screen optional; case 36 uses only advertised model/storage/budget as hard criteria. These positive controls must not imply success on hard screen-verification profiles.

Report unsupported recommendations as numerator **and recommendation denominator**. A method recommending nothing has an **undefined unsupported-recommendation rate**, not zero percent success. Useful-match coverage is **zero** for no output when independent suitable-truth denominator is positive; it is undefined only when that truth denominator is zero. Questions per resolution is undefined when no requirements resolve. Publish group counts, exclusions, and screen-policy strata beside metrics. Never compare supplemental reviewed controls as primary ablations.

## Coverage and reproducibility

The workflow families cover six buyer fields, required/preferred criteria, exact variants, storage units, shipping and USD boundaries, invalid/auction prices, missing evidence, association, readable/unreadable OCR, material/immaterial conflicts, explicit corrections with history, Vision provisional findings/abstention, unrelated/back/partial images, missing coverage, duplicate/no replies, RAG scope, and pagination deduplication.

Ranking controls use equal optional fit/evidence coverage and ascending known total price, then stable ID ties. They do not invent scoring weights. A cheap hard failure stays unsuitable; unknown shipping stays unverified; variants remain distinct. A verified reply moves a candidate into the suitable group and updates its order.

Canonical hashes use sorted-key UTF-8 compact JSON and `ensure_ascii=false`. `case_sha256`/`scenario_sha256` exclude themselves. Exact file hashes cover their bytes. Device/family groups stay in a single deterministic split. Visible heldout assertions are regression controls, not a blind final efficacy study.

The envelope is not a current API request or strict `EvidenceBundle`: it describes future optional criteria, shipping-aware budget, human association review, corrections, and ranking. Existing consistency is respected: UNKNOWN/CONFLICTING evidence cannot imply MET/UNMET. This pack implements no Phase 1 behavior.

The ignored Phase 0 stdlib validator checks data integrity, IDs, hashes, state consistency, pipeline/gold isolation, provenance, references, event replay, primary-mode input isolation, and ranking expectations. Its passing assertions are **fixture integrity checks**, not successful application/model evaluations. Later phases need adapters, a frozen blind dataset, permitted real snapshots, actual inference, and measured latency/cost.
