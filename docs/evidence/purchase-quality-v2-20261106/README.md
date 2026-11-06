# Purchase quality v2 verification

The two evaluation defects are repaired: full-pool screening recall is separate from top-k ranking, and known prices remain visible when shipping/final totals are unknown. Positive recommendation paths are tested through actual workers and a real model.

## Changes

- Scoring v2 gates screening recall at 95%, recommendation recall at 90% on feasible core cases, supported precision at 95%, investigation precision at 90%, goal completion at 90%, nDCG@3 at 0.9 and value regret at 0.1. Empty output, unsupported recommendations, missing stages and budget violations fail. Top-five recall is retained with its attainable ceiling for diagnosis.
- Blind HTML/text, rule CSV, machine-readable evidence and planner input preserve item price, shipping, currency and sale type. Long descriptions cannot truncate the price context. Zero shipping is distinct from unknown shipping; auction bids are not labelled final totals.
- Remote unit evidence is checked per required attribute, subject, evidence kind, binding and deadline. A reviewed seller photo can support the relevant observation without requiring an onsite-action label.
- Natural wording such as `89% Battery Health` and `Battery health is 89%` is parsed before allocation. Floors/ranges remain uncertain; claims remain seller statements until appropriate unit evidence exists.
- A new unanchored category-prior check cannot expand confirmed purchase-goal criteria into a blocker. It remains a visible preferred caution. Buyer predicates, sourced risks and previously established material checks are preserved. The actual intermediate native failure is saved as a portable regression fixture.

## Real positive execution

The new development goal is **iPhone 13, exactly 128GB, battery at least 90%, budget unset, minor nicks acceptable**. The original USD 200 goal and its original labels were not changed.

| Candidate | Evidence and final result | Paid candidate calls in final run |
|---|---|---:|
| `v1\|377626849476\|0` | Listing explicitly discloses 89%; filtered before investigation | 0 |
| `v1\|860119405240\|0` | Listing specifies 128GB; its fourth gallery photo visibly shows Maximum Capacity 99%; recommended after planner/reviewer | 2 |

The positive listing's captured inventory is one unit, created on November 6. The photo was visually reviewed and locally OCR-read before it was supplied as evidence. The final native run made no seller question for already available battery/storage evidence and preserved `independent_device_verification=false`. Shipping is still unknown and the item price is USD 225; this new goal has no price requirement.

Three native runs are retained: the first positive, an intermediate failure caused by generic IMEI/activation/function checks, and the successful final run after the scope fix. **All three together used 6 of the frozen 8 calls, approximately USD 0.0196635 estimated usage.** The final run used 2 calls, approximately USD 0.0063159. No further paid calls were made. Capture used four eBay HTTP requests and four image downloads; no seller messages, purchases or cloud deployments occurred.

See [native acceptance checks](native-acceptance.json), [all three native trials](native-trials.json), [final original outputs](native-r3-responses.json) and the [source photo](real-source-pilot/battery99.jpg).

## Review materials

- [Chinese buyer view for reviewers](real-blind-review/00_先看这页_中文买家版.html): direct eBay links, captured availability, price/shipping, battery/storage, attributed Chinese seller explanations, uncertainties and original photos. The source-only kit contains no system decisions or rankings.
- Reviewers can answer worth-investigating / not-worth / uncertain, reason and next questions in plain Chinese using `给评审填写.csv`. Uncertain feedback is not converted to a negative or silently promoted to formal gold. The optional standard annotation sheet and instructions support the later independent scoring step.
- [Full evaluation packet](real-review/00_中文评审说明.html): original model outputs are available separately after source-only annotations have been saved.
- [Historical 40-listing corrected packet](price-review/00_中文评审说明.html): original task/evidence preserved; every known price component is disclosed.
- [Price correction adjudication sheet](价格补充裁决表.csv): USD 209.99 with unknown shipping, and USD 212.50 auction price plus USD 12 shipping. Both old UNKNOWN labels await separate adjudication; the original reviewer files were not overwritten.

The real-source native result is developer-checked execution evidence. The native reviewer audits the product decision; it does not replace the two external blind gold annotators. Independent labels for this new packet are pending. Large held-out phone/camera market Recall and Precision are therefore not filled with this small development run's numbers.

## Reproduction and test scope

[The protocol](../../purchase-quality-v2.md) specifies definitions, rationale, commands, pitfalls and gates. Offline tests include a 28-worthwhile-candidate pool with five ranked items, true positive phone/camera worker paths, known-field reuse, missing/invalid/wrong-unit/late evidence, hard negatives, empty recommendations, stage consistency, spending caps and captured native scope expansion.

The corrected bounded-value comparison uses the same two-investigation allowance for both policies. It detects the baseline's missed positive and inferior recommendation ordering: [comparison evidence](bounded-value-policy.json). It uses synthetic fixture models and is reported separately from the native real-source run.

Final shared/PostgreSQL/service test counts and image/source hashes are recorded in [verification.json](verification.json). Default tests do not require a private budget database or ignored output file. Real-source snapshots, photo and the captured model regression are committed; transient runtime databases and credentials are not.
