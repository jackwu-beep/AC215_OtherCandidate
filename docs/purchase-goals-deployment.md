# Purchase-goal runtime

See the [Cloud Run deployment guide](cloud-release.md) for service topology, prerequisites, model configuration, Vision integration, API examples, verification and logs.

The separate [Vision prediction service](vision_deployment.md) is deployed privately as `ibb-vision` in `ac215-507917` / `us-east1` at `https://ibb-vision-721196866177.us-east1.run.app`. Pass its URL, service name, region and approved manifest to the goal deployment script, and grant the goal API runtime account `roles/run.invoker`. See the [prediction API contract](prediction_api.md). The goal application itself still needs deployment and hosted acceptance.

For local use, `config/compose.goals.yaml` runs PostgreSQL, API/workers and the purchase UI. Distinct private tokens map to server-derived owners. Shared team testing with token `1` is an explicit opt-in through `IBB_GOAL_ALLOW_SHORT_TEST_TOKENS=1`; it represents one shared identity.

The local guarded trial runner is `scripts/run_live_purchase_goals.py`. Its persistent request and estimated-cost limits are test-only; Cloud Run uses `goals_entry`, `goal_worker_app` and `goal_redirect_app`. Do not replace a runtime ledger to regain test allowance.

Goal preferences are snapshotted at creation. Current hard conditions take priority over history; source text cannot change memory. Uploaded originals and private evidence remain owner-scoped. A changed condition or new evidence invalidates the old recommendation.

Cloud state belongs in PostgreSQL/GCS, not instance files. Before migrating local SQLite state, stop source execution, back up and verify the copy, and fence old job generations. Backups/PITR and object retention are infrastructure settings.

Seller messaging remains disabled by default. Optional owner-specific OAuth, encrypted account storage, exact-message approval, durable outbox/inbox and unknown-send protection are separate from listing search. Real sends need explicit approval. Manual seller replies remain usable.

Optional Speech-to-Text accepts bounded mono PCM WAV and requires confirmation of the transcript before goal creation. It has independent permissions and quotas. Neither voice nor seller sending is required to use the text/evidence workflow.

Known evaluation boundaries are in [evaluation scope](system-limitations.md).
