# Specification edge-case repair

Integration scope: submit these Agent/API/UI repairs to `milestone3`. Vision validation is assigned separately to the Vision teammate; promotion to `main` waits for that work to be finalized. The verification records below were captured before PR submission.

2026-11-09. The defects reproduced in the follow-up audit are repaired locally. No commit, push, PR, deployment, seller message or paid model request was made. Full-project testing is not completely green: one historical OCR fixture and the optional layer4 Vision checkpoint are unavailable, as detailed below.

## Repaired behavior

- Buyer, listing and evidence paths share number/unit interpretation, while exact-fact extraction has separate context checks from buyer predicates
- Questions, unconfirmed statements, historical/other-device readings and promises do not become current asserted observations; both quick observations and detailed goal evidence enforce this
- Supported/expandable capacity remains a capability, not an installed-capacity fact
- Alternative capacities remain conflicts unless a selected variant has exact item specifics; excluding capability claims does not erase multi-variant ambiguity
- Prefix/suffix capacity labels retain RAM, SSD and VRAM independently
- Postfix minimum/maximum, optional/negated requirements, multiple predicates, malformed numbers and multiplied drive sizes are handled or explicitly clarified
- Inclusive paired bounds retain both endpoints; an open range that the form cannot represent requires clarification instead of dropping an endpoint
- Three-bound chains return an ordinary clarification instead of an internal list-mutation error
- Negated network unlock, lens inclusion and lens-cap compound nouns have separate meanings
- S24+ and S24 Plus are equivalent; S24, S24+ and Pixel Pro Fold remain distinct variants
- Packaging, components, display dummies and repair-only items are excluded when the buyer requested a device
- Multiple model names require selected identity, and current snapshot titles participate in identity checks
- Uncovered explicit hard requirements block confirmation or recommendations, including direct goals and specification edits; the retained request is not silently presented as fully covered
- General purchase-purpose descriptions are not mistaken for unhandled hard specifications
- Seller-question generation handles all current metadata fields, including already resolved graphics memory and lens inclusion
- Saving conditions and tracking actions updates the workspace cache before rerendering, avoiding a stale header after a successful operation

Context guards retain valid cases such as an account belonging to the previous owner having been removed, source URLs with query strings, and Apple's measured Maximum Capacity label. Existing handoff, no-issues, account isolation, messaging and version-fencing behavior remains covered by the complete regression run.

## Verification

| Check | Result |
| --- | --- |
| Frozen adversarial cases | 91/91 meet the stated expectation; earlier audit had 45 unmet expectations |
| RAM/SSD/VRAM ordering and label orientation | 96/96 combinations pass for both buyer predicates and listing claims |
| Full API/agent suite, isolated PostgreSQL 15 | 1,342 run: 1,341 passed, one historical OCR test skipped; zero failures/errors |
| Additional API test directory | 6 passed |
| Final UI suite | 44 passed |
| Workflow/UI regression after the last UI-only cache repair | 76 passed |
| Vision suite after restoring hash-verified image fixtures | 66 tests executed successfully; the optional layer4 serving test class fails setup and its four tests cannot run |
| Native browser | Unsupported hard condition visibly blocks starting; question text produces no fact; shortlist contains 512 GB devices only; no-photo fallback remains usable |
| Native browser, delayed details | With a 1.2 s injected API delay, the dialog shell is visible before the detail data arrives, then complete details render |
| Native browser, two tabs | A stale 95% draft is retained and its save blocked after another tab saves 91%; it cannot overwrite the newer conditions |
| Native browser, final cache repair | A completed save displays the new 92% header; automated testing also checks the immediately updated cache |
| Whitespace/diff check | Passed |

The test cohorts overlap and should not be summed into a unique-test count. The full API run preceded only the final two UI cache updates; the relevant 76 workflow/UI tests and the complete 44-test app suite ran again afterward. No API code changed after that full run.

The API/workflow checks use controlled marketplace data and deterministic models. They verify that independent application gates block unsafe inputs even when a reviewer would otherwise accept them. They do not measure hosted model quality or production latency. Browser round-trip timings include automation overhead; they are not Cloud Run performance measurements.

## Asset limitations

The full API run skips `test_original_photo4_local_regression` because its exact historical image is absent. Its recorded SHA256 is enforced; a substitute image was not used.

The optional `resnet18-layer4-gray-v1/layer4.pt` is intentionally absent from Git and is also absent locally. The four `ServingReleaseTests` cannot initialize without this checkpoint. Restored dataset images pass their recorded checksums, so the default model, real-checkpoint and training tests run successfully. The optional checkpoint's integrity guard was not relaxed, its manifest was not changed, and no replacement training was performed. Its documented restoration source is the teammate's W&B artifact in [the serving-release guide](../../vision_serving_release.md#teammate-installation-after-pulling-this-branch). No local W&B login environment or API key was available.

These asset issues prevent claiming that every project test passes. Hosted cloud acceptance also remains a later release step. Production retains its previous deployed code and model.

## Records

- [Final verification and source hashes](verification.json)
- [Pre-repair failed cases](edge-cases-before-failures.json)
- [All 91 post-repair cases](edge-cases-after.json)
- [Recommendation and API scenarios after repair](integration-after.json)
- [Native browser observations](browser-verification.json)
- Frozen regression inputs: `test/fixtures/specification_edge_cases.json`
- Regression tests: `test/test_spec_edge_cases.py`, `test/test_general_specifications.py`

The new edge-case suite is included in PR Checks. No workflow run was triggered during this work.

![Question text is not evidence](question-rejected.png)

![A stale tab cannot overwrite a newer condition](stale-edit-blocked.png)
