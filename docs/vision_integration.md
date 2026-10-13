# Screen-image assessment

The API uses the existing Vision service's frozen ResNet-18 backbone and trained
screen-crack head when eligible images are attached to a new listing or seller
reply. OCR settings extraction, RAG guidance, manual seller contact, and SQLite
tracking continue through their existing services. The standalone Vision preview
is still available.

## Upload and review

Each entry in the existing `images` array for `POST /trackers` or
`POST /trackers/{id}/reply` can include explicit front-screen metadata:

```json
{
  "data_base64": "<base64-encoded PNG or JPEG bytes>",
  "view": "front_screen",
  "association": "seller_asserted_unit",
  "relevance": "phone_front",
  "coverage": "full"
}
```

Replace the illustrative encoded-data placeholder with actual image bytes. Other
views include the existing settings views, `exterior`, `other`, and `back`.
`relevance` defaults to `unknown`, with `phone_front` and `unrelated` as explicit
alternatives. `coverage` defaults to `unknown`, with `full` and `partial` as explicit
alternatives. Existing clients can omit these added fields. Only `front_screen`
plus declared `phone_front` relevance triggers the classifier; settings images
continue through OCR. Existing PNG/JPEG validation, attachment limits and request
image budgets still apply.

After inspecting the image, record a separate human review at
`POST /trackers/{id}/review-image`, using the tracker revision and actual image ID:

```json
{
  "event_id": "review-screen-1",
  "expected_revision": 1,
  "image_id": "<stored image ID>",
  "visible_crack": false,
  "front_screen_confirmed": true,
  "sufficient_coverage": true
}
```

The two explicit review confirmations describe the buyer's assessment of the
image. They do not prove unit identity. Exact action replay retains existing
idempotence; stale revisions are rejected. The Streamlit upload and evidence
review controls expose these declarations and show provisional model observations
without presenting them as verified requirements. Review confirmations are scoped
to the tracker, so listings sharing the same photo do not inherit each other's
review checkbox state.

An explicit front confirmation can establish the reviewed view of an older,
generic `exterior` image; the original upload label is retained in history.
An unknown coverage label can be supplemented by the buyer's explicit whole-front
review. A known `partial` upload cannot establish no cracks, even when the review
checkbox claims sufficient coverage. Known image-quality or invalid-image
abstentions, including a blank image, also remain ineligible for a definitive
screen result despite caller labels. Supply a replacement photo for these gaps.
Low model scores remain provisional signals and do not prevent a qualified human
review of an otherwise usable image.

Human review invalidates unsent drafts as needed, while preserving an outstanding
seller request. Remaining seller evidence, such as battery settings, can still be
recorded against that request after the buyer reviews the front photo.

## Evidence limits

A model result is a provisional observation of the supplied image. It does not
authenticate a phone, prove that an image belongs to the advertised unit, or
establish that the dispatched phone will match it. The current service trusts the
caller's view label: it has no phone detector, screen-view detector, stock-photo
detector, or independent unit-identity check.

Only explicitly identified, relevant front-screen images qualify for automatic
processing. Generic exterior photos may show the back of a phone and need explicit
front identification before a screen-specific human review can count. Sample and
unassociated images cannot verify a buyer
requirement. Missing or partial screen coverage cannot establish the absence of
cracks. Upload metadata records the buyer's assertions about relevance and
coverage, rather than a machine verification of those assertions.

The service's scores are uncalibrated softmax outputs, not probabilities that a
listing is safe or a phone has been verified. Its existing threshold of 0.5 and
frozen assets are unchanged. The API applies a separate 0.9 integration score
floor as a conservative heuristic, without claiming calibration. Scores below
that floor, or partial or unknown declared coverage, are recorded as `uncertain`
with no requirement value. A `crack` or `no_crack` classification invites review;
machine output alone does not establish a supported screen requirement. An
abstention, service failure, or rejected response leaves the requirement unknown
and records the reason instead of inventing a prediction.

## Stored observations and reassessment

Accepted Vision responses are stored alongside the existing OCR and buyer-review
observations. The ledger preserves the image ID and SHA-256, model and dataset
versions, checkpoint hashes, preprocessing version, scores and score type,
classification or abstention reason, evidence scope, and listing or seller-reply
provenance. Source image bytes remain in the existing attachment store.

`VisionEvidenceObservation` in `contracts/vision_evidence.py` uses schema version
`3.0`, separately from the v1 evidence bundles and v2 buyer assessments. Its
`status` distinguishes `provisional`, `uncertain`, `abstained`, `skipped`,
`unavailable`, and `invalid_response`. Only a complete declared front-screen image
with a score at least 0.9 carries a provisional boolean `value`; all other states
carry `null`. Raw accepted scores remain visible for review. Skipped, unavailable,
and invalid responses carry no invented model scores or provenance.

Before accepting a response, the API checks that its image ID and hash match the
submitted bytes, that probabilities and label agree, and that model metadata
matches the supported frozen checkpoint. A mismatched or malformed response is
recorded as `invalid_response`, while settings OCR and tracking can still proceed.

Repeated image bytes are deduplicated by their hash. An unchanged reupload reuses
an existing accepted prediction, including when the seller confirms a previously
unknown unit association; it does not make an additional inference request.
Unknown metadata can be explicitly established in a seller reply. An older
`other` or `exterior` photo can be identified as `front_screen`, with the relabel
source and earlier view recorded. Newly eligible images are classified, and
an explicit relevance or coverage upgrade can produce a new inference observation
with reply provenance. Earlier skipped or uncertain observations and tracker
revisions remain available. Reuploads
that contradict an established offered-unit versus sample association, relevance,
coverage, or incompatible view are rejected with 422 rather than silently
rewriting the evidence. The prior tracker and history remain unchanged.

Human review is a separate evidence source. A positive visible-crack review needs
an explicitly confirmed front-screen image. A no-crack review also needs sufficient
front-screen coverage. Reviews preserve earlier machine observations and previous
reviews. Machine–human disagreement is flagged separately as a provisional signal;
it does not override an admissible human review. Contradictory active claims or
admissible human reviews still require explicit correction through the existing
evidence-resolution workflow. An image association is a
seller assertion and does not provide independent device verification.

Reassessment updates screen explanations, missing-evidence questions and suitability
according to the buyer's required or preferred screen criterion. Provisional model
findings cannot silently turn an unresolved required screen criterion into `MET`
or `UNMET`. Existing question budgets and confirmed manual-send limits remain in
effect. The application does not contact sellers automatically.

## Validation and local execution

The tests cover eligible and excluded views, association and coverage, accepted
scores and provenance, response validation, unavailable Vision service, event
replay, historical evidence, screen reassessment, and compatibility with the
existing OCR/RAG workflow. The Streamlit integration check submits explicit
front-screen metadata, checks that provisional scores and provenance are visible,
and records a complete-front human review through the actual isolated API.
Synthetic images exercise real checkpoint execution
in integration checks. These checks demonstrate service integration, not measured
accuracy on real used-phone listings.

After installing the repository's locked dependencies, the existing portable
checks remain useful:

```bash
PYTHONPATH=services/api/src:. TRACKING_ROOT=test/output/vision-tests/runtime uv run --project services/api --frozen python -m unittest test.test_vision_integration test.test_agent test.test_contracts test.test_buyer_profiles test.test_evidence_assessment -v
PYTHONPATH=. uv run --project services/api --frozen python scripts/export_schemas.py --check
PYTHONPATH=. uv run --project services/app --frozen python -m test.validate_json_schemas
PYTHONPATH=. uv run --project services/app --frozen python -m unittest test.test_vision_evidence_schemas -v
PYTHONPATH=. uv run --project services/app --frozen python test/phase3_ui_smoke.py --api http://127.0.0.1:18000 --allow-isolated-mutations
PYTHONPATH=services/vision/src:. uv run --project services/vision --frozen python -m unittest test.test_vision_model.SplitTests test.test_vision_model.TrainingTests -v
```

The explicit test tracker path protects ordinary native tracker data during API
module initialization. Windows requires PowerShell environment assignments and
semicolon-separated Python paths. The real-checkpoint tests in
`test.test_vision_model.RealCheckpointTests` also require the original raw vision
dataset; they are not a substitute for the HTTP integration checks when that
dataset is absent.

This checkout has a Git-ignored Phase 3 Docker runner. It reuses the existing
isolated project, cached image IDs, and separate test volumes. Updated API and
App source is mounted read-only; the original API/App containers are preserved.
No model download, image build, Git mutation, or volume deletion is performed.
Reports go to `test/output/phase3/`.

```bash
python3 data/cache/phase3/manage.py prepare
python3 data/cache/phase3/manage.py start
python3 data/cache/phase3/manage.py generate
python3 data/cache/phase3/manage.py tests test.test_vision_integration test.test_evidence_assessment test.test_buyer_profiles test.test_agent test.test_contracts
python3 data/cache/phase3/manage.py tests test.test_vision_evidence_schemas test.test_evidence_assessment_schemas test.test_buyer_profile_schemas --service app
python3 data/cache/phase3/manage.py tests test.test_vision_model.SplitTests test.test_vision_model.TrainingTests --service vision
python3 data/cache/phase3/manage.py schemas
python3 data/cache/phase3/manage.py checks
```

`generate` writes only the new Vision observation schema and checks that all
fourteen earlier schemas remain byte-identical. `refresh` restarts only the
isolated API/App after source changes. `tests <module> --service api|app|vision`
runs selected modules using installed container dependencies. `verify` requires
each intended changed or new file to be explicitly named with `--allow-changed`;
it checks Git refs, original containers and data, fixtures, manifests, frozen model
assets, and service health. These ignored helpers are local to this checkout;
portable tests and source documentation are included in the repository.

Automatic eBay import, candidate ranking, and the proposal's complete three-screen
frontend remain later development work.
