# Price negotiation and conversation closure

A buyer can prepare an item-price proposal from **Listing details → Price discussion**. The buyer sets the first offer, highest item price and maximum proposals. Prices exclude shipping and tax. The proposal ceiling is capped at the current asking price and the purchase budget including known shipping. Each outgoing proposal uses the existing exact-message approval and buyer-account checks.

## Outcomes

| Seller response | Result |
| --- | --- |
| A firm price that meets the buyer's limits and all reviewed conditions | Recommend the item to the buyer and end price communication |
| A firm price above the buyer's item-price limit | Compare alternatives; do not offer again |
| A firm price with remaining device checks | End bargaining and continue only necessary evidence requests |
| A counteroffer within the buyer's limit | Stop bargaining and verify that the quoted price is usable |
| A higher counteroffer with rounds remaining | Prepare a bounded counteroffer for exact approval |
| A rejection or exhausted round limit | End bargaining |
| An unclear price reply | Request buyer review; prepare no automatic price message |
| A seller clarification after an unclear reply | Reassess the price without another outgoing request |
| Thanks or OK | Preserve the current decision and send nothing |
| No response before the discussion deadline | Show the discussion as expired and disable its draft |

Ending a discussion does not remove its buyer price limit. A firm-price decision cannot be restarted by submitting another event ID against the same listing and purchase conditions. Listing or requirement changes invalidate the old draft. Evidence requests remain independent of price discussions.

## Enforced boundaries

The controller rewrites a combined price-pressure/evidence question to request only the missing evidence. Price proposals for a purchase goal must use the bounded negotiation channel; ordinary evidence messages and the older investigation sender cannot bypass its amount or round limits. Both senders reject further price requests after discussions close. The goal sender checks current persisted negotiation state, exact text, revision, buyer identity, listing identity and prior send outcomes.

An outgoing request with an unknown provider outcome remains blocked from resend. Repeated inbox messages are applied once. Old messages encountered while polling a later proposal do not reapply earlier responses. Seller timestamps are compared as timezone-aware instants; an older price response cannot overwrite a newer final price.

Price-only responses and acknowledgements do not invalidate completed device checks or consume another analysis request. A combined price and device-evidence response still enters evidence assessment. A refusal to provide evidence remains an investigation event.

## Verifying a negotiated price

A seller quote is recorded separately from marketplace prices. Purchase eligibility waits until either a refreshed listing confirms the quoted price without changing the other item facts, or the buyer confirms its actual all-in checkout total and exact quoted item amount.

Checkout confirmation is bound to the listing, delivery location and this seller quote. A previous checkout confirmation cannot verify a new negotiated price. The item amount must match the quote, and the total must cover that amount plus known shipping. The existing reviewed evidence, budget, freshness and availability checks still apply. The application records the buyer's decision and does not submit an order.

## API

`POST /v1/goals/{goal_id}/candidates/{candidate_id}/negotiation`

Start fields: `event_id`, `expected_revision`, `offer_item_minor`, `max_item_minor`, `max_rounds` (1–3, default 2), `reply_hours` (1–72, default 24). `action: cancel` ends the discussion. The reply deadline is capped by the purchase deadline.

The goal view exposes `negotiation_summary`, buyer advice and an optional exact pending proposal. Proposals use the existing `/messages` endpoint. `/checkout-total` accepts `item_minor` for checking a quoted item price alongside the all-in `total_minor`.

## Strict acceptance

Run the dedicated acceptance against an isolated PostgreSQL database:

```sh
IBB_TEST_POSTGRES_URL='postgresql://USER:PASSWORD@127.0.0.1:PORT/TEST_DATABASE' \
  services/api/.venv/bin/python scripts/accept_negotiation.py
```

The default is four complete repetitions. Each repetition covers seller-language cases, business workflows in SQLite and PostgreSQL, authenticated API behavior and the actual Streamlit price-discussion component. Any failure, error or skip fails dedicated acceptance. Logs and a source-hashed JSON summary are written to `test/output/negotiation-acceptance/`.

The API CI job also requires these four clean repetitions after its full regression suite. Dedicated logs are included in the API test artifacts, and a failed or skipped dedicated check fails the required CI gate.

Required business checks include firm-price purchase advice, unresolved evidence, explicit buyer price limits, bounded counteroffers, no reply, cancellation, exact approval, duplicates, cold restart, unknown send outcomes, stale listing facts, out-of-order messages, timezone offsets, quote verification and blocked saved price drafts. Tests assert provider send counts and analysis request counts as well as the final decision.

Run the complete API/database suite with coverage, the App suite and Ruff as described in [test/README.md](../test/README.md). Dedicated acceptance and the full regression results accompany the release evidence.
