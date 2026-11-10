Current status: the issues reported in this audit have been repaired locally. See the [repair and final test results](../ms3-edgecase-repair-20261109/README.md). The observations below describe the earlier audit; full-project testing still has the asset limitations recorded in the repair report.

# Follow-up edge-case audit

2026-11-09, local development tree. Release readiness: blocked by the issues below. No commits, pushes, PRs or deployments were made. These probes use synthetic listings, temporary databases and deterministic model fixtures; they do not send seller messages, contact paid model providers or change production.

The previous repair corrected common unit and attribute ownership paths. It did not establish complete semantic coverage. Passing regression tests described the cases covered by those tests, not the absence of other defects.

## Verified coverage

- All 96 permutations of RAM/SSD/VRAM ordering, prefix/suffix labels and space/comma separators produce the same independent buyer predicates and listing claims
- After the narrow regression repair, 192 API/agent/question tests and 44 app tests pass with zero skips
- The audit includes 91 targeted checks: 46 meet the stated expectation and 45 do not; these deliberately selected adversarial inputs are not a production failure-rate estimate or 45 independent bugs
- Four of the failed checks concern explicitly required attributes outside the structured form schema; other failures include repeated manifestations of the same root cause and conservative usability failures
- Eight API/workflow scenarios verify downstream impact independently of the pure parser probes

## Open issues

| Priority | Root cause | Reproduction | Observed behavior | Required behavior |
| --- | --- | --- | --- | --- |
| P1 | Evidence grammar does not distinguish a question from an observation | `Battery health: 90%?` through the observations API | HTTP 200; stored as current/asserted observation; one previously waiting candidate becomes recommended in the deterministic workflow | Reject questions and preserve uncertainty; a question is not a measurement |
| P1 | Installed capacity is conflated with supported/expandable capacity | Goal `Laptop RAM 32GB`, listing `Laptop supports RAM up to 32GB` | Title becomes a 32 GB installed-RAM claim; both synthetic candidates become recommended | Treat support limits as capability information, leaving installed RAM unknown |
| P1 | Device/variant scope recognizes only some accessory and model forms | `iPhone 15 Pro replacement screen`; `Galaxy S24+` vs `Galaxy S24`; title `iPhone 15 Pro / iPhone 14 Pro` | Scope reports MATCH; the deterministic workflow can recommend these candidates | Exclude an explicitly offered component, preserve Plus, and require selected variant identity |
| P1 | Required conditions outside the schema lack a coverage warning | `iPhone 15 Pro must support eSIM` | Preview is ready with no structured requirements or clarification | Preserve the request, explicitly flag unhandled hard conditions and prevent a misleading confirmation |
| P1 | Unconsumed predicates are not checked comprehensively | `battery health >=90% and <=95%`; `512GB optional`; `not network unlocked` | Upper bound disappears; optional becomes mandatory; negated unlock becomes true | Account for every predicate and its scope, or request clarification |
| P2 | Multi-range combination mutates overlapping rows | `storage 128GB to 256GB to 512GB` | API returns 422 with `list.remove(x): x not in list` | Return a user-readable clarification without an internal exception |
| P2 | Malformed values are masked when a second valid capacity exists | `MacBook storage 1,5GB RAM 16GB` | Ready preview retains only RAM and silently omits malformed storage | Flag the malformed fragment even when another field parsed correctly |
| P2 | Quantity, suffix and compound-noun handling remains incomplete | `2x1TB SSD`; `512GB minimum`; `without lens cap` | 1 TB instead of unresolved two-drive capacity; equality instead of minimum; lens inclusion inferred from lens cap | Interpret the qualifier correctly or leave the condition unresolved |
| P2 | Evidence intake is more limited than buyer/title parsing | `8GB VRAM and 16GB RAM` | Intake requests clarification instead of suggesting the two facts | Safely accept supported suffix forms without losing attribute ownership |

Other adversarial evidence cases include old-device facts, historical readings, guarantees, and negation surrounding a boolean statement. Some are incorrectly suggested as facts. The preview still requires confirmation, but the quick observations route demonstrates that confirmation alone does not compensate for an incorrect current/asserted interpretation.

The scope integration scenarios intentionally use deterministic reviewers that accept the supplied evidence. Their significance is that independent application checks do not block these inputs when the reviewer accepts them. They do not establish that a real hosted model will recommend every such listing.

Unsupported hard requirements remain in the request text; they are absent from structured requirements and the confirmation warning. This audit does not claim that every later model ignores the retained text. It shows that the explicit confirmation and recommendation conditions cannot reliably enforce those requirements.

## Regression found and repaired in this audit

Adding graphics-memory and lens-inclusion metadata had not added their corresponding seller-question matching entries. Once either field was already supported and another condition still needed a question, `seller_question_message` could raise `KeyError('video_memory_gb')` or `KeyError('lens_included')`.

Both entries are now present. Two complete synthetic computer/camera workflows also reach WAITING with an appropriate pending question and no internal error. The regression test iterates every metadata attribute, verifies that a question for the remaining battery condition can be generated and checks the final 300-character limit. This narrow follow-up repair does not close the semantic issues above.

## Remaining validation limits

- Hosted eBay, model, Cloud Tasks and Cloud Run behavior was not exercised in this audit
- Browser cold starts, slow-network modal latency, real image failures and rapid interactions across tabs still need a release acceptance pass
- Earlier local idle-refresh and account-switch browser checks remain valid for their tested scenarios; they are not a guarantee against every future source of redraws
- Production remains on its prior deployed version

## Records and reproduction

- [Targeted inputs and actual results](results.json)
- [Capacity permutations](capacity-permutations.json)
- [API and recommendation-flow results](integration-results.json)
- [Resolved-metadata workflow checks](resolved-metadata-workflows.json)
- [Final verification record](verification.json)

Run from the repository root with the API and app test dependencies installed:

```sh
IBB_ENV_FILE=/dev/null PYTHONPATH=services/api/src:services/app/src:. \
  services/api/.venv/bin/python docs/evidence/ms3-edgecase-audit-20261109/reproduce.py

IBB_ENV_FILE=/dev/null PYTHONPATH=services/api/src:services/app/src:. \
  services/api/.venv/bin/python docs/evidence/ms3-edgecase-audit-20261109/reproduce_integration.py
```

The diagnostic scripts record unmet expectations instead of terminating at the first defect. A zero process exit code from these scripts is not a passing audit; inspect the recorded assertions and open issues.
