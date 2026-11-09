# Vision service and jobs

CPU screen-crack inference using an ImageNet-pretrained ResNet-18 and trained
linear head. The default remains the verified RGB `resnet18-head-v2` model.
The [optional layer4 candidate](../../docs/vision_serving_release.md) restores
fine-tuned weights and grayscale preprocessing after installing its complete bundle
and explicitly activating it. All weights are frozen during inference.
Predictions are provisional image observations;
they do not establish offered-unit identity or whole-device condition.

## Layout

- `src/inspectbeforebuy_vision/dataset.py`, `data_audit.py`: ingestion and audit.
- `preparation.py`, `preprocessing.py`: frozen review/group split and shared transform.
- `training.py`: head training, evaluation and explicit activation.
- `model.py`, `main.py`: hash-checked model loading and FastAPI inference.
- `tests/`: ingestion, split, preprocessing, training and real-checkpoint tests.
- `Dockerfile`, `pyproject.toml`, `uv.lock`, `.python-version`: locked CPU runtime.

Training/preprocessing are temporary jobs using this service's image and lock;
they are not additional persistent services. The root CLI is `scripts/vision.py`.
Frozen data/manifests and model artifacts remain in root `data/` and `artifacts/`.

## Run

From the repository root:

```sh
make run
docker compose logs --tail=100 vision
```

Vision listens internally on `8002`; API exposes `POST /vision/predict`.
Runtime mounts of `data/`, `config/` and `artifacts/` are read-only. Explicit tools
jobs use the writable override. `/health` indicates process health; `/ready`
requires valid model assets.

After Vision source changes:

```sh
docker compose build vision
docker compose up -d --no-deps --no-build --wait vision
```

## Prepare, train and activate

```sh
make data-install
make data-audit
make vision-prepare
make train VISION_ARGS='--run-id resnet18-my-experiment'
make evaluate VISION_ARGS='--run-id resnet18-my-experiment'
```

Use a new run ID. Training never changes the active model. Promotion requires
reviewing the API's approved provenance policy; `make vision-activate` checks it
before updating the pointer and restarting Vision. Restore the delivered baseline
with `make vision-activate MODEL_ID=resnet18-head-v2` and matching API/config assets.
`make vision-compare` creates the offline MobileNet comparison; its existing v1
report is immutable and the command refuses to overwrite it.

## Experiment tracking (W&B)

See [account setup and tracked training](../../docs/experiment_tracking.md).
`make vision-track TRACKING_ARGS='--entity YOUR_ENTITY --run-id ms3-wandb-trial-001'`
runs the real trainer and held-out evaluator under one W&B run. W&B is an opt-in
training dependency in the locked `tracking` group; serving images and their default
dependencies do not include it. The selected SDK version and installed package
versions are recorded in each experiment's `environment.json`.

The integration logs each epoch's loss and validation metrics, selected checkpoint,
final test metrics, configuration, split/code hashes and an allowlisted model
artifact. It never promotes the new model. Offline mode is explicitly labelled
and does not establish an online W&B submission. A real 10-epoch offline run is
[recorded](../../docs/evidence/ms3-experiment-tracking-20261108/offline-run.json).
It has since been uploaded to W&B. [Remote verification and dashboard evidence](../../docs/evidence/ms3-experiment-tracking-20261108/)
confirm the finished run, all ten epochs, final metrics and the model artifact hash.

`make vision-tracking-check` exercises logging, failure status, duplicate run IDs,
test/validation separation and artifact boundaries with fake SDK/training objects.
It needs no W&B account, network or PyTorch and does not measure model quality.

## Cloud Run

`Dockerfile.cloudrun` builds a self-contained image with the active model baked in;
`scripts/deploy_vision.py` stages its build context and deploys it. See
[deployment](../../docs/vision_deployment.md) and the [API reference](../../docs/prediction_api.md).
Requests are logged as one JSON line each for Cloud Logging.

## Test

```sh
make vision-check      # Discover ingestion and model tests in this service.
make vision-smoke      # Read-only API -> live Vision checks; requires the stack.
python3 scripts/check_vision_deployment.py --url URL [--gcloud-token]  # Any running instance.
```

Real-checkpoint cases need the pinned backbone, raw images and delivered head.
Native tests use `uv sync --project services/vision --frozen --python 3.11`, then
`uv run --project services/vision --frozen python -m unittest discover -s services/vision/tests -t . -v`.
Shared evidence-policy and App/API workflows remain in root `test/`.

See [dataset, training settings and results](../../docs/vision_baseline.md),
[evidence integration](../../docs/architecture.md#photo-inspection-and-screen-review) and
[model/data versioning](../../docs/data_versioning.md).
