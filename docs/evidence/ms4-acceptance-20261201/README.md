# Milestone 4 submission evidence index

This shared folder separates Jack's local application acceptance (Subplan A) from
Yifan's CI and documentation verification (Subplan B). The folder name identifies
the December 1 submission; each record identifies its tested source separately.

| Requirement | Evidence and reproduction |
|---|---|
| Design, mockups, architecture, data flow, sequences, API and code layout | [Application design](../../app_design.md) |
| One-command containerized local app | `make demo`; [recorded local acceptance](local-acceptance.md), [machine receipt](local-acceptance.json) |
| Frontend/API/model interaction | [Purchase board](local-screens/purchase-board.png), [cracked PNG](local-screens/prediction-screen-png.png), [intact JPEG](local-screens/prediction-screen-jpeg.png) |
| Error/empty states and login usability | [Vision unavailable](local-screens/vision-unavailable.png), [RAG unavailable/empty search](local-screens/rag-unavailable-empty-results.png), [restored login sidebar](local-screens/login-sidebar-restored.png) |
| Local startup regressions and lint | [Startup tests](local-startup-tests.txt), [lint](local-lint.txt), [checksums](local-checksums.json) |
| Required GitHub Actions jobs and API coverage | [CI verification](ci-verification.md), [sanitized machine-readable record](ci-verification.json) |
| Automated test strategy/manual reproduction | [Test guide](../../../test/README.md) |

## Scope and ownership

- **Subplan A:** `local-acceptance.*`, `local-checksums.json`, `local-lint.txt`,
  `local-startup-tests.txt`, and `local-screens/`. Jack's recorded run tests source
  `777972d95efe9b4c01e4e4879f283d90d9988b19`: six browser/HTTP cases and ten startup
  checks passed. Existing Docker caches were available. This is not an empty-cache
  installation or a new live-market/provider test.
- **Subplan B:** this index, `ci-verification.*` and `design-verification.*`.
  The CI record gives run URLs, source SHAs, downloaded artifact provenance,
  coverage totals and actual skips. Referenced screenshots remain Jack's recorded
  evidence; linking them does not claim that Subplan B recaptured them.
- The application and tests use local listing/planning fixtures; Vision, RAG,
  PostgreSQL, original uploads and HTTP/browser integration are real. The formal
  held-out campaign remains gated and is not an MS4 software-test result.

## Final integrated-commit check

After both workstreams are accepted into `milestone4`, identify the full resulting
SHA and wait for **that SHA's CI passed check**. Verify lint, API/PostgreSQL and
four-repeat negotiation, App/Vision/RAG/Vertex suites, all four image builds and
browser E2E. Download `api-test-reports` and check the actual coverage percentage,
complete source-file inventory, JUnit and exact skips. An earlier green base or
feature-branch run does not certify a later merged commit.

Raw browser ZIPs, logs containing generated tokens, `.env.traceroot`, runtime state
and credentials are not submission files. Download CI artifacts only with repository
access and keep raw troubleshooting material outside Git.
