# MS4 local application acceptance — Jack

Executed **November 30, 2026 (America/New_York)** for the December 1 submission.
Tested application/test source: **`777972d95efe9b4c01e4e4879f283d90d9988b19`**.
The later evidence-only commit does not change those source files; their SHA-256
hashes are recorded in [the machine-readable receipt](local-acceptance.json).

## Result

- **6 browser/HTTP E2E cases passed**, zero failures, errors or skips.
- **10 local-startup/configuration tests passed**: [output](local-startup-tests.txt).
- Locked Ruff checks passed for the two changed Python files: [output](local-lint.txt).
- Fresh generated project/state and private credentials; no manually prepared `.env`,
  eBay key or cloud login was needed. Existing Docker build/download caches were
  available: this is not an empty-Docker-cache or a new-machine installation claim.
- Actual PostgreSQL, Qdrant, RAG and Vision services ran. Readiness and an additional
  real intact-screen prediction are saved in the receipt. Marketplace listings and
  goal/planner/reviewer responses were explicitly local fixtures in `offline` mode.

The isolated run used Docker-assigned loopback ports because the existing local
apps already occupied the default ports. Tests restarted all persistent services,
reran the supported launcher, and checked recommendations, model-call counts,
credentials and original photo bytes survived. Disposable test projects/volumes
were removed after evidence collection; existing application projects were retained.

## Runtime repair

When `--api-port 0` was used, startup previously passed
`http://127.0.0.1:0` to the UI as its public API address. The launcher now starts and
checks the API first, discovers its actual published port, writes that address into
the generated environment, then starts the UI. Repeating startup refreshes the
address after restart. Fixed configured ports use the same sequence.

The browser regression checks the **running UI environment** against the actual
API port, both after initial startup and after restarting the persistent services.
It also checks that a logged-out user can collapse/reopen the sidebar and reach
the token field. Streamlit slides the sidebar out of the viewport, so the test
checks viewport intersection and the expanded state rather than DOM removal.

## Browser cases

| Case | Verified behavior |
|---|---|
| Purchase/photo/restart | Instruction confirmation, two fixture candidates, real reference links, PNG/JPG/JPEG predictions, original-byte retrieval, persistence and manual fixture purchase outcome |
| Duplicate/stale writes | Reused event returns the same goal; stale revision is rejected without pausing the goal |
| Empty search/RAG outage | Empty state and visible retrieval error; retrieval recovers after service restart |
| Sidebar/public API | Collapsed sidebar can reopen before login; browser-facing API URL matches Docker's active port |
| Uploads/ownership | Exactly 4 MiB accepted; unsupported, empty, oversized and malformed inputs rejected; another owner cannot access goals/photos |
| Vision outage | Visible model-unavailable message, existing recommendations preserved, prediction succeeds after recovery |

## Screenshots

Access-token fields are masked during browser capture. Images are original
screenshots of the fixture-based local workflow; model outputs use real inference.

- [Purchase board](local-screens/purchase-board.png)
- [Cracked PNG prediction](local-screens/prediction-screen-png.png)
- [Intact JPEG prediction](local-screens/prediction-screen-jpeg.png)
- [Vision unavailable](local-screens/vision-unavailable.png)
- [RAG unavailable and empty search](local-screens/rag-unavailable-empty-results.png)
- [Sidebar login restored](local-screens/login-sidebar-restored.png)

## Reproduce

With Docker running and `uv` installed, from the repository root:

```sh
make e2e
```

The saved run used `tools/e2e/.venv/bin/python scripts/e2e.py --keep` to retain its
isolated project long enough to inspect readiness and screenshots, then removed
only that project's containers/volumes. `make e2e` performs cleanup automatically.
Fresh generated credentials, service initialization and real browser/HTTP journeys
are part of the runner. Linux browser prerequisites are documented in
[the test guide](../../../test/README.md#full-application-acceptance).

Raw Playwright ZIP traces and unredacted stdout/JUnit remain in ignored local test
output; they can contain generated fixture tokens and are not submission files.
[Checksums](local-checksums.json) cover this note, the receipt, test outputs and screenshots.

This acceptance does not establish remote CI status, the 50% API coverage
requirement, live eBay/LLM quality, cloud deployment or real purchase/messaging.
Those are separate from the scoped local application checks; Subplan B owns the
final CI/coverage reports and README evidence index.
