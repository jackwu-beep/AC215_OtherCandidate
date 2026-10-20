# Architecture and API reference

Use [setup](setup.md) to run the system and [app workflow](app_workflow.md) to use
it. This is the canonical reference for implemented backend behavior. Model
experiments belong in [Vision baseline](vision_baseline.md); release/restore
operations belong in [data versioning](data_versioning.md).

## Services, storage and data flow

```mermaid
flowchart LR
    Browser --> App[Streamlit App:8501]
    App --> API[FastAPI API:8000]
    API --> RAG[RAG:8001]
    RAG --> Qdrant[Qdrant:6333]
    API --> Vision[Vision:8002]
    API --> Store[SQLite and original attachments]
    API --> eBay[eBay Browse: explicit read-only import]
```

App waits for healthy API; API waits for healthy RAG and Vision. RAG depends on
Qdrant being started and validates the index before readiness. Qdrant has no
Compose healthcheck. Only App/API ports are published. Normal `.env` settings can
override host ports without changing internal Compose DNS.

API owns SQLite `tracking.sqlite3`, immutable revisions, replay events, profiles,
eBay previews/import links, inspection runs/caches and content-addressed original
attachments in `tracking_data:/app/runtime`. Qdrant owns `qdrant_data:/qdrant/storage`.
RAG and Vision mount model/data/config assets read-only at runtime; explicit
tools jobs use writable overrides. Network/OCR work stays outside write
transactions. No persistent collector/training/agent container is required.

The current loop is source snapshot → attributable claim extraction → photo
inspection → guidance retrieval → requirement assessment → useful question draft
→ confirmed manual send → supplied reply → reassessment/history. Rule extraction
retains source wording/spans. The optional DeepSeek extractor is regex-gated,
validated and falls back to rules; credentialed quality has not been evaluated.
Selected eBay import and template drafting introduce no LLM calls.

## Contracts and buyer requirements

Root `contracts/` separates the original v1 evidence bundles, v2 buyer profiles
and requirement assessments, and v3 provisional Vision observations. Tracking
endpoint payloads are not advertised as the old v1 bundle. The generated JSON
schemas come from `scripts/export_schemas.py`; Pydantic also enforces semantic
and source-reference invariants. See [contract/fixture details](../contracts/README.md).

Profiles have stable IDs and immutable numbered revisions. Each criterion uses
`importance: required | preferred | unused` plus a typed `target`; omitted/null
criteria normalize to unused with no hidden requirement.

| Criterion | Canonical target and meaning |
|---|---|
| `model` | Exact iPhone model; preserve Pro/Pro Max/Plus/mini distinctions |
| `storage` | Minimum positive integer GB; decimal 1 TB = 1000 GB |
| `budget` | USD integer cents; maximum fixed item price plus known shipping, excluding tax |
| `battery` | Minimum Maximum Capacity percentage, 0–100; not current charge |
| `carrier` | Locked/unlocked; independent of Activation Lock |
| `screen` | `no_visible_crack`; does not establish touch/display functionality |

Ambiguous identity, unsupported currencies, bools used as numbers, floating-point
dollar amounts, fractional cents, nonfinite values and unknown keys are rejected.
No currency conversion or model guessing occurs. A creation example:

```json
{
  "name": "Used iPhone",
  "requirements": {
    "model": {"importance": "required", "target": "iPhone 13"},
    "storage": {"importance": "required", "target": 128},
    "budget": {"importance": "required", "target": {"amount_minor": 40000, "currency": "USD"}},
    "battery": {"importance": "required", "target": 90},
    "screen": {"importance": "preferred", "target": "no_visible_crack"}
  }
}
```

A tracker pins the complete profile snapshot separately from its listing source.
Both profile ID and revision must be supplied together. Editing a reusable
profile does not change linked trackers until explicitly relinked; detach with
both link fields null. Profiles control their six criteria. Explicit legacy
Activation Lock, working-condition and parts goals remain auxiliary required
checks; overlapping legacy battery/carrier/screen goals cannot override a profile.
Trackers without a profile retain the legacy goals-based planner.

Typed `listing_facts` can include `model`, `storage_gb`, `item_price`,
`shipping_price` and `sale_type`. Prices use `{amount_minor, currency}`. Unknown
shipping is not free, auction bids are not fixed purchase totals, and legacy
floating `asking_price` cannot establish a budget match. Updating that legacy
price invalidates a prior typed subtotal until typed facts are reconfirmed.
Replies may contain buyer-entered typed seller quotes, attributed to the reply;
prices are not guessed from prose or authenticated against the seller's account.

## Evidence, conflicts and questions

Keep seller claims, image observations, requirement outcomes and general
guidance distinct. Relevant quoted claims support advertised identity only.
Positive profile battery/carrier results need readable, associated settings
evidence; the legacy seller-statement option does not relax profile policy.
`seller_asserted_unit` records the claimed association, not independent identity.
Sample/unassociated images and RAG passages cannot verify an offered phone.

Each criterion retains target/importance, declared and observed values, source
IDs, scope, discrepancy/material-conflict flags and an explanation. Required
failures or unavailable listings yield `UNSUITABLE`; unknown required criteria
yield `INSUFFICIENTLY_VERIFIED`. Preferred criteria do not reject a listing.
`SUITABLE` is limited to the selected criteria/evidence policy;
`all_device_facts_independently_verified` remains false.

Unknown or materially conflicting evidence leaves the requirement UNKNOWN.
A 92%/93% discrepancy can still yield MET against 90% when admissible sources
agree on the threshold outcome; retain both values rather than erase the
discrepancy. A 92%/87% conflict crosses that threshold and remains UNKNOWN.
An explicit seller-disclosed hard failure can stop a purchase while the
observation requirement remains unverified (`declared_failure`).

All active attributable sources are considered. Newer text does not silently
replace older evidence. Explicit correction names existing superseded source IDs,
an eligible active replacement of the same field, and a reason. A text claim
cannot replace a qualified observation. Ledger entries/history remain; active
assessment filters superseded observations for both profile and legacy paths.

The field registry and planner prioritize required, decision-relevant gaps,
resolve existing evidence first, check seller access/dispatch feasibility and
use bounded templates. Drafts allow at most three questions/two requested images;
remaining gaps stay in backlog. A run can inspect more existing gallery photos
than the outreach image budget. No useful request is a valid result. Sealed,
inaccessible or unpowered phones are not asked for impossible settings photos;
unassigned batch stock calls for dispatch guarantees rather than sample-unit proof.
Unavailable tools are processing errors, not fabricated seller gaps. Refused
evidence paths are not repeatedly requested. At most two confirmed sends apply
(initial plus one follow-up); no background polling or automatic sending exists.

## Photo inspection and screen review

Persisted inspection runs use two shared photo workers, at most 12 gallery
photos per run and a 120-second execution deadline. Later gallery references
remain available. Settings-page types are suggestions from OCR; unknown views
and offered-unit association remain unresolved.

Tesseract uses mode 6, then mode 12 when no applicable reading is found. Battery
capacity requires a Maximum Capacity label, a valid 0–100 percentage and plausible
label/value geometry. Original bytes, SHA-256, attempts and word bounding boxes
are retained. Cache keys include bytes, metadata and engine versions. Each run
saves its buyer-reference snapshot. Raw readings are displayed immediately;
qualification and requirement outcomes are separate fields.

Tracker results apply only at their expected revision. Reinspection retracts
obsolete active observations but preserves history. Stale runs cannot overwrite
replies or metadata edits. Restart marks pending runs interrupted; retry uses a
new event ID. A late worker cannot recreate a removed tracker.

Eligible automatic screen inputs declare `view: front_screen`,
`relevance: phone_front`, `coverage: full | partial | unknown` and an association.
Only front/relevant images invoke Vision. Scores are uncalibrated softmax values.
The classifier threshold is 0.5; API's separate 0.9 integration floor is a
conservative heuristic, not calibration. Complete high-score images can carry a
provisional boolean, while uncertain/abstained/skipped/unavailable/invalid results
carry no definitive requirement value. API checks image/hash correspondence,
probability/label agreement and the approved model provenance pin.

Human screen review is separate: a crack finding requires a confirmed phone
front; a no-crack finding also needs adequate coverage. An explicit whole-front
review can establish previously unknown coverage, but cannot override known
partial coverage or unusable/blank-image abstention. Low classifier confidence
does not preclude reviewing an otherwise usable image. Machine/human disagreement
is displayed without overriding admissible human evidence. No view, stock-photo,
unit-identity or whole-device detector is claimed.

Image bytes are deduplicated. Unchanged reuploads reuse processing; explicit
unknown-to-known metadata upgrades retain provenance. Contradictory established
metadata is rejected; use the revision-checked correction/reinspection action
instead. Reviews invalidate unsent drafts as needed while preserving outstanding
requests for other evidence.

## eBay import contract

Only explicit HTTPS eBay US listing URLs are resolved through fixed Browse
endpoints. Server-side application OAuth supplies the token. Preview and confirm
are separate operations; exact variant selection is required. Raw responses,
canonical identity, timestamp and content hash persist in SQLite. Confirmation
requires a preview no older than 30 minutes, except opening an existing import.
Environment/marketplace/item-variant identity prevents duplicate trackers.

Item specifics and description become advertised facts/quoted claims. HTML
scripts/styles are excluded from retained extraction text; full original API
content survives the 20,000-character assessment limit. Only known fixed USD
shipping supports the typed subtotal. Missing/calculated/differing shipping,
auctions and unsupported currencies remain unresolved. Imported battery text
cannot become an OCR observation. A confirmed import accepts a finished/partial
inspection from that preview, or up to four explicitly selected gallery images.

New imports return 201 with `{tracker, created:true}`; duplicates return 200 with
`created:false`. Invalid input/variants/expired previews/ended or unavailable
stock return 422; configuration 503; authentication/access 401/403; missing item
404; rate limit 429; upstream/network failure 502; timeout 504. Tokens, credentials
and upstream error bodies are not returned. Future discovery can feed this same
preview/review flow without changing evidence semantics.

## API operations and concurrency

Use `/docs` on the configured API host port for full schemas. Actions use an
`event_id` and `expected_revision`; stale writes or changed content under an
existing event ID return 409. Invalid input returns 422, missing records 404.
Exact replay does not duplicate evidence/history. Profile-update replay returns
its original revision; tracker replay preserves its latest-tracker behavior.

| Operation | Behavior |
|---|---|
| `POST /trackers`, `GET /trackers`, `GET /trackers/{id}` | Create/list/read; optional creation ID makes submission retries safe |
| `GET /trackers/{id}/history` | Immutable tracker revisions |
| `POST /trackers/{id}/update` | Explicit listing/context/fact changes |
| `POST /trackers/{id}/sent`, `/reply`, `/follow-up` | Confirm manual/demo send, record a matching reply or explicitly draft one follow-up |
| `POST /trackers/{id}/buyer-profile` | Pin/relink a profile revision or explicitly detach |
| `POST /trackers/{id}/correct-evidence` | Named supersessions with existing replacement and reason |
| `POST /trackers/{id}/review-image` | Human front-screen/coverage/crack review |
| `POST /trackers/{id}/image-metadata` | Correct photo metadata with a reason and start reinspection |
| `GET /trackers/{id}/images/{image_id}` | Original stored bytes |
| `DELETE /trackers/{id}` | Confirmed permanent removal of any listing source |
| `POST/GET /buyer-profiles`, `GET /buyer-profiles/{id}` | Create/list/read reusable profiles |
| `GET /buyer-profiles/{id}/history`, `/revisions/{revision}` | Historical profile revisions |
| `PUT/DELETE /buyer-profiles/{id}` | Replace name/full criteria, or confirmed permanent removal |
| `POST /ebay/previews`, `GET /ebay/previews/{id}` | Fetch/reload saved sanitized review data; no tracker yet |
| `POST /ebay/imports`, `GET /trackers/{id}/ebay-source` | Confirm a preview or inspect saved raw source |
| `POST /inspections`, `GET /inspections/{run_id}` | Start/replay and poll saved progress/findings/reference |
| `GET /inspections/{run_id}/images/{image_id}` | Original run image |
| `POST /retrieve`, `POST /vision/predict`, `GET /capabilities` | Service gateways and available functionality |

Inspection start bodies use either `{event_id, preview_id}` or
`{event_id, tracker_id, expected_revision, image_ids?, gallery_start?}`. Photo
metadata actions include image ID, view, association, relevance, coverage and
reason. Human review includes `visible_crack`, `front_screen_confirmed` and
`sufficient_coverage`. Evidence correction uses `superseded_ids`, `replacement_id`
and `reason`. Use actual source IDs returned by the tracker.

Removal bodies are `{expected_revision, confirmation:true}`. Tracker removal
atomically deletes revisions/events/import links, invalidates pending inspections
and allows clean reimport. Shared original images, source previews and reusable
profiles remain. Profile removal deletes reusable revisions/events while pinned
tracker/run snapshots survive. No deletion rewrites an unrelated record.

## RAG pipeline and source applicability

`config/rag_sources.json` selects seven frozen English Apple documents and four
eBay sources. Source/model/index manifests record URLs, editions, timestamps,
hashes and pinned revisions. Collection reuses saved bytes; changed live content
requires a new corpus version. The reviewed cellphone-grading PDF rejects an
unreviewed SHA-256 and preserves page/grade-specific cells instead of flattening
columns. Frozen HTML/PDF, sections and chunks are Git-tracked; weights, vectors
and snapshots are also available in the DVC release.

Section-aware chunks target 180 wordpieces with 30 overlap, including title and
heading under the embedding model's 256-token limit. The v2 corpus yields 80
sections/102 chunks (longest input 217 tokens). Pinned MiniLM generates normalized
384-dimensional vectors. Qdrant cosine search selects 20 candidates, then returns
three distinct sections by default. Optional cross-encoder reranking uses the
same candidates; it is disabled by the frozen development-selection rule.
Source IDs, offsets, scope, index hash and model revisions accompany results.
Cosine scores and reranker logits are not confidence. See the [MS2 report](InspectBeforeBuy_MS2.md)
for measured retrieval results and the saved input/output trace.

`POST /retrieve` accepts `{query, top_k?, rerank?, scope?}`. Scope can select
publisher, US marketplace, cellphones category, explicit refurbished program and
condition grade. Refurbished-grade filters require program scope. Unknown filters
return 422. Used listings cannot inherit refurbished battery thresholds; generic
guidance may accompany matching scoped sections. Program membership must be
established from authoritative listing metadata, not inferred from an adjective.

The frozen Seller Center-linked grading edition records Certified 100% with new
battery/OEM parts, Excellent 85%, Very Good 85% and Good 80%; the latter grades
permit non-OEM parts. These are that edition's program criteria, not measurements
of the offered device. Its term "battery life" is not a specified health-reading
procedure. Other editions may differ, and the page-6 appearance summary does not
classify arbitrary scratch sizes. Never mix editions or apply a grade's minimum
as proof that the buyer's stricter target is met. Chinese retrieval has not been
validated.

## Remaining work

The local workflow and selected-listing Browse adapter are implemented. Search,
ranking, automatic messaging, MCP, background polling, price evaluation and
Vertex orchestration are not. Future LLM extraction should return source-linked
claim candidates and be compared against rules on frozen labelled listings;
the assessment engine should continue deciding requirements.

Before autonomous planning, label decision-relevant gaps and feasible requests,
including no-request cases, and evaluate source precision, unsupported claims,
critical-gap recall, redundant/impossible asks, latency and cost. Use seller/
content-grouped splits and keep real versus synthetic examples distinct. Before
live messaging, verify authorized account scopes, delivery reconciliation and
deduplication. Price claims need matched sold comparables or repair quotes, not
invented penalties. Vision's next experiment is an independently reviewed
seller-photo test set before augmentation/backbone tuning.
