# Investigation and seller-message fixes

Local verification branch: `fix/ms3-investigation-recovery`, based on `21f65a55c8a4173d34f5b414aebf5ec61943c5d6`. This record captures verification before release approval; its JSON release-state fields describe that time. The approved fixes are submitted through [PR #9](https://github.com/jackwu-beep/AC215_OtherCandidate/pull/9), then integrated into `milestone3` and released through `main`. Hosted acceptance is recorded separately from these local measurements.

## Findings and resulting behavior

| Issue | Cause | Fix |
|---|---|---|
| A short question failed the 300-character limit | Battery evidence instructions and the greeting were appended after the question was accepted | Check the final message. Try bounded natural-language alternatives from the saved checks, preserving thresholds, comparison operators and exact-unit evidence. No extra model request is needed. Large requirement sets retain batching and explicitly deferred checks |
| Bullets, `battery_health_pct`, `PCT` and field-style comparisons appeared in seller drafts | Formatting added list markers; controller fallback and consolidation reused internal condition labels | Produce a prose paragraph and rewrite invalid drafts into complete questions. Validate both the goal send entry and actual eBay transport before network dispatch. Existing unready drafts are hidden behind **Rebuild seller question** |
| An old draft could return after recovery | A cached drafting tool result used the previous question policy | Version the question policy and test recovery with a persisted old tool result. Rebuild only pending unsent drafts; retain task history and unknown-send protection |
| `512g` did not become a storage condition | The parser accepted only full GB/TB suffixes | Recognize storage shorthand and preserve exact/minimum comparisons. Exclude 5G network references and explicit weight contexts |
| Cards flashed and changed positions | The whole board rerendered every five seconds and sorting changed with investigation state | Poll a small fragment; rerender the board only for visible changes. Preserve existing candidate order and append arrivals |
| Labels jumped between evidence needed, queued and paused | A case ID took precedence over queued work; several distinct states shared a pause label | Give active/queued work precedence. Separate analysis errors, user pauses, seller replies and the initial candidate investigation limit |
| Review dialog opened late | Every visible card fetched full case details before handling the button; connections were recreated | Batch owner-checked summaries in the goal response, reuse HTTP connections with per-request authorization, and fetch only the selected listing after painting the dialog title |
| A lingering floating label looked like a modal | The Review button had a help tooltip | Remove that tooltip and keep the Review label stable |
| Dialog contents and execution trace were unstable | Background rerenders replaced the board; trace was shown only on the button-click run | Pause board polling while a dialog is open, keep selected findings and unsaved inputs, provide explicit refresh, and retain the loaded trace in the session |
| Refresh could leave the dialog saying running | Detail refresh retained stale job state from the board snapshot | Explicit refresh also updates the goal/job snapshot and current revision |

## Seller-message acceptance example

The local fixture already establishes 512 GB from the captured listing. Only battery health and carrier status remain unresolved. The rebuilt message is **239 characters**, including greeting and sign-off:

> Hi, I'm interested in your iPhone 15 Pro. For the exact unit you'd ship, is its battery health at least 90%? Is it unlocked for use with any carrier? Please send current screenshots of Battery Health and Carrier Lock for that unit. Thanks.

The message remains an unsent draft. Sending still requires explicit approval of the exact text. Validation does not silently change an approved message. Shortening never turns an unresolved check into a passed condition or purchase recommendation.

![Local simulated seller-message acceptance](seller-draft.jpg)

## Verification

See [verification.json](verification.json) for final test counts, scope and local browser measurements. The regression covers SQLite and isolated PostgreSQL, old failed/invalid draft recovery without new model requests, cached-draft invalidation, comparison/range preservation, message limits and deferred checks, final send guards, owner isolation, handoff, API/UI interactions and deployment configuration.

Browser acceptance uses synthetic listings and local fixture models. It is not production or live-model evidence. The board remains unchanged across idle poll cycles, only the selected case is fetched for review, and the modal retains an unsaved reply while open. Dialog timings are local observations, not a Cloud Run latency guarantee.

![Local simulated storage and card acceptance](board.jpg)

Run the API regression with the API environment, `PYTHONPATH=services/api/src:services/app/src:.`, `IBB_ENV_FILE=/dev/null`, `LLM_PROVIDER=offline` and an isolated `IBB_TEST_POSTGRES_URL`. Module names are recorded in the verification JSON. Run app unit tests with `PYTHONPATH=services/app/src python -m unittest discover -s services/app/tests`. The PR workflow also runs the new recovery and interaction tests.

## After approval and deployment

1. Confirm PR checks on `milestone3`, then release through a PR into `main`.
2. Verify the deployed revision and repeat the real iPhone acceptance in the hosted UI.
3. Existing goals keep their saved requirements. For an older goal that omitted storage, use **Edit conditions** to confirm **Storage = 512 GB**, or create a new search. The parser fix applies to new/edited input and does not silently alter saved purchase conditions.
4. Open the old failed/invalid question and use **Rebuild seller question** or continue the saved investigation. Confirm the final prose and evidence requests before copying or authorizing it.
5. Check hosted dialog latency, card updates, logs and the existing marketplace handoff. No domain or cloud configuration change is needed for these fixes.
