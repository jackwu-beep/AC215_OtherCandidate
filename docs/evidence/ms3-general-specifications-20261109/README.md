Current status: the issues reported in this audit have been repaired locally. See the [repair and final test results](../ms3-edgecase-repair-20261109/README.md). The observations below describe the earlier audit; full-project testing still has the asset limitations recorded in the repair report.

# General specification repair

Follow-up status: the [edge-case audit](../ms3-edgecase-audit-20261109/README.md) found unresolved release blockers and repaired a seller-question metadata regression. This earlier verification is limited to the cases documented below.

Verified locally on 2026-11-09. No commits, pushes, PRs or deployments were made during this repair. Production business acceptance remains pending.

The original [diagnostic report](../ms3-general-conditions-audit-20261109.json) demonstrated incorrect numbers, missing conditions and inconsistent behavior between the buyer, listing and evidence-input paths. The repair covers the fields supported by phone, camera and computer goals.

## Shared interpretation

`spec_values.py` defines number, capacity-unit and comparison handling. `spec_conditions.py` interprets buyer predicates and retains ambiguity instead of selecting an arbitrary value. `spec_evidence.py` interprets exact-unit fact suggestions while preserving the supplied source text and evidence kind. Suggestions still require user confirmation.

Supported forms include storage shorthand, RAM, decimal and binary capacity units, thousands separators, `k`, `千`, `万`, fullwidth input, percent words, shared/mixed-unit ranges and compact typing. RAM, VRAM, total storage, remaining space and weight are distinguished. Graphics memory is an independent computer condition. VRAM and free space are not relabelled as total storage. Adjacent prefix/suffix labels bind to only one capacity value. A source unit is converted before comparison; it is never discarded.

GB, TB and MB use decimal SI definitions. GiB, TiB and MiB keep their distinct binary meaning and are explicitly converted. This follows the [NIST binary-prefix definitions](https://physics.nist.gov/cuu/Units/binary.html). Old stored conditions based on the previous TB conversion require review when they conflict with the retained original request or product phrase; reads do not silently rewrite saved targets.

Carrier unlock, lens inclusion, lens mount and processor conditions are carried into real forms and confirmation. Negation is scoped to its condition. Compatible bounds are allowed; disjoint conditions, malformed numbers, foreign-currency ambiguity, alternatives and uncertain requirements require clarification. `max` in a product variant such as Pro Max does not become a capacity limit.

Model checks preserve family, generation and hardware variants. Camera Roman/Mark aliases match, while Air/Pro, Pro/Max, chip, screen-size and generation differences remain material. Battery requirements do not disable model checks. Empty boxes, parts and compatible accessories do not become the requested device.

## User-flow repairs

- Unchecking a condition removes it from the canonical saved request; product-phrase conditions explain why the phrase itself must be edited to broaden the search
- Equivalent search spellings reuse scope; an equivalent confirmed specification save preserves the requirements revision and queued work
- Actual requirement changes retain the existing revision fencing and invalidate old conclusions
- Open condition editors pause background polling; editor widget keys include the requirements revision
- New-purchase, voice, beneficiary, ZIP-code and related form state is scoped by account; switching accounts clears the old URL and cannot reuse another account's draft
- Human field labels are used throughout the preview, including RAM, Graphics memory and Processor
- Missing physical conditions in legacy goals require review before recommendations can be relied upon
- Seller promises, uncertainty, alternatives and incompatible units do not become asserted exact values
- Listing-assessment and seller-question policy versions were advanced so old cached interpretations are not reused during reassessment

No seller message was sent. Existing handoff, no-issues review, ownership and messaging behavior remains covered by regression tests.

## Verification

| Check | Result |
| --- | --- |
| Full API/agent regression, isolated PostgreSQL 15 | 690 passed, zero skipped |
| Final focused regression after later edge cases and account isolation | 173 passed, zero skipped |
| Final app suite | 44 passed, zero skipped |
| Native browser, computer | RAM 16 GB, storage 1,000 GB, Apple M2 retained from `16G RAM 1T SSD` |
| Native browser, graphics | RAM 16 GB, storage 512 GB, graphics memory 8 GB retained independently |
| Native browser, camera | Shutter count strictly below 20,000, Nikon Z mount, lens not included |
| Native browser, phone | Exactly 512 GB, battery health at least 90%, carrier unlocked |
| Native browser, account switch | Draft, beneficiary name and ZIP fields empty for the newly selected account |
| Local response timing, six simulated listings | Five responses between 30.5 and 34.8 ms; excludes Cloud Run/network latency |
| Whitespace/diff check | Passed |

The full cohort ran before the final graphics-memory addition; the focused cohort and app suite ran again after that addition. The full and focused test cohorts overlap and must not be added as a unique-test count. Browser validation used local simulated accounts and marketplace data. Previewing the three new purchases did not start searches or incur model-provider calls.

Records: [verification](verification.json), [post-repair probes](after-audit.json), [browser observations](browser-verification.json), [local timing](local-response-timing.json).

The focused tests are in `test/test_general_specifications.py`, with existing capacity, shopping, input, listing-assessment, seller-message and semantic-verifier suites. The new suite is included in PR Checks.

```sh
IBB_ENV_FILE=/dev/null PYTHONPATH=services/api/src:services/app/src:. \
  services/api/.venv/bin/python -m unittest test.test_general_specifications

PYTHONPATH=services/app/src \
  services/app/.venv/bin/python -m unittest discover -s services/app/tests
```

![Computer preview](computer-preview.png)

![Camera preview](camera-preview.png)

![Phone preview](phone-preview.png)

![Computer graphics-memory preview](computer-vram-preview.png)
