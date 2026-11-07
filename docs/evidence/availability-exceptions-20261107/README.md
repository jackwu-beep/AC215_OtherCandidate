# Availability and listing-scoped exception verification

The November 7 eBay response for listing `860119405240` reports `OUT_OF_STOCK`, available/remaining quantity zero, sold quantity one and an end date. The browser also showed that the listing had sold. The [original API response](ebay-sold-response.json) is retained separately from the November 6 frozen quality inputs.

The actual sold response was replayed through the production goal worker after a fixture-supported positive recommendation. The recommendation was removed, the candidate became `UNAVAILABLE`, and the refresh caused [zero additional model calls](actual-response-replay.json). This replay uses fixture models; the source-status lookup was real and used two read-only eBay HTTP requests. No paid model calls, seller messages, purchases or cloud deployments occurred in this round.

The [verification report](verification.json) records 1,248 passed shared tests with one explicitly skipped historical photo4 test, real isolated PostgreSQL execution, 36 passed App tests after the final exception badge change, six passed API tests and 18 current schemas. Tests cover stale preflights, 404 versus access/rate errors, multi-quantity listings, cancellation/version fencing, blocked seller communication, confirmation, user isolation, cross-listing proposal replay, unchanged evidence strength, positive recommendation with sufficient unit evidence, revocation and memory scope.

Browser checks exercised the actual new endpoint through the purchase workspace. The confirmation starts disabled until the checkbox is selected. Acceptance changes only the chosen phone's effective battery requirement to 89%; the original goal remains at 90%. With only a seller claim, the phone stays unverified and its draft asks for a current exact-unit screenshot at least 89%. Wear/scratch disclosures remain visible. The exception was then revoked. Screenshots: [confirmation](near-match-confirmation.png), [accepted exception still requiring evidence](accepted-exception-evidence.png).

The browser workspace is an isolated real-source replay with explicitly simulated models. Its fixture-only refresh allowance was expanded during repeated UI checks; the real shared provider allowance was not expanded. The user-facing trial token is not a cloud authentication configuration. The lifecycle/API behavior and polling limits are documented in [candidate lifecycle controls](../../candidate-lifecycle.md).

## Independent review follow-up

One external agent review was received. Its [original candidate labels](independent-review/01_候选标注表.csv), [plain-language feedback](independent-review/给评审填写.csv), [identity disclosure](independent-review/04_评审者信息.csv) and [audit report](independent-review/审计报告.md) are preserved without editing. Under the original frozen 90% goal it labels the 89% phone FAIL and the 99% photo-supported phone PASS. The latter's value grade is intentionally blank. This is one agent reviewer, not two human reviewers or a completed ranking benchmark.

Later user-approved exceptions and the later sale do not overwrite those frozen eligibility judgments. Market-wide Recall/Precision and value-ranking acceptance remain separate from this engineering regression.

The review also identified a missing-source packaging issue. Both original November 6 snapshot JSON files and the photo are supplied in [source-supplement](source-supplement/manifest.json), with their original hashes, without system decisions. This supplements the delivered materials; it does not rewrite the reviewer's earlier input or report.

The first listing's structured return terms and seller description conflict. That remains a seller-terms clarification rather than a new eligibility requirement; its original battery failure under a 90% goal is unchanged. A listing-level battery exception does not imply accepting other transaction terms.
