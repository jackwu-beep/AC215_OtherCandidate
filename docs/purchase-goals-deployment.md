# Purchase goals prototype

All implementation is on `agent-scratch`. The backwards-compatible local API remains unchanged at its existing entry point. The multi-user app uses a separate, authenticated API; it does not expose legacy tracker, inspection, messaging or investigation routes.

## Local use

Set `IBB_GOAL_DB_PASSWORD` and `IBB_GOAL_USER_TOKENS` in private environment configuration. The latter is a JSON object mapping a distinct user name to a distinct randomly generated token of at least 32 characters. Do not use the committed fixture tokens for private data. In token mode, entering a token selects only that token's server-derived owner; there is no client-selectable owner ID.

For the explicitly requested shared team-test workspace, token `1` is enabled only with `IBB_GOAL_ALLOW_SHORT_TEST_TOKENS=1` and `IBB_GOAL_USER_TOKENS='{"reviewer":"1"}'`. Keeping the `reviewer` identity preserves the existing owner and records while changing the login token. The current local team-test service is `http://127.0.0.1:18594` (API 18094). Sessions using `1` share that service's goals, evidence and updates; this is one shared identity, not attribution to individual teammates. Other local environments retain their own authentication configuration.

Private local configuration is in `.env.collab-test`; the users-secret payload for a future test deployment is `secrets/collab-test-users.json`. Both are ignored by Git. For a cloud test deployment, store that payload as the configured users secret and pass `--allow-short-test-tokens` to `scripts/deploy_purchase_goals.py`. The flag reaches both API and worker; strict minimum length remains the default. All teammates must use the same deployed application/backend/database. A token does not copy or merge databases; carrying the local records to cloud still requires the documented migration. No cloud deployment is performed by preparing this configuration.

```sh
docker compose -f config/compose.goals.yaml up --build -d
```

Open http://127.0.0.1:18590. PostgreSQL and uploaded originals use named volumes. The API runs two reusable local workers. Models remain offline unless explicitly configured. The page shows this state rather than pretending an investigation completed.

For a zero-provider demonstration, `scripts/run_goals_fixture.py --root test/output/my-goals-demo --port 18090` runs the actual HTTP API and two workers with explicitly simulated model/marketplace data. Set the per-user token environment first. Run the existing Streamlit entry with `IBB_GOALS_UI=1` and `API_URL=http://127.0.0.1:18090`. Fixture UI and receipts identify the simulated data. This is not marketplace or model quality evidence.

## API

The documented API is available at `/docs` and `/openapi.json`. User routes require an opaque per-user bearer token, or signed IAP identity when configured. Cloud IAM caller authentication and end-user identity are separate. The frontend forwards the user token in `X-IBB-User-Token` when its Authorization header is used for Cloud Run service identity.

- `POST /v1/goals`: natural-language request, optional explicit requirements, category, budget scope, delivery location, deadline and bounded limits
- `GET /v1/goals`, `GET /v1/goals/{id}`: owner-scoped goals and current candidate recommendations
- `PUT /v1/goals/{id}`: replace the complete current request/explicit requirements using revision and event ID
- `POST /v1/goals/{id}/actions`: pause/resume/cancel, search again, refresh a candidate or record an external purchase
- `POST /v1/goals/{id}/candidates`: add an exact reviewed eBay variant URL
- `GET /v1/goals/{id}/candidates/{candidate}`: underlying saved investigation, evidence and unsent questions
- `POST /v1/goals/{id}/candidates/{candidate}/evidence`: add attributable actual-unit evidence or explicit corrections
- `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo`: authenticated model prediction, separate from verified device evidence
- `GET /v1/goals/{id}/trace`: private goal/model/task receipts
- `GET/PUT /v1/preferences`: explicit category-scoped preferences and versions; empty text stops future reuse
- `GET /v1/notifications`: durable, deduplicated updates
- `POST /v1/transcribe`: optional Google Speech-to-Text adapter; disabled by default

Goals keep preference snapshots from creation. Profile changes do not silently change existing goals. Purchases for another person do not inherit the owner's personal preferences. Current hard requirements always take priority. Source text never writes memory.

Price and shipping use USD cents. `before_tax` explicitly excludes tax. `all_in` cannot be recommended against a hard budget using a tax-exclusive listing price. Unknowns remain unknown. Recommendations require a fresh marketplace snapshot (one-hour validity), unchanged requirements/evidence and accepted independent case review. Refreshing changed facts invalidates the old recommendation before reassessment. Expired refresh budgets require user attention.

The initial prototype does not send seller messages, share a local buyer OAuth token, order or pay. Questions are unsent drafts, and users can supply replies and observations. Recording purchase only records an external decision. Vision is a provisional image signal and cannot automatically establish actual-unit identity, whole-device condition or a human observation.

## Cloud deployment

Target runtime: Cloud Run UI, private API and private worker; Cloud SQL PostgreSQL; GCS originals; Cloud Tasks; Cloud Scheduler. The same Python package supplies API and worker entry points. A task executes at most one new model request, persists its checkpoint and finishes its HTTP response. Waiting does not occupy a worker. Default admission is four global steps, two per user and two per goal. Queue delivery may repeat; database generation/lease/request receipts control execution.

Cloud prerequisites must exist and be authorized before applying deployment:

1. Enable the appropriate Cloud Run, Cloud Build, Artifact Registry, Cloud SQL, Tasks, Scheduler, Secret Manager, Storage and Vertex AI APIs.
2. Provision an Artifact Registry repository, PostgreSQL database, private GCS bucket, and regional Tasks queue. The database secret contains a PostgreSQL DSN using the Cloud SQL socket path. Store distinct per-user tokens in a separate secret.
3. Assign runtime identity only the required database, object, secret, queue-enqueue and configured model permissions. Task delivery identity needs worker invoker and the corresponding token-generation setup; the dispatcher needs permission to attach that identity. UI identity needs API invoker. Keep API and worker private.
4. Deploy the teammate's prediction container and provide `VISION_URL`; if private, enable `IBB_GOAL_VISION_IAM=1` and grant its invoker role to the API identity. It is deployed privately as `ibb-vision` at `https://ibb-vision-721196866177.us-east1.run.app` ([deployment](vision_deployment.md)); pass that as `--vision-url` and grant the API runtime account `roles/run.invoker` on `ibb-vision`. An unreachable Vision service produces unavailable, not a passing physical check.
5. Set eBay application credentials through secrets for real search/import. Reading listings does not authorize buyer messaging. Optionally configure a real read-only RAG endpoint; blank `RAG_URL` advertises no local knowledge capability.

Build both images with `gcloud builds submit --config config/cloudbuild.goals.yaml --substitutions _API_IMAGE=API_IMAGE,_APP_IMAGE=APP_IMAGE`.

`scripts/deploy_purchase_goals.py` requires explicit project, image, SQL, bucket, secret and service-account arguments. Without `--apply` it prints the deployment actions and changes nothing. `--apply` deploys the services, grants the named invoker bindings and creates the scheduler job; it is an infrastructure change. It assumes the named resources/permissions already exist. The first frontend is a public sign-in form with authenticated private data access. IAP can instead protect the UI, using verified IAP JWTs and `IBB_GOAL_IAP_AUDIENCE` on the API; install the IAP add-on and verify the actual deployed audience.

The scheduler calls `/internal/tick` once per minute. Jobs stored in PostgreSQL are the durable dispatch outbox, including expired leases. Named Cloud Tasks contain only a job ID. The worker is deployed with concurrency one and at most four instances. Internal IAM mode is only for an IAM-protected Cloud Run service; local internal endpoints require a distinct secret of at least 32 characters.

Original files and database/budget state must not depend on the Cloud Run filesystem. PostgreSQL backups/PITR and bucket retention require deployment-level configuration. SQLite-to-PostgreSQL migration includes goal, preference, request and audio receipts and fences old job generations. Stop source execution before cutover and verify the copied state before starting the target.

Voice accepts mono PCM WAV up to 55 seconds and four-megabyte screen photos. Google Speech requires `IBB_GOAL_SPEECH_ENABLED=1`, API access and workload identity; it has a separate ten-request daily user limit. Transcription requires user review before goal creation. Original audio is not retained by this adapter. Speech transport and IAP signatures are tested separately from fresh paid speech/cloud-IAP acceptance.

## MS3 evidence boundary

Cloud configuration is not evidence of an actual deployment. Preserve the hosted URL, image digest, owner-isolation/browser/worker results and accessible Cloud Logging queries after deployment. Monitoring emits goal/job/generation/role/error-type/latency metadata without private requests, evidence or tokens. Detailed traces remain authenticated.

The course training deliverables remain a separate team workstream: a reproducible logged training run, an automated preprocessing/training/evaluation pipeline, the trained prediction artifact, a functioning hosted prediction API and the required screenshots. An agent runtime queue does not satisfy a Vertex AI ML pipeline requirement. No new training run or public cloud deployment is claimed by this prototype document.

## V2 delivery and remaining external gates

The typed instruction path is `/v1/input/preview` then `/v1/input/commit`. Editing input invalidates the displayed preview. Previewed revisions expire after fifteen minutes. Current-goal changes, future preferences and beneficiary preferences are distinct operations. Existing buyer profiles can be explicitly uploaded to `/v1/preferences/import-profile` as private optional context; legacy unscoped profile files are never read by the goal API.

Owner messaging is implemented behind `IBB_GOAL_SELLER_CONNECTOR=ebay`; it remains disabled in deployment defaults. The account table encrypts tokens with `IBB_GOAL_ACCOUNT_KEY` (a Fernet key supplied through Secret Manager), and binds ciphertext to owner, application and eBay environment. `/v1/account/connect` and `/callback` keep single-use expiring state. Account verification requires the current listing and successful identity/message-scope reads. No legacy buyer-token file is inherited. Interrupted refresh requires reconnection rather than repeated grants.

An approved send is bound to current goal/case inputs, task ID, seller, listing and exact question. The durable outbox records dispatch before the external call. Unknown or interrupted sends block resubmission. No automatic send occurs on a planner decision. Read-only polling associates replies only with a conversation containing our sent message and the expected seller/buyer. Raw seller statements remain unverified evidence. Replies to changed input are retained for manual review; they cannot change preferences. Manual copy/paste remains available throughout. Real authorization, provider behavior and an actual authorized send have not been verified by mock tests.

`goal.step_started`, `goal.step_finished`, `goal.step_failed`, `goal.worker_loop_failed` and `goal.reply_poll_failed` are metadata-only events for Cloud Logging. Goal worker heartbeats and expired leases are persisted. Saved supervision distinguishes unavailable workers, expired leases, normal evidence waiting and specific exhausted allowances. Watchdog strategy changes use the same finite allowances and durable request receipts. Deadline summaries preserve unresolved alternatives; they do not relax requirements.

The read-only preflight at `test/output/super-agent-v2/cloud-preflight.json` found only Storage and Vertex services enabled. Cloud Run, SQL, Tasks, Scheduler, Secret Manager and Cloud Build are missing, and resource-list requests returned 403. Resource existence is unknown where access was denied. Consequently no new cloud resource, IAM policy, hosted user account or training execution was created during this development campaign.

Concrete pending resource review: three Cloud Run services (API max 2, worker max 4, UI max 1), one Cloud SQL PostgreSQL instance/database with backups/PITR, one private GCS bucket with retention, one regional Tasks queue, one one-minute Scheduler job, image storage/builds, and separate runtime/UI/task identities with the permissions above. Optional model prediction and ML training resources remain separate. These services can incur charges, particularly the database, image builds/storage and training; the 30-model-request allowance does not authorize them. Do not describe hosted multi-user or MS3 delivery as accepted until deployed URLs/digests, three real trial identities, observed queue progress, instance replacement/restore, TF login, prediction and training execution evidence have been recorded.
