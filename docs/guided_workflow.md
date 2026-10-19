# Guided listing workflow

The app starts on **Tracked listings** at http://localhost:8501. Click **Add
listing** and choose eBay URL, Manual entry or Demo. For eBay, select the buyer profile and
revision (or manual requirements) before fetching. Successful actions open
the relevant next page; rejected actions keep the current inputs.

## Pages

- **Tracked listings** shows status, outstanding gaps and the next action.
- **Add listing** fetches an eBay preview, saves manual inputs, or starts one
  of the ten labelled demo scenarios. The standalone screen-model preview is
  available under Demo.
- **Inspection progress** displays partial photo results and failures. A finished
  run redirects only from its own progress page. Leaving a run does not interrupt
  other editing. Interrupted, failed and stale runs offer an explicit retry.
- **Review listing** shows advertised facts, suggested settings-page types,
  extracted readings and buyer requirements. Each inspection displays its saved
  profile name, revision and criteria. Variant listings require an exact
  selection before inspecting. Confirmation imports the saved source. Repeated
  imports open the existing tracker without overwriting its conversations.
- **Listing workspace** contains Overview, Evidence, Conversation and History.
  Overview compares before/after results. Evidence corrects existing photo
  metadata and reruns inspection. Conversation records manual sends and replies;
  demo reply branches appear only on demo listings. History contains source
  responses, hashes, OCR attempts, bounding boxes and saved revisions.
- **Buyer preferences** creates reusable profiles and new revisions. Use
  **Choose / update buyer profile** from a workspace to apply a selected revision
  explicitly. Existing trackers retain their pinned revisions otherwise. The
  same page offers confirmed permanent removal of a reusable buyer profile;
  tracker and inspection snapshots retain their historical requirements.

URLs carry preview, run and tracker IDs. Refresh reconstructs saved resources
from the API. Unfinished form values and uploaded bytes are preserved across
internal page changes in separate application session drafts; they are not
saved across a new browser session or app-server restart. Backend previews,
inspection results, trackers and history persist across API restarts.

## Photo 4 and unknown results

OCR readings do not establish offered-unit association. For the reported eBay
photo 4, the intended result is:

1. OCR extracts **Maximum Capacity 100%** using fallback mode 12. On the first
   completed inspection, the requirement table immediately shows **100%** in
   **Extracted reading**; no metadata correction or second inspection is needed.
2. **Evidence qualification** explains that association is pending.
   **Qualified reading** remains blank (—) and the requirement is UNKNOWN. The
   extracted value is visible even when it cannot yet satisfy the requirement.
3. Under Evidence, correct the photo relation only when the seller actually
   presents it as the offered unit. Give a reason and click **Save photo details
   and reinspect**. A qualified 100% reading meets a 90% minimum (MET).

For older imports whose photos were marked `other`, open Evidence and click
**Inspect / retry listing photos**. This inspects the imported gallery, preserving
known metadata. It does not fabricate a seller reply or change the snapshot.
Correcting association to sample/unknown retracts earlier eligible observations.
Both legacy goals and buyer profiles filter superseded observations. Screen
condition still requires explicit human review with appropriate front coverage.

## Inspection services

`inspections.py` orchestrates persisted runs; `ocr.py` extracts settings;
`image_processing.py` shares existing image transport and deduplication.
The run coordinator uses two shared photo workers, at most 12 gallery photos per
run and a 120-second execution deadline. Remaining references stay in the source;
**Inspect next gallery batch** selects a later range. Unknown exterior views stay
unresolved. Settings-page types are OCR suggestions, never proof of association.

OCR first uses mode 6, then mode 12 when no applicable reading is found. Battery
capacity requires a Maximum Capacity label, a valid 0–100 percentage and plausible
label/value geometry. Original bytes, SHA-256, mode attempts and word bounding
boxes are retained. Processing caches are keyed by bytes, metadata and engine
versions. Each applied run gets distinct evidence IDs. Previous observations
remain in the ledger and are retracted from active assessment.

Network and OCR run outside SQLite write transactions. A tracker result applies
only against its expected revision. A stale run cannot overwrite a seller reply,
metadata edit or another run. Restart marks pending runs interrupted; retry uses
a new event ID. A late worker cannot recreate a removed tracker.

| API operation | Purpose |
| --- | --- |
| `GET /ebay/previews/{id}` | Reload a sanitized saved preview |
| `POST /inspections` | Start/replay `{event_id, preview_id}` or `{event_id, tracker_id, expected_revision, image_ids?, gallery_start?}` |
| `GET /inspections/{run_id}` | Progress, typed photo findings, failures, source references, engine versions and saved `buyer_requirements` reference |
| `GET /inspections/{run_id}/images/{image_id}` | Original bytes for a run photo |
| `POST /trackers/{id}/image-metadata` | Revision-checked correction and inspection; body includes event ID, image ID, view, association, relevance, coverage and reason |
| `POST /ebay/imports` | Optionally include a completed/partial `inspection_id` belonging to the same preview |
| `DELETE /trackers/{id}` | Permanent removal with unchanged `{expected_revision, confirmation:true}` body |

Manual tracker creation optionally accepts `creation_id` for replay-safe retries.
Reusing an inspection/action/creation ID with different content returns conflict.
No LLM calls, autonomous searches or automated seller messaging were introduced.
Future discovery can supply the same saved previews; bounded LLM extraction can
return attributed candidates to the existing assessment services.

## Permanent removal

The workspace header offers **Permanently remove listing** for eBay, manual and
demo trackers. Explicit confirmation and the current revision are required.
One transaction removes the tracker, revisions, replay events and duplicate-import
link and invalidates its inspections. Shared images, source previews and reusable
buyer profiles remain. Importing that eBay item again creates a fresh tracker.
Deleted tracker deep links return to the board with an explanation.

## Build, test and run

With dependencies already running:

```bash
make guided-check
docker compose build api app
docker compose up -d --no-deps --no-build --wait api app
```

Open http://localhost:8501 and refresh. `make run` starts the complete Docker stack;
`make native-run` starts the existing native development path.

`make guided-check` runs isolated backend regressions using saved synthetic eBay
responses and real container OCR. It never imports a real listing. The local,
opt-in photo-4 regression is `OCRFallbackTests.test_original_photo4_local_regression`
in `test/test_inspections.py`; set `IBB_PHOTO4_PATH` inside the test container to
an unchanged local copy. Its expected hash prevents testing altered bytes.

UI tests (`test/guided_ui_smoke.py`, `test/ebay_ui_smoke.py`,
`test/demo_ui_smoke.py`, `test/phase3_ui_smoke.py`) use explicit native page
navigation. Run them only against a dedicated API container using a temporary
`TRACKING_ROOT`, such as `test/ebay_ui_server.py`; eBay/demo tests require an empty
board. Never point mutation tests at the normal app's data volume. The broader
`make docker-check` remains the full clean-stack acceptance path.

Verified locally on 2026-10-16: 243 backend tests (including unchanged photo 4),
11 guided/eBay UI checks, 21 demo/reply checks, five screen-review UI checks,
the standalone Vision preview and API restart/retry persistence. API/App images
were rebuilt and their deployed Python source hashes matched the checkout.
Existing normal tracker payloads, revisions and history matched their fingerprints
before and after rollout. These checks used isolated synthetic records; the
full cold-start/training acceptance from MS2 was not rerun for this update.

## Buyer reference update (2026-10-16)

Each new inspection saves the profile name, ID, exact revision and criteria used
as its requirement reference. For tracker runs this comes from the tracker’s
pinned snapshot; for eBay previews it comes from the selection made before
fetching. `POST /ebay/previews` accepts optional `buyer_profile_id`,
`buyer_profile_revision`, `goals` and `context`. Both profile fields are required
together. Profile information is kept locally and is not sent to eBay.

Progress and review display **Inspection reference**. The workspace displays
**Current assessment reference**; Evidence and History show older run references.
Changing requirements during review is disclosed explicitly: extracted photo
readings are reused, the final assessment uses the revised selection, and the
original run reference remains unchanged. Older runs without a reference are
labelled as such. Photo extraction remains generic; thresholds and evidence
qualification are applied by the assessment rules.

Buyer-profile removal is under **Buyer preferences → Permanently remove buyer
profile**. It deletes the reusable profile and revisions with confirmation and
revision checking, retaining existing tracker and inspection snapshots. See
[buyer profiles](buyer_profiles.md) for the API and detailed behavior.

The first-pass table regression is covered by `test/test_assessment_view.py`
and the opt-in `test/photo4_table_ui_smoke.py`. The latter uses an unchanged
local photo-4 copy against a disposable API and checks both manual and pinned
profile requirements before any correction, then the qualified MET outcome.

## Review navigation

The router loads page scripts from `services/app/src/inspectbeforebuy_app/views/`.
Keep them outside Streamlit’s special `pages/` directory: its legacy page links
can bypass the router on a fresh direct visit and drop workflow IDs.

**Review listing** in the sidebar restores the current preview/inspection, or
opens Evidence for the active tracker. With no active selection it stays on
Review and offers a tracked-listing picker or an explicit Add listing button.
Run-only review links reconstruct their preview ID from the API. Missing context
no longer silently redirects to Add. The normal app remains at port **8501**.
