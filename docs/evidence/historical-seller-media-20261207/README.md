# Historical screenshots received in new seller messages

Baseline: `514b056`. Fix: `bd9f9c8`. Branch: `fix/historical-seller-media`.

A seller can send a new message containing an old screenshot of the offered
phone. For example: “This screenshot was taken last year; current battery health
is unknown.” The message timestamp passes validation, while the attachment
depicts an earlier state. Before this fix, OCR from that attachment could satisfy
the buyer's current battery requirement and put the candidate into recommendations.

## Reproduction and cause

The existing guard rejected some old **photos/images**, but missed `old screenshot`,
`previous screenshot`, explicit capture times and Chinese screenshot captions.
`GoalMedia.process()` consequently emitted the OCR value with `time=current` and
`certainty=asserted`. Message receipt time does not establish image capture time.
Existing tests covered an old **message timestamp** and another phone's image;
neither covered a newly received historical screenshot of the same phone.

The before/after experiment used the committed `battery_92.png`, actual local
Tesseract OCR, the real message receive/persistence/worker path, and temporary
SQLite databases. The marketplace transport and planning/review models were
deterministic test fixtures. There were zero paid model calls or real seller sends.

| Same input: battery observation required >=90%, screenshot says 92%, caption says last year | Original | Fixed |
|---|---|---|
| Current battery observation | 92% | None |
| Battery requirement | MET | UNKNOWN |
| Candidate recommended | Yes | No |
| Original bytes retained | Yes | Yes |

Exact inputs, image hash, evidence rows and outcomes are in
[reproduction.json](reproduction.json).

## Minimal fix

Only `goal_media.py`'s existing attachment applicability predicate changes:
recognize explicit historical screenshot/capture descriptions, then reuse the
existing `review_required` / `image_review_required` path. Raw bytes and OCR cache
remain available. Applicability is evaluated for each message even on a cache hit,
so a previously cached 95% reading cannot bypass a historical caption. A later
current screenshot message can still reuse that same cache entry normally.

Three new test methods cover historical captions/cache reuse, phone history
alongside a current screenshot, and message receipt through final recommendation.
Existing real OCR and normal-image tests also check the final contrasting behavior.

## Verification

- Original selected tests: **59 passed**, zero failures/errors/skips, using original
  media source and original media tests loaded from `514b056`.
- New reproduction against original source: **6 failed assertions** across two
  test methods (five caption subcases and one message integration case).
- Fixed selected tests: **62 passed**, zero failures/errors/skips.
- Ruff **0.17.5** and `git diff --check`: passed.

The selected regression set covers normal iPhone/Pixel OCR, charge-only and
unreadable images, another unit, invalid/mixed attachments, cache reuse, repeated
polling, sender/timestamp validation, unknown-send recovery, late replies after
requirement changes, worker delivery faults and SQLite media migration.

[Before assertions](before-failures.log), [fixed test output](regression.log), and
[verification metadata](verification.json) retain the evidence. Only structured
INFO telemetry was removed from the test logs.

Run from the repository root using a Python 3.11 environment with API/test
dependencies, Tesseract English and the repository's test fonts installed:

```sh
IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline PYTHONPATH=services/api/src:. \
python -m unittest test.test_goal_media test.test_goal_messages \
  test.test_goal_delivery_faults \
  test.test_goal_media_migration.GoalMediaMigrationTests.test_sqlite_migration_preserves_originals_ocr_and_message_bindings \
  test.test_goal_media_migration.GoalMediaMigrationTests.test_existing_image_cache_prevents_import_into_nonempty_target -v
ruff check services/api/src/inspectbeforebuy_api/goal_media.py test/test_goal_media.py
git diff --check
```

To reproduce the red tests separately, create a disposable worktree at `514b056`,
copy `test/test_goal_media.py` from `bd9f9c8` into it, and run these two methods:

```sh
IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline PYTHONPATH=services/api/src:. \
python -m unittest \
  test.test_goal_media.GoalMediaTests.test_historical_screenshot_captions_do_not_promote_cached_ocr_to_current_evidence \
  test.test_goal_media.GoalImageMessageTests.test_new_message_with_historical_screenshot_requires_review_and_replays_once -v
```

This check covers explicit supported historical captions on newly processed
messages. It does not establish capture time from image metadata or handle every
possible caption. Existing APPLIED messages/results require re-evaluation to
change their saved evidence. Full-stack browser, live marketplace and PostgreSQL
checks were outside this focused change.
