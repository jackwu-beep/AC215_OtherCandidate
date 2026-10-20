# Shared contracts

`models.py` defines the unchanged v1.0 evidence contracts. `buyer_profiles.py`
defines the separate v2.0 buyer-profile contracts. The `*.schema.json` files
are generated using `scripts/export_schemas.py`; do not edit them by hand.
The API image copies this package from the repository root. Other services can
consume the JSON contract without importing service-specific API code.

Buyer profiles do not replace v1 `BuyerRequirements` or change existing
`EvidenceBundle` validation. They contain six independently required/preferred
criteria; unused criteria have `importance: unused` and a null target. Money remains integer USD cents.
Advertised storage uses decimal GB: 1 TB = 1000 GB, following the Phase 0 fixture
policy. Model normalization preserves distinct Pro, Pro Max, Plus and mini
variants. Invalid or ambiguous inputs are rejected rather than guessed.

Profiles have stable IDs, immutable numbered revisions and persisted history.
Trackers pin a profile revision separately from their original listing snapshot.
Linked metadata reports `applied_to_assessment: true`; the six profile criteria
drive assessment without rewriting stored legacy goals. Trackers without a
profile retain the existing planner. Explicit auxiliary Activation Lock, working
and parts goals still apply. See [buyer-profile API](../docs/architecture.md#contracts-and-buyer-requirements).

`evidence_assessment.py` adds v2 `BuyerRequirementAssessment` and
`BuyerEvidenceAssessment` results, with source IDs, named supersessions, required
versus preferred criteria and consistent suitability. Unknown or conflicting
evidence always leaves a requirement unknown. Typed USD purchase totals need a
fixed price and known shipping, excluding tax. Advertised model/storage and
purchase price support listing attributes; associated OCR and image reviews
retain their narrower scope and never authenticate the physical device.
See [assessment and corrections](../docs/architecture.md#evidence-conflicts-and-questions).

`vision_evidence.py` adds v3 `VisionEvidenceObservation`: an image-scoped,
provisional classifier signal with raw-image SHA-256, model/checkpoint versions,
uncalibrated scores, eligibility declarations and listing/reply provenance.
Abstentions and failures retain reasons without invented scores. These signals
do not replace the v1/v2 contracts or establish device verification; supported
screen assessment requires explicit associated front-screen human review and
adequate coverage for a no-crack finding. See [Vision integration](../docs/architecture.md#photo-inspection-and-screen-review).

## Semantics

- `evidence_status`: SUPPORTED / CONFLICTING / UNKNOWN
- `requirement_status`: MET / UNMET / UNKNOWN
- Missing optional observations are explicit null; empty lists mean no records.
- Money uses integer USD cents (`amount_minor`); v1 supports USD only. Unsupported
  currencies are rejected, never silently converted. Storage uses GB, battery
  capacity uses 0–100 percent, model scores use 0–1.
- Model, storage, battery, carrier lock, Activation Lock, visible crack and price
  are typed facts. Carrier and Activation Lock are independent fields.
- Seller claims reference original text spans. Apple or other guidelines are
  a separate type; guideline IDs cannot be used as device evidence IDs.
- Visual findings have image scope. An uncalibrated softmax is not a probability
  that a device is genuine or undamaged. Abstention requires a reason and no score.
- `staged_device_attribute` requires a known staged association and simulated
  provenance. This does not prove real-device identity or screenshot authenticity.
- Every source has a local path, SHA-256, media type, attribution and simulation
  flag. Locations use Unicode character offsets `[start, end)`, JSON pointers,
  and pixel bounding boxes `(x, y, width, height)` after fixture orientation.
- Text/visual producers distinguish `fixture` from `live` execution. Reading a
  synthetic screenshot with actual OCR may later be live execution while the
  source remains simulated.
- Extra fields and implicit number/string/boolean coercions are rejected.

Pydantic validators enforce cross-field/reference invariants beyond what the
exported JSON Schema expresses. Validate JSON shape with the schema, then use
`EvidenceBundle` and `check_sources` for references, files and source locations.
These checks do not compare thresholds, authenticate devices, run OCR, or serve
as the Step12 verifier.

## Golden fixture

`test/fixtures/golden_v1` contains one synthetic listing with three annotated
initial images; three supplemental battery images; staged reply JSON; and a
separate seller-95% variant of the same synthetic case. They are not independent
real listings or training data. The guideline is explicitly synthetic and uses
an example.invalid URL, not a fabricated Apple quotation.

The six bundle JSON files are hand-authored expected contract representations,
not output from implemented inference or OCR. The before/after battery states
cover missing evidence, 87% below a 90% threshold, 92% meeting it, unreadable
capacity, and seller-95% versus screenshot-87% conflict. The unreadable image
has no readable maximum-capacity number, while the status-bar charge remains
42%. Later OCR must not confuse status-bar charge with maximum capacity.

`expected_assertions.json` records the expected states separately. Later stages
must generate outputs from actual components and compare them to these
expectations; passing today's fixture check does not prove the future verifier.
New replies retain the original snapshot, prior claims and prior evidence.

## Checks

For development review in this existing checkout, use the isolated commands in
[buyer-profile API](../docs/setup.md#development-checks-and-service-updates) to preserve the
running original application. The general build command below is for a normal
project setup and does not provide that isolation.

After Step01 images exist, run from the repository root in the Mac terminal:

```bash
make contracts-check
```

This rebuilds only API to include the shared package, verifies the package can
be imported without a repository bind mount, checks locked Pydantic/Pillow
versions, runs fixture/reference checks and unittest in the API image, and
validates Draft 2020-12 schemas independently using App's existing jsonschema
dependency. Repository mounts for tests are read-only; application data volumes
are not removed. No LLM key, model download or course virtual environment is needed.
Results are saved to `test/output/step02-contracts.json`.

If regeneration is required, run `scripts/export_schemas.py` with an environment
containing the locked API dependencies. The generator supports `--check`.
`create_golden_fixture.py` records how the synthetic assets were created and
refuses to overwrite the frozen directory.
