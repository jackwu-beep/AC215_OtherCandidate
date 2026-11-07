# Listing availability and buyer-approved exceptions

A candidate can satisfy the buyer's requirements at capture time and become unavailable later. Device eligibility and current purchase availability are separate states. Frozen evaluation inputs and their original labels are retained when a live listing sells.

## Availability checks

Before starting or resuming a candidate investigation, a listing snapshot older than five minutes is refreshed through the marketplace adapter. The refresh consumes the goal's detail allowance, not a model request. If the allowance is exhausted or the refresh fails, paid investigation stays paused; old inventory is not treated as confirmed availability.

An ended listing, an out-of-stock response, or a zero remaining quantity marks the candidate `UNAVAILABLE`. An eBay 404/410 also makes the listing unavailable, without asserting that a sale was necessarily the cause. Authentication failures, rate limits and timeouts remain fetch errors rather than claims that an item sold. Sold quantity by itself does not disqualify a listing with units still remaining.

On confirmed unavailability, the controller withdraws recommendations, cancels queued goal/candidate work and research jobs, and fences already claimed jobs using their candidate version. Seller sends and automatic conversation polling stop for that candidate. Historical evidence, completed model receipts and prior decisions remain available for review. A model request already dispatched before the status change cannot have its cost undone; its stale result cannot restore the recommendation.

This is polling with bounded refresh allowances, not a real-time marketplace sale notification. Opening the external listing does not itself notify the backend of its new status. The next explicit/scheduled refresh or investigation preflight obtains the latest API state.

## Near matches

An explicit numeric mismatch remains excluded from automatic investigation. A close discrepancy can be shown as a near match, without claiming that it is good value. Percentage conditions permit suggestions within two percentage points; other supported numeric conditions use a five-percent proximity band. Model/variant scope, price conditions, unavailability and the user's rejection are still enforced. Unknown or conflicting values do not create a numeric exception proposal.

The buyer must confirm the exact listing and the displayed replacement condition. For example, accepting battery health at least 89% for one phone does not change the goal's at-least-90% requirement or other candidates. The confirmation is bound to the goal, candidate, current version and requirement. It is idempotent and can be revoked. A changed requirement revision or a changed disclosed value invalidates the exception.

Evidence strength is unchanged: accepting 89% does not turn a seller claim into an observed battery-health reading. The investigation still requests the required exact-unit evidence and checks disclosed wear/scratches against listing photos, asking for close-ups where unclear. Approved recommendations retain an explicit exception badge and comparison-table annotation. Shared goal memory exposes the accepted listing exception to workers while keeping the original goal requirements.

Frozen benchmark labels are not rewritten after this interaction. An original 89%-versus-90% FAIL remains a FAIL under the original conditions; the later buyer-approved decision is a separate negotiated context.

## API

`GET /v1/goals/{goal_id}` returns `near_match_options` and `accepted_exceptions` per candidate. Proposal identifiers are server-generated; clients cannot supply arbitrary replacement predicates.

`POST /v1/goals/{goal_id}/candidates/{candidate_id}/exceptions` accepts:

```json
{
  "event_id": "a-unique-client-event",
  "expected_revision": 12,
  "candidate_version": 3,
  "action": "accept",
  "requirement_id": "battery",
  "proposal_id": "copy-the-current-proposal-id-from-the-goal-response",
  "confirmed": true
}
```

For `revoke`, use a new event ID, the current revisions and the same requirement ID; omit `proposal_id`. Successful mutations return the updated goal. Unconfirmed/invalid proposals return 422, stale revisions return 409, and another owner's goal returns 404. Refresh remains `POST /v1/goals/{goal_id}/actions` with `action: refresh_candidate` and the candidate ID. Investigation uses the existing candidate feedback/continuation endpoints and durable worker queue.

## Verification

The [November 7 evidence](evidence/availability-exceptions-20261107/verification.json) includes the actual eBay sold response, its replay through the real worker, browser screenshots, SQLite/PostgreSQL tests and native-call accounting. The API lookup used two read-only HTTP requests and no paid model calls. Fixture models used in the browser and integration tests are explicitly marked as simulated. They do not replace a native-model quality benchmark.
