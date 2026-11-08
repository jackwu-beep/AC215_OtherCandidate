# Vision experiment tracking with Weights & Biases

This implements the MS3 experiment-tracking workstream. One command trains a new
ResNet-18 classification head and evaluates its selected checkpoint while logging
to W&B. Training is local CPU execution, not Vertex/serverless training.

**Current evidence status:** W&B 0.31.0 is pinned in the optional `tracking` group.
Twenty targeted tests passed. A [real 10-epoch offline training/evaluation run](evidence/ms3-experiment-tracking-20261108/offline-run.json)
selected epoch 7 and produced 91.38% test accuracy / 0.9034 macro F1. Its active
model pointer remained unchanged. The run was subsequently uploaded to W&B;
[remote verification and a dashboard screenshot](evidence/ms3-experiment-tracking-20261108/)
record its finished state, all ten epochs and a downloaded model artifact whose
SHA256 matches the local model.

## 1. Create a W&B account and project

1. Sign in at <https://wandb.ai>. For a new account, use the site's normal sign-up flow.
2. Select your workspace or team. Create a project named `inspectbeforebuy-ms3`.
3. Its address looks like `https://wandb.ai/YOUR_ENTITY/inspectbeforebuy-ms3`.
   `YOUR_ENTITY` is the workspace/team slug, not an email address or API key.
4. Choose the project's visibility intentionally. Teaching staff need access to
   the run, or screenshots plus reproducible execution evidence in the repository.

## 2. Authenticate on your computer

From the repository root, with `uv` installed:

```sh
UV_CACHE_DIR=.cache/uv uv run --project services/vision --locked --group tracking wandb login
```

Follow the local prompt. If it asks for an API key, obtain it from W&B's account
settings/authorization page and enter it in your own terminal. Do not paste keys
into chat, source files, screenshots or Git. The tracking script does not read
the repository's `.env`. W&B uses its local login or `WANDB_API_KEY` configured
outside source control.

## 3. Prepare the existing frozen data and model

Use the same verified inputs as the untracked Vision baseline. With Python 3.11:

```sh
UV_CACHE_DIR=.cache/uv uv sync --project services/vision --locked
services/vision/.venv/bin/python scripts/vision_data.py install
services/vision/.venv/bin/python scripts/vision.py models
services/vision/.venv/bin/python scripts/vision.py prepare
```

The dataset download is about 326 MB and is verified against its frozen archive
checksum. The backbone is about 47 MB and is also hash-checked. Existing verified
assets are reused. The 391-image split remains 274 train / 59 validation / 58 test.
No new labels, split, threshold-selection rule or serving checkpoint is introduced.

## 4. Run an online tracked experiment

Replace `YOUR_ENTITY` with the workspace/team slug. Use a new run ID each time:

```sh
make vision-track TRACKING_ARGS='--entity YOUR_ENTITY --project inspectbeforebuy-ms3 --run-id ms3-wandb-trial-001'
```

The command uses the service's lock and its opt-in `tracking` dependency group.
It does not add W&B to the inference images. The first execution needs network
access to install packages and upload to the configured W&B project.

For every run, W&B receives:

- Hyperparameters, preprocessing configuration and train/validation/test counts.
- Dataset/split/configuration hashes, source-file hashes, Git revision and dirty state.
- Per-epoch training loss and validation accuracy, macro F1 and class metrics.
- Validation-selected epoch/threshold and the selected validation metrics.
- Held-out test metrics in a separate `test/` namespace, after selection finishes.
- A `vision-model` artifact with the classifier head, manifests, full reports,
  environment versions, reproduction sources and diagnostic confusion matrix.

Original photos, weight caches, `.env` and credentials are not in the artifact
allowlist. W&B's automatic code/Git capture is disabled; explicit source hashes
and allowlisted source files provide provenance instead.

The new model lives under `artifacts/vision/RUN_ID/`. A local tracking receipt is
written to `test/output/experiment-tracking/reports/RUN_ID.json`. The final output
prints the W&B run URL. `artifacts/vision/current.json` must remain unchanged.
Training, tracking or upload errors fail the command and preserve a failed receipt.
Do not reuse an ID from a failed run.

For an intentionally offline integration check, add `--mode offline`. It does not
establish an uploaded experiment or satisfy the screenshot requirement by itself.

After local login, the completed offline run can be uploaded without retraining:

```sh
services/vision/.venv/bin/wandb sync \
  test/output/experiment-tracking/wandb/offline-run-20261108_001600-ms3-wandb-offline-20261108
```

The original offline receipt remains historical. Verify the synchronized run is
finished in the configured W&B project before recording upload evidence.

For an independent authenticated readback of the run, metrics, epoch history and
model artifact:

```sh
services/vision/.venv/bin/python scripts/check_wandb_run.py \
  --receipt test/output/experiment-tracking/reports/ms3-wandb-offline-20261108.json \
  --output docs/evidence/ms3-experiment-tracking-20261108/wandb-verification.json
```

## 5. Capture submission evidence

Open the successful run URL and verify the project/run name, configuration,
training/validation curves, held-out metrics and model artifact. Save a screenshot
under `docs/evidence/ms3-experiment-tracking/` and preserve the successful receipt
and run URL there after execution. Screenshots must come from the actual run.
Do not commit the W&B cache, credential files or raw dataset.

For a reproducible rerun, use the recorded source/config/split and original frozen
input data with a new run ID. `model/environment.json` records the resolved SDK
and package versions; `services/vision/uv.lock` pins the tracking group:

```sh
make vision-track TRACKING_ARGS='--entity YOUR_ENTITY --run-id ms3-wandb-trial-002'
```

The serving service remains on the existing approved model. Model activation,
Cloud Run redeployment, serverless training and Vertex AI Pipelines are separate
operations and separate MS3 evidence.

## Implementation and checks

| Folder/file | Role |
|---|---|
| `services/vision/src/inspectbeforebuy_vision/training.py` | Real trainer with an optional per-epoch observer |
| `services/vision/src/inspectbeforebuy_vision/wandb_tracking.py` | W&B lifecycle, logging, artifacts, provenance and failure receipts |
| `scripts/track_vision_experiment.py` | CLI entry point |
| `scripts/check_wandb_run.py` | Authenticated remote run and model-artifact verification |
| `services/vision/tests/test_experiment_tracking.py` | SDK-independent control-flow regressions |
| `services/vision/tests/test_vision_model.py` | Actual PyTorch epoch observer regression |

```sh
make vision-tracking-check
# Requires the installed Vision environment:
services/vision/.venv/bin/python -m unittest \
  services.vision.tests.test_vision_model.TrainingTests.test_epoch_observer_receives_metrics_without_changing_the_training_history -v
```

Official references: [W&B quickstart](https://docs.wandb.ai/models/quickstart),
[Python SDK](https://docs.wandb.ai/models/ref/python),
and [SDK source](https://github.com/wandb/wandb).
