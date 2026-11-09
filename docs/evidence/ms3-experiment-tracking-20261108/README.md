# W&B tracking verification, November 8

## Completed locally

- Installed the locked optional tracking group with W&B 0.31.0. Existing base
  dependency versions did not change.
- Restored the public dataset and verified its pinned archive checksum and frozen
  391-image split (274 train / 59 validation / 58 test).
- Passed 20 targeted tracking, split and training tests, including the real
  PyTorch epoch-observer test. SDK-boundary tests use labelled fake objects.
- Executed real CPU feature extraction, head training and held-out evaluation
  through the actual W&B SDK in offline mode. Ten epochs completed, epoch 7 and
  threshold 0.5 were selected using validation only.
- Test accuracy: 0.9137931034482759. Test macro F1: 0.9034299034299035.
- Recorded hyperparameters, epoch curves, final metrics, environment, source and
  split hashes, and an allowlisted model artifact. The serving pointer did not change.

The [receipt](offline-run.json) records the actual executed source hashes and a
dirty checkout based on `ff09fdd`. It does not claim that this integration was
already committed at that revision. New training metadata and the head are under
`artifacts/vision/ms3-wandb-offline-20261108/`.

The first sandboxed SDK startup failed before training because its local helper
could not start. Re-execution with the approved helper permissions completed.

## Uploaded and independently verified

[Open the finished W&B run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-wandb-offline-20261108).
The offline run was synchronized after local authentication. The original offline
receipt remains a historical record of how training executed.

[Authenticated verification](wandb-verification.json) confirms the remote finished
state, ten epoch records, validation-selected epoch/threshold, final metrics and
split hash. The verifier downloaded the `vision-model` artifact's classifier head
and checked its SHA256 against the local receipt.

[Actual dashboard screenshot](wandb-run.png) shows the finished run. Its captured
chart-builder view contains default summary panels without time-series data;
the complete epoch history and numerical results are independently verified in
the JSON above. This screenshot is not a substitute for the metric verification.

This completes the experiment-tracking evidence. Training executed locally on
CPU and was subsequently uploaded; the separate serverless-training and Vertex
AI Pipeline requirements still need their own implementation and evidence.
