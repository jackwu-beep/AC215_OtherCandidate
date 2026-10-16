# Quick app testing

Open the Streamlit app (normally http://localhost:8501), choose **Add listing → Demo**, choose an example and click **Add demo listing**. Each click creates
a separate, labelled demo record and opens its listing workspace.
Examples are available on every app launch; they are added only when clicked.
No manual listing input, image upload or LLM key is needed.

| Example | What to inspect |
| --- | --- |
| Battery conversation: compare seller replies | Start without images and try different seller reply branches |
| Missing battery and screen evidence | Unknown findings, useful gaps and a draft request |
| Battery passes: 92% screenshot | Real Tesseract OCR; minimum 90% is MET |
| Battery fails: 87% screenshot | Real Tesseract OCR; minimum 90% is UNMET |
| Battery unreadable | OCR cannot establish capacity; result stays UNKNOWN |
| Intact screen | Frozen model prediction and provenance; human review is required |
| Cracked screen | Frozen model prediction and provenance; human review is required |
| Profile: 92% claim / 93% image | MET for >=90%; exact-value discrepancy retained, no clarification request |
| Profile: seller discloses 82% | Decline on disclosure; missing observable support stays UNKNOWN |
| Profile: sealed phone identity | Ask for known model/storage without an About screenshot or opening the phone |

Use the missing-evidence example to practice copying the request, recording a
simulated send, entering a reply and reassessing. The screen examples include
staged front-view, coverage and seller-association metadata. Their model outputs
are provisional image findings; review the image with the existing human-review
controls before accepting a screen requirement result. None of these examples
independently verifies a real device.

## Follow the conversation and compare replies

Choose **Battery conversation: compare seller replies** for the clearest
end-to-end demonstration. It starts with a 90% minimum, image-support policy
and no battery evidence. The initial finding is UNKNOWN and a request is drafted.

1. Expand **Demo workflow walkthrough** to see the steps and the initial listing.
2. Review **Possible seller replies and their effects** to compare branches.
3. Open the **Conversation** tab. Under **Request to seller**, check **Record a simulated send for this demo**
   and click **Record sent**. The tracker now awaits a reply.
4. In **Try a sample seller reply**, choose a reply. Inspect its text, bundled
   attachments and expected effect, then click **Record sample reply and reassess**.
5. The app opens **Overview** with an actual before/after findings table.
   Review OCR and qualification under **Evidence**, and source diagnostics under **History**.
6. Click **Start a fresh copy to try another reply** to compare another branch
   from the same initial evidence. The previous tracker remains for comparison.

| Seller reply on the fresh battery example | Result under the 90% image-support policy |
| --- | --- |
| 92% claim with associated 92% screenshot | MET, with image support |
| 87% claim with associated 87% screenshot | UNMET; do not purchase on current information |
| 92% claim without an image | Claim extracted; requirement UNKNOWN, corroboration needed |
| 92% claim with an 87% screenshot | CONFLICTING / UNKNOWN; clarify the disagreement |
| Unreadable battery image | UNKNOWN; readable evidence is still needed |
| 92% image explicitly from a sample phone | OCR reads 92%, but offered-unit requirement stays UNKNOWN |
| Seller refuses the screenshot | UNKNOWN; declined evidence path is not repeatedly requested |

The missing-battery-and-screen example also offers intact/cracked front-photo
replies and a combined battery-plus-front-photo reply. Photos are processed by
Vision when available, but the screen requirement stays UNKNOWN until you
explicitly record an adequate human review. The demo does not perform that
review for you. The manual reply form remains available for your own wording
and attachments. Sample replies are only available after a simulated send, for
requested fields, on demo records with language extraction off.

Expected-effect hints describe fresh examples. If you change the requirement,
evidence policy or previous evidence, the actual result can differ. The app
records these examples through the ordinary reply API; it never substitutes a
prewritten assessment for the result.

To clear a test, select its record, expand **Permanently remove listing** in its workspace header, check
**Remove this listing and its history**, then click **Permanently remove listing**. This
permanently removes that demo's tracker, revisions and event bookkeeping from
SQLite. Other listings and reusable buyer profiles remain. Content-addressed
attachment files remain because other listings or historical revisions can
share them. The same confirmed removal control is available on manual and eBay listings.

The ten presets, ten reply variants and six image assets are bundled under
`services/app/src/inspectbeforebuy_app/demo_assets/` and ship with the app image.
`sources.json` records image hashes, original paths and attribution.
`replies.json` contains the staged reply text, attachment metadata and effect hints.
Battery screenshots are synthetic fixtures. Screen photos come from the existing
training dataset; these are workflow examples, not a held-out accuracy test.
The original training dataset and RAG corpus are not needed to load the presets.
Actual predictions still need a ready Vision service/checkpoint, and guidance
retrieval needs the installed RAG assets. Missing services do not establish
device facts.

## Apply app/API changes locally

From the repository root, with Docker running:

```bash
docker compose build api app
docker compose up -d --no-deps --no-build --wait api app
```

The second command refreshes only API and App, preserving the existing data
volume. Use it when the dependency services are already running. For the full
stack, use `docker compose up -d --no-build --wait` after installing its assets.
Reload the browser after an update. API version 0.8.0 advertises `listing_removal` and `guided_inspections`
in `/capabilities`.

## Verification

With the four locked native environments and corpus/model assets installed:

```bash
make profile-fixes-check
```

This starts isolated API, RAG and Vision services on temporary loopback ports,
builds a separate local Qdrant index, exercises all ten App presets and reply
branches with real OCR/model calls, checks profile and Vision HTTP workflows,
and verifies history and retrieval after restart. It stops its own services and
removes temporary tracking/index data and logs, and prints the results.
Normal listings and the frozen RAG manifests are preserved. This checks workflow behavior with staged data, not classifier
accuracy, live eBay messaging or credentialed LLM behavior.

```bash
make demos-check
```

This runs isolated API tests with the installed container's real OCR, including
all presets and reply branches, strict confirmation, stale revisions, removal of all listing sources,
transaction rollback, restart persistence and shared-image preservation. It
does not change normal app records. Reports from local manual checks stay in
ignored `test/output/`.

`test/demo_ui_smoke.py --api <isolated-api-url>` exercises Streamlit shortcuts
and removal with real OCR/Vision. It requires an empty, isolated API with its
own temporary tracking directory and no LLM key; it refuses pre-existing
records. Run it with the app's locked Python environment. The normal app API
must not be used as the test target.

For API clients, `DELETE /trackers/{tracker_id}` takes a JSON body:

```json
{"expected_revision": 1, "confirmation": true}
```

Success returns HTTP 200 with `tracker_id` and `removed: true`. Non-demo records
are removable with confirmation; stale revisions return 409, missing/already removed records return
404, and invalid or missing confirmation returns 422. Refresh before retrying
a stale removal.

See [guided workflow](guided_workflow.md) for the current page flow, inspection
progress, photo correction and permanent removal behavior.
