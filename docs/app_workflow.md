# App workflow

Start the stack using [setup](setup.md), then open **http://localhost:8501**.
This guide covers use of the app. Endpoint contracts and evidence policies are
defined in [architecture and API](architecture.md).

## Implementation-aligned wireframe

![Six implemented pages and workspace controls](figures/ms2/app_wireframe.svg)

This submission wireframe maps the current Streamlit pages; it is a schematic,
not a runtime screenshot or an earlier design proposal. Actual recorded screens
are [the tracking board](figures/ms2/app_tracking.png) and
[battery evidence](figures/ms2/battery_supported.png). The router and API calls
live in `services/app/src/inspectbeforebuy_app/`; the October 20
[acceptance run](evidence/ms2/acceptance-run.txt) exercises demo UI/API interaction
and persisted state after restart.

```mermaid
flowchart LR
    Board[Tracked listings] --> Add[Add listing]
    Add -->|eBay photos / manual images| Progress[Inspection progress]
    Add -->|eBay variants| Review[Review listing]
    Review -->|select variant| Progress
    Progress -->|preview complete| Review
    Review -->|confirm import| Workspace[Listing workspace]
    Add -->|demo without photo run| Workspace
    Progress -->|tracked listing complete| Workspace
    Workspace -->|correct photo / reinspect| Progress
    Workspace -->|record reply and reassess| Workspace
    Workspace -->|permanent removal| Board
    Preferences[Buyer preferences] -->|select pinned revision| Add
    Workspace -->|choose / update profile| Preferences
    Preferences -->|apply revision| Workspace
```

## Pages and navigation

| Page | What to do |
|---|---|
| Tracked listings | See status, outstanding gaps and the next action; choose Add listing |
| Add listing | Choose eBay URL, manual input or a labelled demo; Demo also has the standalone screen-model preview |
| Inspection progress | See partial results/failures; explicitly retry interrupted, failed or stale runs |
| Review listing | Select an exact variant if needed; review advertised facts, photo readings and buyer requirements; confirm import |
| Listing workspace | Use Overview, Evidence, Conversation and History tabs |
| Buyer preferences | Create profiles/revisions, select requirements or remove a reusable profile |

Successful actions open the relevant next page. Validation failures preserve
inputs on the current page. A completed inspection redirects only while viewing
that run's progress page; background completion does not interrupt another page.
URLs carry preview/run/tracker IDs so refresh reloads saved resources from API.
Unfinished form drafts survive internal navigation, but not a new browser session
or App restart. Saved previews, inspections, trackers and history survive API restart.

Review navigation restores the active preview/run or opens the current tracker's
evidence. Without context it offers an explicit picker/Add action. Missing or
deleted tracker links return to the board with an explanation. Page scripts live
in `services/app/src/inspectbeforebuy_app/views/`; do not move them into Streamlit's
legacy `pages/` directory, which can bypass this router.

## Import a selected eBay listing

Configure Browse credentials as described in [setup](setup.md#ebay-and-optional-llm-configuration).
Manual input and demos still work without them.

1. Choose **Add listing → eBay URL**. Select a buyer profile/revision or manual
   requirements before fetching the preview.
2. Paste an HTTPS eBay US listing URL and click **Fetch listing preview**.
   If variants exist, select the exact option before inspection.
3. Wait for inspection of up to 12 gallery photos, then review advertised facts,
   suggested settings views, extracted readings and the saved requirement reference.
4. Confirm import. The workspace opens on Overview. Reimporting the same
   environment/marketplace/item variant opens its existing tracker without
   replacing conversations, evidence or requirements.
5. In Evidence, correct existing photo metadata and reinspect when appropriate.
   Use **Inspect next gallery batch** for remaining photos.
6. In Conversation, copy a useful request, confirm its manual send, record the
   reply/attachments, and compare reassessment in Overview.

History contains raw eBay responses, fetch time, canonical identity, hashes,
OCR attempts/bounding boxes, model provenance and revision history. The example
`https://www.ebay.com/itm/820232774546` was used for the read-only Production check;
live contents and availability can change. Seller contact is never automatic.

## Buyer reference and photo review

Progress and Review show **Inspection reference**: the profile name, exact
revision and criteria saved when the run started. The workspace separately shows
**Current assessment reference**. Explicitly relink a tracker to apply a newer
profile revision; editing the reusable profile alone does not change it.
Changing requirements during review reuses extracted readings but discloses the
new assessment reference. Historical run references remain intact.

Photo extraction is generic; qualification and threshold checks use the selected
requirements. For the example battery photo 4:

| Step | Extracted reading | Qualified reading | Requirement against 90% |
|---|---|---|---|
| First inspection reads Maximum Capacity | 100% | —; offered-unit association unresolved | UNKNOWN |
| Seller's offered-unit association is established and recorded | 100% | 100% | MET |
| Photo is identified as a sample | 100% remains visible | — | UNKNOWN |

The first completed inspection should show the raw reading immediately. A second
run is not needed just to display it. Use **Save photo details and reinspect** to
record a genuine metadata correction with a reason. Older photos labelled `other`
can be processed through **Inspect / retry listing photos** without reimporting
or inventing a seller reply. Existing observations remain in history and obsolete
ones are excluded from current assessment.

For screen photos, identify the phone front, relevance, coverage and association.
Read the provisional model result, inspect the photo yourself, then record the
explicit human review. A partial or unusable photo cannot establish no cracks.
Seller association is an assertion, not independent device authentication.

## Quick demo and seller reply branches

Under **Add listing → Demo**, the ten bundled presets cover missing evidence,
passing/failing/unreadable battery images, intact/cracked screens, conflicting
claims and profile-specific cases. They are added only when clicked, not on startup.
No manual listing entry or LLM key is needed; actual OCR/model/retrieval execution
still depends on the corresponding prepared services.

For the clearest walkthrough choose **Battery conversation: compare seller replies**:

1. Start with its 90% battery minimum and missing evidence; review the draft request.
2. Open Conversation and record a **simulated send** for this labelled demo.
3. Select a sample seller reply, inspect its text/attachments, and record it.
4. Compare before/after results in Overview; use Evidence and History for sources.
5. Choose **Start a fresh copy** to try another branch from the same initial state.

| Reply with the original 90% image-support policy | Expected result |
|---|---|
| Associated 92% screenshot and matching claim | MET |
| Associated 87% screenshot and matching claim | UNMET |
| Positive 92% claim without image | UNKNOWN; support missing |
| 92% claim versus 87% image | Material conflict; UNKNOWN |
| Unreadable image or sample-phone screenshot | UNKNOWN |
| Seller refuses a screenshot | UNKNOWN; declined path is not repeatedly requested |
| Qualified 92% claim/93% reading, both above 90% | MET; discrepancy preserved, no unnecessary clarification |

The ordinary APIs process these cases; effect hints do not substitute canned
assessments. Changing requirements or prior evidence can change the outcome.
Battery screenshots are synthetic; bundled screen photos come from the existing
dataset and demonstrate workflow, not independent model accuracy. Assets, hashes
and attribution live in `services/app/src/inspectbeforebuy_app/demo_assets/`.

## Remove test records

Use **Permanently remove listing** in the workspace header for eBay, manual and
demo trackers. Confirm removal against the current revision. Tracker history and
replay bookkeeping are deleted; reusable profiles, source previews and shared
image files remain. A later eBay import can create a fresh tracker.

Remove a reusable profile under **Buyer preferences → Permanently remove buyer
profile**. Existing tracker/inspection snapshots retain their historical
requirements. Deleted profiles cannot be selected for a new listing.

For development and automated testing use [service test commands](../test/README.md).
Mutation-oriented UI runners require an empty, dedicated API with temporary
`TRACKING_ROOT`; the fixture-backed `test/ebay_ui_server.py` supports eBay/demo
checks. The historical unchanged-photo-4 input is external and was not included
in Git. Check availability with `python scripts/original_photo4.py check`.
Restore unchanged bytes with `python scripts/original_photo4.py install /path/to/original-image`;
the exact SHA256 must match before anything is installed. The regression then
runs automatically from `data/raw/regression/photo4-original.image` in future
sessions. `IBB_PHOTO4_PATH` remains an optional override; an invalid explicit
path fails the test. An unavailable original stays reported as unavailable and
is never replaced by a generated picture. These checks must
not target the normal app's tracking volume.
