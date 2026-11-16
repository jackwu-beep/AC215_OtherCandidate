# Bounded price channel acceptance

Date: 2026-11-15, America/New_York. Tested source: `626254b8c471ee14a63f211dc0bcfb1c36a92cef`.

| Check | Result |
| --- | --- |
| Dedicated business acceptance | 73 tests × 4 consecutive runs = 292 executions |
| Dedicated failures, errors and skips | 0 |
| Complete App regression | 52 tests; zero failures, errors or skips |
| Ruff and whitespace checks | Passed |
| Tested source hashes | Matched every recorded file |

The four runs exercise fresh SQLite and PostgreSQL state, authenticated API requests and Streamlit interactions. They assert final decisions, provider send counts and analysis request counts. Seller responses and planning models use deterministic fixtures.

## Required outcomes

| Trigger | Assertion |
| --- | --- |
| Seller states the price is firm; all reviewed purchase conditions pass | Recommend purchase and send zero additional price messages |
| Seller states the price is firm; device evidence is missing | Continue necessary evidence requests and send zero additional price messages |
| Firm price exceeds the buyer's limit | Compare alternatives and block another price proposal |
| Acceptable or accepted price | Stop bargaining and verify the listing or checkout price before recommending purchase |
| Proposal count or deadline reached | Disable drafts and reject dispatch |
| Duplicate callback, old draft, restart or unknown send outcome | No duplicate provider send |
| Evidence question contains an offer | Rewrite it into an evidence question; reject the saved combined message at send |
| Older investigation approval or dispatch contains an offer | Reject it before provider delivery |
| Thanks or OK | Preserve the decision, with no new outgoing message or analysis request |

All purchase-goal price proposals use the typed negotiation channel with its buyer limit and round count. This follow-up adds explicit approval and dispatch checks to the older investigation sender as well as the purchase-goal sender.

## Results

- [Four runs and source hashes](dedicated.json)
- [App regression](app.json)
- [Run 1](trial-1.log), [Run 2](trial-2.log), [Run 3](trial-3.log), [Run 4](trial-4.log)
- [Full feature regression and coverage evidence](../README.md)
- [Completed baseline CI: all 12 checks passed](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/43774095846)

The mandatory [milestone4 CI](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/workflows/pr-checks.yml?query=branch%3Amilestone4) reruns the full API/PostgreSQL suite, these four clean repetitions, the service suites, container builds and full browser user flow for the pushed revision. The API job has a 45-minute budget for the full suite and all four repetitions. API summaries, coverage and dedicated logs are published in its `api-test-reports` artifact. [Reproduction command](../../../negotiation.md#strict-acceptance).
