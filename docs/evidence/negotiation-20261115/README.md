# Negotiation and conversation closure acceptance

Date: 2026-11-15, America/New_York. Tested code: `a0296d97deb6863c5d14051a7ec36a3027bb8fed`.

| Check | Result |
| --- | --- |
| Dedicated acceptance | 69 tests × 4 consecutive runs = 276 executions; zero failures, errors or skips |
| Complete API regression | 1426 tests; zero failures or errors; one existing original-photo4 fixture skip |
| Complete App regression | 52 tests; zero failures, errors or skips |
| All API source line coverage | 89.04% |
| New negotiation module line coverage | 93.60% |
| Ruff and whitespace checks | Passed |

The dedicated suite exercises real SQLite and PostgreSQL storage, API requests and Streamlit component interactions. Seller transport and planning models are deterministic fixtures. Each repeat creates fresh state and asserts business decisions, provider send counts and analysis request counts.

## Business acceptance

| Condition | Required result |
| --- | --- |
| Firm price within buyer limits, all checks satisfied | Recommend the item; no new price message |
| Firm price with missing device evidence | Keep necessary evidence requests, stop price pressure |
| Firm price above the buyer limit | Compare alternatives; do not restart bargaining |
| Acceptable counteroffer | Stop bargaining and verify the executable price |
| Discount verified on the listing or checkout | Reassess and recommend only when the purchase checks pass |
| Old checkout confirmation or wrong item amount | Reject it as verification of a new negotiated price |
| Thanks or OK | No acceptance inference, new outgoing message or analysis request |
| Duplicate, restart, old draft or unknown send outcome | No duplicate provider send |
| Out-of-order reply or timezone offset | Preserve the correctly ordered final price |
| Cancellation, reply deadline or round limit | End further price proposals while retaining buyer limits |
| Unclear price or currency | Stop automatic price proposals and request price review |

## Evidence

- [Dedicated results and source hashes](dedicated.json)
- [API, App, coverage and CI gate results](regression.json)
- [Run 1](trial-1.log), [Run 2](trial-2.log), [Run 3](trial-3.log), [Run 4](trial-4.log)

The required API CI job now repeats dedicated acceptance four times and fails on any failure, error or skip. Its reports are included in the API artifacts. [Reproduction instructions](../../negotiation.md#strict-acceptance) describe the same command used locally.
