# One-CPU managed training evidence — November 10, 2026

**Verified: SUCCEEDED.** Run `ms3-cloudrun-20261110-r2` completed prepare → train →
evaluate in approximately 18 minutes using **Cloud Run Jobs + Cloud Workflows**,
the documented MS3 equivalent. Each job used one CPU, 4 GiB, one task and zero
configured retries. Vertex CustomJob/Pipelines remains blocked by the project's
N1/E2 CPU quota. Billing was not upgraded; storage and service identities remain private.

## Evidence to show the TA

| Requirement | Evidence |
|---|---|
| Serverless training and automated workflow | [Successful graph screenshot](workflow-succeeded.png), [execution record](workflow-execution.json), [final verification](verification.json) |
| Experiment tracking | [Finished training screenshot](wandb-training.png), [validation curves](wandb-validation.png), [remote W&B verification](wandb-verification.json), [training receipt](training-receipt.json) |
| Data and model lineage | [Immutable image/input release](build.json), [391-image preparation report](prepare.json), [selection lock](selection-lock.json), [model manifest](manifest.json) |
| Evaluation | [Locked test report](locked-test.json), [all ten training rounds](training.json) |
| Deployment and working API | [13 hosted checks](deployed-check.json), [sanitized response](api-response.json), [response screenshot](api-response.png) |
| Monitoring | [Cloud job logs](cloud-job-logs.json), [matching API log](api-logs.json), [preparation CPU/memory measurements](prepare-monitoring.json) |
| Reproduction configuration | [Deployment receipt](deployment.json), [workflow definition](workflow.json), [submission](submission.json), [preflight](preflight.json) |

[Open the successful workflow](https://console.cloud.google.com/workflows/workflow/us-east1/ibb-ms3-training-v2/execution/b7bdab2e-6083-48d0-842b-12035e930486/summary?project=ac215-507917).
[Open the W&B run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-cloudrun-20261110-r2).
Team authentication is required for both consoles.

## Measured results and checks

- Original 391 images; unchanged train/validation/test membership **274 / 59 / 58**.
- Grayscale frozen files retain their exact hashes. All 391 regenerated images have
  identical decoded pixels on Linux; PNG compression bytes differ from the original
  Mac export. These differences are recorded, never silently overwritten.
- Layer4/head training completed **160 optimizer updates across ten validation rounds**.
  Earlier layers and BatchNorm stayed frozen. Validation selected **round 4**, threshold
  **0.5**, validation macro F1 **0.982040**.
- Separate test evaluation: **56/58 correct (96.55%)**, macro F1 **0.962677**,
  confusion matrix `[[20, 2], [0, 36]]` in `[no_crack, crack]` order; coverage **100%**.
- Verification downloaded the final bundle and checked **1,225 file hashes**, all
  three successful job executions, pinned image/CPU identity, stage-to-stage lineage,
  checkpoint/evaluation hashes and all ten remotely logged W&B rounds. Head and
  layer4 weights were downloaded independently from W&B and matched their hashes.
- [Local regressions](local-tests.txt): **37 tests passed** covering integrity,
  workflow fencing, pipeline compilation, real layer4 gradients and W&B integration.
  [Linux preprocessing check](linux-preprocessing.json) and
  [local one-thread reproduction](local-one-thread.json) are separately labelled local evidence.

This reproduces a previously used test set; it is not an independent seller-photo
benchmark. The local and cloud runs agree on selected round, threshold and test
predictions, but weight bytes differ across CPU environments. Byte-identical
cross-platform training is not promised.

## Recovery and remaining boundaries

The [first attempt](first-attempt.json) failed before training because workflow
polling lacked `run.operations.get` and regenerated PNG compression bytes differed.
[Its logs](first-attempt-logs.json) are retained. The corrected v2 release used a
new immutable input bundle, image and run ID; no historical release was overwritten.

The deployed model remains **`resnet18-layer4-gray-v1`**. The new run is an
**unactivated experiment**. Training did not change the serving pointer or Cloud
Run traffic. TF invocation of the private Vision API still needs an identified
Google account and a live access test; GitHub collaborator access alone is insufficient.
The subsequently integrated [hosted agent acceptance](../ms3-production-20261110/README.md)
and [course trial access guide](../../cloud-release.md#teaching-staff-access) cover the
application separately. Direct private Vision invocation still requires Google Cloud IAM access.

See the [five-minute TA walkthrough and exact reproduction commands](../../cloud_training.md).
