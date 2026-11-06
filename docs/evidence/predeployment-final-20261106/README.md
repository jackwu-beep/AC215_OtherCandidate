# Milestone 3 agent predeployment verification

The submission source is `milestone3`. No Cloud Run services were deployed, APIs enabled, cloud resources created, or paid language-model calls made by this verification. Infrastructure inventory requests were read-only.

## Executed checks

| Check | Result | Scope |
|---|---|---|
| Shared regression | 1,190 passed of 1,191; no failures/errors | Real isolated PostgreSQL enabled; one historical original-photo4 test skipped |
| Final quota/API-documentation follow-up | 25 passed | Includes 10 SQLite and 10 actual PostgreSQL daily-resume tests |
| App / API service tests | 35 / 6 passed | Final source; zero skips |
| Exported schemas | 18 current | Compared to committed contracts |
| API and App images | Built for Linux/amd64; image smoke passed | Nonroot `app` user; API includes PostgreSQL and cloud-auth add-ons |
| HTTP workflow | Passed, 28 steps | Separate API/worker processes, real PostgreSQL, duplicate delivery, worker restart and two users |
| Positive and negative recommendations | Recall 1.0, Precision 1.0 | Three positives in a synthetic fixed-price oracle; no claim about real-market quality |
| Vision integration | Actual frozen checkpoint inference passed | Image hash/provenance, owner-scoped original, provisional evidence only |
| Vision unavailable | 503; saved text workflow retained | No extra model call or purchase recommendation change |
| GCP inventory | Completed, not ready for deployment | Deployment and model identities checked separately; see sanitized reports |

The shared regression preceded a final queue-timestamp correction. The 25-test follow-up ran afterward against the final code and actual PostgreSQL. API/App image smoke also used the final image. The HTTP/Vision run preceded that metadata-only correction and is not presented as a second run of the final image.

The earlier actual browser journey opened the correct eBay listing in a second tab, retained the original purchase board, and recorded a listing visit without recording a purchase. Its dated evidence remains in [the earlier release report](../cloud-release-20261106/verification.json); it was not repeated as a new cloud/browser acceptance here.

## Changes validated

- Daily user/global allowance exhaustion persists a wait, displays the reset, and resumes eligible work through scheduled ticks. Repeated ticks, paused/closed goals, changed requirements, unknown provider outcomes and cumulative caps remain guarded.
- A stale listing is refreshed and filtered before another model request. A now-overbudget listing does not receive another model call. Exhausted detail allowance stops with an explicit reason.
- The GCP checker accepts an explicit deployment identity and distinguishes disabled APIs from missing permissions. Default reports omit personal principals and credential paths.
- The README comparison endpoint now correctly documents `POST`; a test checks documented endpoint/method pairs against runtime OpenAPI.

## Remaining release gates

1. **Provisioning:** authorize billing/resource creation, enable the missing APIs, create the SQL database, private bucket, Tasks queue, Artifact Registry repository, secrets and scoped runtime identities. The deployment script assumes these prerequisites exist.
2. **Hosted execution:** deploy an isolated test environment; verify real service IAM, Tasks/Scheduler delivery, closed-browser progress, instance replacement, Cloud SQL/GCS persistence and recovery. Local tests do not establish these cloud behaviors.
3. **Hosted user journey:** two distinct users, TF access, real candidates/photos, automatic investigation, evidence update, comparison, exact eBay variant/new-tab return and visit receipt.
4. **Model integration:** connect the final deployed Vision model with a compatible image and approved manifest. The local baseline Vision image is Linux/arm64 and is not a Cloud Run release image. Any language-model/provider switch needs bounded native contract/quality acceptance.
5. **Operational evidence:** save service URLs, immutable image digests, code revision, successful/error API screenshots, Cloud Logging queries/access, and a rollback/restore exercise. No deployed-system screenshots are claimed yet.

These are staging/deployment gates, so they cannot pass before a test deployment exists. They are not silently waived or represented by mocks.

## Product evaluation boundaries

- Real-market recommendation Recall/Precision remain unestablished: the historical 40-listing review had zero independently verified purchase positives. Synthetic success does not fix that denominator.
- Per-goal cumulative search/detail/investigation/model allowances remain finite. Automatic daily recovery is implemented; unlimited multi-week renewal is not.
- Seller follow-ups remain unsent drafts unless an exact send is authorized. Seller-account operation, final purchase attribution, cross-category quality and learned-experience effectiveness are separate evaluations.
- Vision training, tracked experiments and the Vertex ML pipeline remain the separate Vision course workstream.

See [machine-readable verification](verification.json), [runtime HTTP/Vision evidence](runtime-quality.json), [deployment-identity inventory](deployment-preflight.json), [model-identity inventory](model-preflight.json), [reproduction instructions](../../../test/README.md#isolated-predeployment-http-acceptance), and [deployment steps](../../cloud-release.md).
