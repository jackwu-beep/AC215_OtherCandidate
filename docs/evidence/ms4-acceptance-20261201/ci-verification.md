# MS4 CI and coverage verification — Subplan B

## Verified baseline, not a new run

The integrated base `7138ab866ba97c9e966a09eb325c5c826b5308d7` has a
[successful GitHub Actions run](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/46564685175).
Subplan B retrieved the actual run status and downloaded its
[`api-test-reports` artifact](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/46564685175/artifacts/15448308218).
The [machine record](ci-verification.json) retains the tested SHA, artifact checksum,
coverage totals, test results and negotiation trials.

- **API line coverage: 89.57%** (15,268 of 17,046 executable statements).
- **124 API Python source files** represented, including unimported modules;
  source inventory checked against `services/api/src`, with no missing files and
  zero excluded lines in the coverage report.
- **1,561 API tests**, zero failures/errors, one explicit skip:
  `test.test_inspections.OCRFallbackTests.test_original_photo4_local_regression`
  because the historical original photo was not restored. It is not counted as
  an executed photo regression.
- The required PostgreSQL job and four negotiation acceptance repetitions completed
  in the recorded CI run. Full job and artifact details are available on its page.

## Fresh Subplan B checks

The [first branch CI run](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/46568175502)
tested `c6a278439212a4b21de967e17ab2a215460c4f6c`. Its application/API tests
completed (1,574 collected, no failures/errors, the same one historical-photo skip),
as did all four negotiation repetitions, service suites, four builds and browser E2E.
**The run failed:** in-process coverage-publisher fixtures interfered with the
outer collection, and the all-source gate correctly rejected the resulting 0% report.
JUnit, JSON, XML and HTML still uploaded in its
[failed-run artifact](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/46568175502/artifacts/15450936892).
This is not a passing coverage measurement.

The correction isolates coverage fixtures in subprocesses and adds a regression
that measures a caller's probe after exercising a publisher fixture. The latest
branch checks and downloadable reports remain visible under
[GitHub Actions](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/workflows/pr-checks.yml?query=branch%3Ateammate%2Fms4-ci-docs).
Review the actual latest revision/result; the earlier base result does not certify it.

Fresh local checks: 14 CI guardrail tests passed, without failures/errors/skips,
and the locked repository Ruff check passed. These validate test discovery,
required-job outcomes, failed-test reporting, all-source coverage and export before
threshold enforcement. Running the guardrails under an outer coverage process also
retained the measured runner lines. These are not a fresh full local application run.

### Coverage restored; documentation contract caught and repaired

The [next PR run](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/46572777541)
tested merge candidate `e57322ac15ab81e52c1c5582cd74893d50a218b6`
(branch head `a108b6c61e688e941ea24da7f0c1169c888385a3`). Its
[downloaded API reports](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/46572777541/artifacts/15453135312)
measured **89.58%** coverage: 15,270 / 17,046 statements, all 124 files,
zero excluded lines. The coverage gate passed, confirming the collection fix.

The overall run still failed: of 1,575 collected tests, the sole failure was
`test.test_goal_api_documentation.GoalAPIDocumentationTests.test_readme_methods_and_paths_exist_in_the_running_openapi_contract`.
The README rewrite had removed the required endpoint quick reference. Its 13 current
routes were restored and checked against real generated OpenAPI locally; the original
test now passes unchanged. The same one historical-photo test remains skipped.
Four negotiation repetitions, browser E2E, all builds and other service jobs passed.
This run proves that JUnit and every coverage format remain downloadable after a
test failure; it does not establish passing CI for the corrected branch.

## What fails CI

- A Ruff error, failed image build or failed non-root packaged import.
- Any unit/integration assertion, import error or runner failure.
- Missing required PostgreSQL configuration; the CI database integrations are required.
- Negotiation acceptance with any failure, error or skip in its four repetitions.
- API line coverage below 50%, missing measured data, omitted API modules,
  missing source files in the report, or an export failure.
- Failed browser acceptance or cleanup; system-test skips are not accepted.
- A required job that failed, was skipped/cancelled or is missing from the aggregate.

Coverage and test artifacts upload with `always()` conditions, including after
failures. An uploaded report does not turn the failed test step green.

## Final handoff

Subplan B works only on `teammate/ms4-ci-docs` and does not merge or deploy.
Jack's application source is already included in the base. After the documentation/CI
workstream merges into `milestone4`, recheck the resulting full SHA and its required
checks before submitting it on Canvas. Prior evidence is revision-scoped.
