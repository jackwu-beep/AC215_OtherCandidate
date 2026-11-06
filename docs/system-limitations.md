# Evaluation scope

The purchase-goal system is an integrated prototype. Software correctness, model quality and actual cloud execution are separate acceptance dimensions.

- Workflow, persistence, owner isolation, evidence invalidation and model contracts have automated tests. Fixture responses and response replays are explicitly labelled; neither measures live model quality.
- Historical independent reviews of 40 real listings produced no verified purchase-positive denominator. Market recommendation Recall and Precision therefore remain unestablished. Search coverage, investigation coverage, ranking value and missing-evidence rates must be reported separately.
- Image classification is provisional and image-scoped. Battery capacity, shutter count and unit identity require the relevant evidence; absent evidence is not a failed item and cannot become a passing recommendation.
- Investigation/search/detail/model limits bound execution. Daily-quota waits resume eligible work automatically; unknown outcomes require review and stale listings are refreshed first. Per-goal cumulative limits remain finite and are never silently refunded or increased. Automatic renewal of those cumulative limits remains product work. Reads, comparison and saved evidence remain available.
- Model-provider switches require the same JSON role contracts plus provider-specific real acceptance. Retrained Vision models require a compatible prediction contract and an updated provenance manifest. Different Vision tasks require an explicit adapter/version change.
- Cloud IAM, actual queue delivery, closed-browser progress, instance replacement, TF access and Cloud Logging require hosted acceptance. Local containers are not evidence of those cloud behaviors.
- Seller questions are unsent drafts unless the exact send is authorized. Real account/send acceptance, cross-category recommendation quality, reusable experience effectiveness, voice recognition and purchase attribution are separate evaluation tracks.

Training/pipeline evidence and model accuracy are documented by the Vision workstream. The agent's durable execution queue does not replace the course ML pipeline requirement. Current deployment checks are recorded in [the Milestone 3 predeployment report](evidence/predeployment-final-20261106/verification.json).
