# Purchase quality evaluation v2

## Objective

Within a frozen investigation allowance, produce correct, useful purchase recommendations from real candidates. Measure positive recommendations, missed opportunities, value ranking and requests per successful goal. Filtering alone is insufficient.

The previous scorer incorrectly applied a 90% full-pool recall target to a five-item ranking. With 28 worthwhile candidates its maximum was 5/28. The corrected protocol separates retention from allocation. The previous Chinese packet also omitted prices from some exports, leaving reviewers without information available to production. Historical packets and labels remain preserved; regenerated packets include the complete price breakdown and require separate adjudication of affected labels.

## Execution order

1. Fix the independent scorer and test feasible large pools, empty output, wrong recommendations, missed positives, missing traces, capacity pressure and per-category failures.
2. Unify source-price presentation across blind HTML, blind text, rule CSV and machine-readable evidence. Include item price, shipping, currency, sale type, known lower bound, selected variant, capture time and hash. Preserve zero shipping and unknown costs separately. Verify snapshot hashes before exporting.
3. Regenerate the 40-listing packet into a new directory. Supply the two omitted prices for independent adjudication without overwriting the original labels.
4. Exercise positive recommendations through the actual goal worker/controller with phone/camera cases, known listing specifications and attributable remote unit evidence. Keep synthetic mechanism tests distinct from real-listing tests.
5. Freeze real candidate inputs and call limits before native execution. Filter first, then investigate a small selected batch. Count goal/planner/reviewer calls, failures and timeouts. No seller sends or purchases.
6. Run shared/database/service tests and preserve the resulting evidence with the evaluated code version. Hosted deployment remains a separate acceptance.

## Metrics and gates

| Metric | Definition | Acceptance target |
|---|---|---|
| Screening recall | Worthwhile candidates retained after filtering / all worthwhile candidates in the frozen pool | At least 95% |
| Investigation precision | Worthwhile candidates investigated / all investigated candidates | At least 90% |
| Top-five precision | Worthwhile candidates in the returned top five / returned top-five count | Diagnostic; report actual count |
| Recommendation recall | Correct recommendations / all independently qualified candidates | At least 90% on capacity-feasible core cases |
| Supported precision | Independently qualified recommendations / all recommendations | At least 95%; no known failing or unsupported recommendation |
| Goal completion | Goals with at least one correct recommendation / goals containing qualified opportunities | At least 90% |
| nDCG@3 / value regret | Recommendation order compared with independent value grades | At least 0.9 / at most 0.1 |
| Cost | Model requests per completed goal and correct recommendation | Within the frozen per-case and campaign caps |

All qualified candidates remain in the recommendation recall denominator, including filtered/uninvestigated candidates. Capacity-pressure cases retain raw recall and a separately reported upper bound. Top-five recall remains diagnostic with its mathematical ceiling; it is no longer the full-pool retention gate. Missing screening traces cannot pass by falling back to ranking. Empty recommendations fail when qualified opportunities exist.

An obvious-negative-only case can complete without a model call. Native acceptance requires actual native calls for investigated cases and at least one native execution in the campaign; it does not require spending money to reject every obvious negative.

Use separate natural search pools and a labelled challenge set containing verified positives and close negatives. Report them separately. Initial investigation-worthiness uses the information available before investigation; final eligibility uses the permitted evidence available by the deadline. Labels, value priorities and source availability are frozen before model output is inspected. Development and held-out data must not share listings/sellers.

## Evidence policy

Use the same attribute-level evidence policy as the product. Explicit, unambiguous listing specifications can support storage/model constraints unless the user requests stronger proof. Battery/physical-condition requirements need attributable unit evidence. A remote screenshot or report can be reviewed and bound to its listing; an action name alone does not make it sufficient. Every required observation attribute needs support. Wrong-unit, conflicting, expired, stock or unbound evidence does not establish a positive.

Do not introduce unspecified lock, repair or cosmetic requirements during annotation. Record them as risks unless they are user requirements or established disqualifiers. Do not convert missing evidence into a hard failure or a passing recommendation.

The same boundary is enforced when a purchase-goal planner creates checks. A new material check without a buyer-intent anchor or cited unit/listing source becomes a visible preferred caution. Existing material checks, explicit buyer predicates and sourced risks are preserved. The change does not rewrite old checks or erase the intermediate failed run. Planner/reviewer prompt versions are `research-planner-v10` and `research-reviewer-v10`.

## Reproduce

The committed [real-source pilot](evidence/purchase-quality-v2-20261106/real-source-pilot/cases.json) contains two November 6 eBay snapshots and one actual listing photo. The new goal explicitly has no budget; the historical USD 200 case remains unchanged. The offer-photo observation is developer-reviewed, with a one-unit listing and a visible 99% capacity. It is not an independent physical inspection. Frozen-source execution uses a saved marketplace response rather than claiming current inventory.

From the repository root, using the API environment:

```sh
export IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline PYTHONPATH=services/api/src:.
services/api/.venv/bin/python scripts/run_purchase_quality.py prepare \
  --pool docs/evidence/purchase-quality-v2-20261106/real-source-pilot \
  --output test/output/quality-v2-reproduction
services/api/.venv/bin/python scripts/run_purchase_quality.py run \
  --pool docs/evidence/purchase-quality-v2-20261106/real-source-pilot \
  --output test/output/quality-v2-reproduction
```

This default is offline. A new output directory is required and an executed run cannot be repeated automatically. Source or input changes invalidate the prepared freeze. `--mode native` requires configured role models and an existing explicitly authorized shared trial ledger via `--shared-budget-root`; it is capped at eight calls and USD 0.08 estimated usage, with failures/timeouts counted. Cloud application entry points do not use this test ledger.

For independent scoring, supply the two completed annotation sheets under the pool's `annotations/` using the filenames generated by `scripts/prepare_purchase_quality.py templates`, merge/freeze them with its `freeze` command, then run:

```sh
services/api/.venv/bin/python scripts/score_purchase_quality.py \
  --cases CASES.json --gold GOLD.json --traces TRACES.json \
  --require-native --output test/output/quality-v2-independent-score.json
```

Reviewers without technical experience can start with the [Chinese source-only buyer page](evidence/purchase-quality-v2-20261106/real-blind-review/00_先看这页_中文买家版.html). It shows direct listing links, item/shipping prices, captured availability, seller disclosures, return terms and original photos. They can return worth-investigating / not-worth / unsure, reasons and remaining questions in plain Chinese. These opinions are retained as feedback; missing eligibility/value/source fields require clarification before the formal independent score is computed. Reviewers must save their own judgments before seeing system decisions.

The runner loads public inputs and artifacts only, never gold. Initial media available at time zero is supplied before the first candidate inference; an actual delayed seller reply is a separate event. The source-price exporter verifies artifact hashes and puts the same item/shipping/currency/sale-type facts in blind HTML, text, rule CSV and machine-readable evidence. Review archives include the referenced media and its hashes. The two historical price corrections have a separate [adjudication sheet](evidence/purchase-quality-v2-20261106/价格补充裁决表.csv).

## Required regressions

- A pool with 28 worthwhile candidates can pass full-pool screening while only five are ranked and two are investigated.
- Filtering out a worthwhile candidate reduces recall; investigating a known unworthy candidate reduces allocation precision.
- A qualified candidate excluded before investigation remains a false negative with an explicit stage.
- USD 209.99 with unknown shipping is still visibly above a USD 200 maximum; an auction's current bid is visible without being labelled its final price.
- Zero price/shipping, mixed currencies, all-in versus before-tax budgets, multi-variant titles and altered artifacts are handled explicitly.
- Positive phone/camera recommendations occur through the actual worker/controller; negative or missing evidence cannot obtain the same result.
- Known storage is reused instead of re-asked; an 80% battery guarantee does not establish a 90% failure, while a current 89% observation fails a 90% requirement.

## Status

The [execution report](evidence/purchase-quality-v2-20261106/README.md) records the fixed metrics/exporters, positive phone/camera worker regressions, the actual native positive recommendation, the captured intermediate scope-expansion failure and exact usage. Six native calls cost approximately USD 0.0197 under the existing ledger estimate. Independent blind labels and a larger held-out phone/camera market-quality sample remain distinct from these completed engineering checks.
