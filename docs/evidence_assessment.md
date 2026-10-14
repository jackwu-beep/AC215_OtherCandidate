# Buyer requirement assessment

A tracker with a pinned buyer profile assesses that profile's active criteria.
Required criteria determine suitability; preferred criteria inform questions and
review without rejecting a listing. Explicit legacy goals for Activation Lock,
working condition and parts remain additional required checks. The profile
controls its six criteria, so overlapping old battery, carrier and screen goals
do not silently add hard requirements. Trackers without a profile retain the
existing goals-based planner and manual seller-contact workflow.

## Listing inputs and results

`POST /trackers` accepts the existing listing input plus the paired
`buyer_profile_id` and `buyer_profile_revision`. Optional `listing_facts` provides
advertised attributes with exact price units:

```json
{
  "model": "iPhone 13",
  "storage_gb": 128,
  "item_price": {"amount_minor": 35000, "currency": "USD"},
  "shipping_price": {"amount_minor": 1000, "currency": "USD"},
  "sale_type": "fixed_price"
}
```

These fields are advertised listing information, not independently authenticated
device facts. Model and capacity can also be extracted from explicit listing or
seller-reply spans. Ambiguous variant choices, tentative statements, RAM and free
storage do not count as total storage. Model matching preserves variants such as
Pro and Pro Max. Storage is a minimum in decimal GB; 1 TB means 1000 GB.

The budget uses typed fixed-price item cost plus known shipping, excluding tax.
Unknown shipping is not free shipping. Auctions, unknown sale type and the legacy
floating-point `asking_price` do not establish a budget match. Invalid currencies,
negative amounts and fractional cents are rejected. `POST /trackers/{id}/update`
can supply a complete replacement `listing_facts` object when advertised facts
change; omission preserves existing facts. Original snapshot and prior claims
remain available for review.
Updating the compatibility `asking_price` alone invalidates an older typed
subtotal instead of carrying a stale budget match forward. Reconfirm item price
and shipping through typed facts before relying on the budget result again.

When manually recording a seller reply, its optional `listing_facts` object uses
the same validation. For example, a confirmed item price and shipping quote can
resolve a previously unknown budget subtotal:

```json
{
  "event_id": "seller-quote-1",
  "expected_revision": 3,
  "request_id": "request_example",
  "message": "Seller confirmed a $350 item price and $10 shipping.",
  "listing_facts": {
    "item_price": {"amount_minor": 35000, "currency": "USD"},
    "shipping_price": {"amount_minor": 1000, "currency": "USD"},
    "sale_type": "fixed_price"
  }
}
```

Submit this action to `POST /trackers/{id}/reply`, using the actual outstanding
request ID and tracker revision. These facts are manually entered by the buyer
and labeled `facts_attribution: "buyer_entered_seller_confirmation"` on the saved
reply. They retain the reply source and raw typed values in the claim ledger;
they are not independently obtained from eBay or authenticated against the
seller's account. Dollar amounts are not guessed from reply prose, and missing
shipping is never assumed to be zero. A new quote that disagrees with an existing
advertised total remains conflicting until the buyer explicitly corrects the
named sources. Recording a quote does not rewrite the original listing snapshot.

For linked profiles, `record.analysis` includes the versioned assessment fields
alongside the existing planner's findings, gaps and draft question fields:

| Field | Meaning |
| --- | --- |
| `schema_version` | `2.0`, separate from the original v1 evidence bundles |
| `profile_ref` | The exact profile ID and revision used |
| `criteria` | Typed results for active required and preferred criteria |
| `auxiliary_requirements` | Explicit legacy Activation Lock, working-condition and parts checks that remain required |
| `suitability` | `SUITABLE`, `UNSUITABLE` or `INSUFFICIENTLY_VERIFIED` |
| `all_device_facts_independently_verified` | Always false; supplied evidence does not authenticate a dispatched phone |

Each criterion preserves its target, importance, declared and observed values,
source IDs, evidence scope, discrepancy details and an explanation. Use
`BuyerEvidenceAssessment` and `BuyerRequirementAssessment` from
`contracts/evidence_assessment.py` to validate the assessment portion. Additional
legacy planner fields remain outside these strict contracts.

`SUPPORTED` evidence can yield `MET` or `UNMET`. `UNKNOWN` and `CONFLICTING`
evidence always yield `UNKNOWN` and do not expose an observed value. A failed
required criterion or unavailable listing is unsuitable. An unknown required
criterion is insufficiently verified. Additional explicit legacy checks also
participate in suitability. A listing is suitable only with respect to its stated
required criteria and the documented evidence policy. A profile with no required
criteria and no auxiliary goals imposes no hard exclusion.
The auxiliary checks preserve the old planner's conservative rejection on an
explicit seller-disclosed failure, recorded separately as `declared_failure`;
that rejection does not turn a declaration into a verified device observation.

## Evidence and conflict policy

Model and storage claims establish advertised identity only. A readable,
associated device-information image can supply settings observations and reveal
disagreements. Battery and carrier results use the v2 scope
`seller_associated_settings`, separate from the original staged v1 fixtures.
Profile battery capacity and carrier lock require the
existing OCR workflow's associated, relevant settings image. Current battery
charge is not maximum battery capacity. Setting the old
`goals.evidence: "seller_statement"` does not relax these profile requirements.
Trackers without a buyer profile retain the legacy seller-statement option; it
still provides no independent authentication.

Sample or unassociated images cannot support a device requirement. Associating an
image means the seller asserted that it is the relevant unit; it does not prove
identity. RAG passages remain general guidance. Vision predictions are now stored
as provisional image observations during listing and seller-reply processing;
machine output alone cannot verify a screen requirement. See
[Screen-image assessment](vision_integration.md) for eligibility, score semantics,
provenance and manual review.

For profile assessments, all attributable active sources are considered together.
A newer claim does not
automatically replace an older one. A battery discrepancy remains `CONFLICTING`,
but admissible observations can yield `MET` or `UNMET` when all attributable
values give the same threshold outcome. `material_conflict` stays false and
`discrepancy` stays true; the original statements and `observed_values` remain
available. Cross-threshold conflicts stay `UNKNOWN`. Without admissible images,
positive seller claims still cannot meet the image-support requirement.
Explicit negative battery/carrier disclosures can stop a required purchase
without promoting the declaration to verified evidence: `declared_failure` is
recorded while the observation requirement remains `UNKNOWN`. Preferences do
not exclude the listing. Contradiction resolution still requires an explicit
correction rather than silently selecting the latest value.

Generic `exterior` images do not distinguish the front screen from the back of a
phone. A profile's screen criterion remains unknown after such a review unless
the buyer explicitly confirms a relevant front-screen image. A no-crack review
also requires sufficient screen coverage. The API now accepts explicit
front-screen metadata and human review alongside automatic classification;
uncertain, unrelated, or incomplete machine observations do not establish a
supported screen requirement. Unknown coverage can be supplemented by an explicit
whole-front review, while known partial coverage or an image-quality abstention
cannot establish no cracks. Existing generic exterior review remains compatible
with legacy records. Reuploads that contradict an established unit/sample
association or image metadata are rejected; explicit upgrades of unknown metadata
retain the earlier tracker revisions and observations.

## Explicit corrections and history

After obtaining better evidence, submit an action to
`POST /trackers/{tracker_id}/correct-evidence`:

```json
{
  "event_id": "battery-correction-1",
  "expected_revision": 4,
  "superseded_ids": ["listing:0"],
  "replacement_id": "image_example:battery_capacity_pct",
  "reason": "Seller confirmed the original reading was outdated; use the newly supplied screenshot."
}
```

Use the actual IDs returned by the tracker rather than these illustrative IDs.
The replacement must already exist, be eligible evidence of the same field, and
remain active. Correcting an observation requires another eligible observation;
a text claim cannot downgrade image evidence. The correction records the buyer's
explicit review decision, reason and source links. It does not independently
authenticate either source. Original claims and observations remain in the
ledger, with superseded IDs separated from active IDs in the result.

Existing SQLite tracker revisions preserve assessments before and after replies,
profile relinks, listing changes and corrections. The action uses existing
optimistic concurrency and event replay handling: stale writes and event-content
reuse return 409, and exact replay does not duplicate evidence or history.

## Questions and reassessment

Unknown required criteria receive question priority ahead of preferred criteria.
Questions distinguish a missing value, missing support, unit association and
conflicting claims. Existing feasibility limits, image budgets, seller refusals
and the two-confirmed-send limit still apply. A failed preferred criterion does
not halt questions for unresolved required criteria.

Profile attachment, detachment, relevant listing updates, seller replies and
explicit corrections trigger reassessment. Profile revisions remain pinned until
the buyer explicitly relinks. Seller messages remain drafts for manual contact;
the app never sends an eBay message automatically. Reviewing a supplied screen
image preserves an outstanding seller request so other requested evidence can
still be recorded, while invalidating superseded unsent drafts.

## Validation

The unit tests reuse the original synthetic workflow fixtures' inputs without
changing the seven-file fixture pack. They exercise normalized identity, exact
budgets, evidence eligibility, conflicts, corrections, required/preferred behavior,
revision history, replay and legacy compatibility. They are regression checks,
not a measured real-listing accuracy or buyer-outcome benchmark.

After installing the locked service dependencies, portable checks from the
repository root are:

```bash
PYTHONPATH=services/api/src:. TRACKING_ROOT=test/output/evidence-tests/runtime uv run --project services/api --frozen python -m unittest test.test_evidence_assessment test.test_buyer_profiles test.test_agent test.test_contracts -v
PYTHONPATH=. uv run --project services/api --frozen python scripts/export_schemas.py --check
PYTHONPATH=. uv run --project services/app --frozen python -m unittest test.test_evidence_assessment_schemas test.test_buyer_profile_schemas -v
PYTHONPATH=. uv run --project services/app --frozen python -m test.validate_json_schemas
```

The explicit test storage path protects ordinary native tracker data during API
module initialization. On Windows, set `PYTHONPATH` and `TRACKING_ROOT` through
PowerShell environment assignments and use semicolon-separated Python paths.

This machine's Git-ignored Phase 2 runner was used at the Phase 2 review baseline.
It uses the existing isolated Docker
project, cached images and separate test volumes. It mounts updated API source and
contracts read-only, writes reports under `test/output/phase2/`, and leaves the
original API/App and RAG manifest untouched. It performs no downloads, builds,
commits or volume deletion. Its baseline is pinned to that review's Git state;
for the current checkout, use the Phase 3 runner documented in
[Screen-image assessment](vision_integration.md). The original Phase 2 commands
were:

```bash
python3 data/cache/phase2/manage.py prepare
python3 data/cache/phase2/manage.py start
python3 data/cache/phase2/manage.py generate
python3 data/cache/phase2/manage.py tests test.test_evidence_assessment test.test_buyer_profiles test.test_agent test.test_contracts test.test_vision_data
python3 data/cache/phase2/manage.py tests test.test_evidence_assessment_schemas test.test_buyer_profile_schemas --service app
python3 data/cache/phase2/manage.py schemas
python3 data/cache/phase2/manage.py checks
```

`generate` writes only the two new assessment schemas and confirms all twelve
previous schemas remain unchanged. `refresh` reloads only the isolated API after
an approved source edit. `checks` runs live new and legacy workflows, actual OCR,
existing RAG and Vision execution, then restarts the isolated API and verifies
saved record/history persistence. `verify --allow-changed <path>` requires each
intended changed or new development file to be named explicitly and checks branch
refs, the original containers and logical SQLite/Qdrant data, frozen assets,
fixtures, manifests and service health. These helpers are specific to this
checkout and unavailable in a fresh clone.

Automatic eBay import, candidate ranking and the complete three-screen frontend
remain later development work. Automatic image classification and conservative
screen review are described in [Screen-image assessment](vision_integration.md).
