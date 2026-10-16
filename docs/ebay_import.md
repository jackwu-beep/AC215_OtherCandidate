# Import an eBay listing into the tracking board

This post-MS2 extension completes the selected-listing workflow. It uses the
read-only Browse API, existing extraction rules, OCR, Vision and assessment.
Seller messages and replies are still handled manually. There are no LLM calls
or autonomous agent decisions in the import path.

## Setup

Keep the eBay App ID (Client ID) and Cert ID (Client Secret) in local `.env`:

```dotenv
EBAY_ENVIRONMENT=production
EBAY_MARKETPLACE_ID=EBAY_US
EBAY_CLIENT_ID=<your App ID>
EBAY_CLIENT_SECRET=<your Cert ID>
```

The implementation uses application OAuth client credentials; no buyer login
is required for this read-only listing workflow. Credentials are passed only
to the API container. `secret.txt` stays Git-ignored and is excluded from the
Docker build context. It is not parsed by the running app. Never put credentials
in a listing URL, request body, test fixture or source commit.

With the dependency services already running:

```bash
docker compose build api app
docker compose up -d --no-deps --no-build --wait api app
```

`make run` also starts the complete stack. Native startup reads the same eBay
variables from `.env`. Existing manual inputs and demos remain available when
eBay is not configured. Production keysets must have the appropriate Browse
access; configuration alone does not prove access. See the official
[Browse API](https://developer.ebay.com/develop/api/buy/browse_api) and
[Buy API access requirements](https://developer.ebay.com/api-docs/buy/buy-requirements.html).

## App workflow

1. Open **Tracked listings → Add listing → eBay URL** at http://localhost:8501.
2. Paste an HTTPS eBay US listing URL, select a buyer profile/revision or manual
   requirements, then click **Fetch listing preview**. The inspection displays
   that saved requirement reference.
3. For variants, select the exact option on Review listing, then load it.
4. Inspection progress automatically processes up to 12 gallery photos with two
   workers, then opens Review listing. Unrecognized views and association remain
   unresolved; all gallery references are preserved.
5. Review advertised facts, photo readings and requirements. Select a reusable
   buyer-profile revision or use the requirement controls.
6. Confirm import to open the listing workspace. Under Evidence, correct photo
   type/association and rerun existing images; screen results need human review.
7. Use Conversation to record manual sends/replies, and Overview to compare
   reassessment outcomes. Use History for raw source, hashes and diagnostics.

See [guided workflow](guided_workflow.md) for navigation, retries, permanent
removal, photo-4 OCR and the inspection API.

For example, https://www.ebay.com/itm/820232774546 was used for the read-only
Production connectivity check. Live listing contents and availability can change.

Repeated confirmation or a new preview of the same environment/marketplace/item
variant opens the existing tracker without changing its buyer requirements,
messages, evidence or original source. Change requirements explicitly using the
existing update/profile APIs. Other variants get separate trackers.

## Extraction and evidence boundaries

- Explicit model and storage item specifics normalize to typed advertised facts.
  Original title/description and item-specific wording remain available to rules.
  Ambiguous or unsupported values are not guessed.
- Prices use exact USD cents. Foreign-currency conversions are not treated as
  exact USD purchase prices. Auction bids do not establish a fixed-price total.
- Shipping counts only when returned options establish the same explicit fixed
  USD cost. Missing, calculated or differing shipping costs leave the total unknown.
- HTML is reduced to retained plain text for extraction; script/style content is
  excluded. The full original API response remains saved, including text beyond
  the current 20,000-character assessment limit.
- Battery and carrier statements remain claims. OCR must use applicable settings
  images and qualified offered-unit association before supporting those criteria.
- Vision predictions are provisional. Screen results still require qualified
  explicit human review. RAG provides general guidance, not facts about this phone.

The workspace **History** tab shows fetch time, canonical identity, warnings and the
original-response SHA-256. **Show original eBay response** retrieves the saved
source, including all gallery references. Preview data and raw responses persist
in SQLite alongside the tracking volume. Confirming a new import requires a
preview no older than 30 minutes. Previously imported sources are retained.

## API

| Operation | Purpose |
| --- | --- |
| `POST /ebay/previews` | Fetch `{ "url": "https://www.ebay.com/itm/..." }`; return preview ID, source metadata and normalized item/variant choices; no tracker created |
| `GET /ebay/previews/{preview_id}` | Reload saved review data after refresh |
| `POST /ebay/imports` | Confirm a stored exact-item preview with requirements/profile and a completed inspection ID or up to four explicitly selected images |
| `GET /trackers/{tracker_id}/ebay-source` | Retrieve that tracker's immutable saved preview and raw API responses |

An import body uses the existing `goals`, `context`, `buyer_profile_id` and
`buyer_profile_revision` forms:

```json
{
  "preview_id": "ebp_returned_by_preview",
  "confirmation": true,
  "goals": {"minimum_battery": 90.0},
  "images": [{"image_index": 0, "view": "battery_settings", "association": "unknown"}]
}
```

Images reference indices from the saved gallery, not arbitrary URLs. Optional
`relevance` and `coverage` use the existing image metadata enums. With a buyer
profile, supply both profile ID and revision; that pinned profile owns shared
criteria. The importer cannot enable LLM extraction or replace source facts
with client-provided values.

New imports return 201 with `{tracker, created: true}`; duplicates return 200
with `{tracker, created: false}`. Invalid URL/confirmation, unresolved variants,
old previews, ended listings and reported out-of-stock items return 422.
Authentication/permission failures return 401/403, unavailable items 404, rate
limits 429, upstream/network failures 502, missing configuration 503 and timeouts
504. Upstream error bodies, credentials and tokens are not returned.

## Verification

```bash
make ebay-check
```

These tests use explicitly synthetic saved responses under
`test/fixtures/ebay_v1/`, an in-memory HTTP transport, real container OCR and
temporary SQLite storage. They cover normalization, variants, failures, source
preservation, duplicate/concurrent imports, transaction rollback, profile
assessment and the reply loop. No real eBay calls or seller contact occurs.

`test/ebay_ui_server.py` provides a fixture-backed API with real OCR/Vision/RAG
for `python -m test.ebay_ui_smoke --api <isolated-server-url>`. Use a temporary
`TRACKING_ROOT`; the UI check requires an empty tracker board and must not target
the normal app. Its synthetic endpoints exercise preview, confirmation, image
association, manual replies, deduplication, variants and pinned profile revisions.

The future LLM experiment should compare rules alone against rules plus bounded,
source-attributed extraction on the same labelled listings before changing
assessment behavior. Agent-led discovery and automatic messaging are separate work.
