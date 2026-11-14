# Reproducible Vision training on Vertex AI

The three-stage pipeline verifies/preprocesses frozen images, runs class-weighted
ResNet-18 layer4 training in a Vertex CustomJob, and evaluates the selected
checkpoint. It uses the existing W&B integration and never activates a model.

**Status, November 10:** implementation, pipeline compilation, local training and
hosted prediction checks passed. The training image and immutable inputs are in
private GCP storage. **Managed training and pipeline execution are not complete:**
the project's N1/E2 training quota is one CPU; the authorized request for four was
declined. Owner authentication works. This is a resource quota issue, not an IAM
or W&B authentication failure. See the [dated evidence](evidence/ms3-vertex-20261110/README.md).

The user subsequently selected a **one-CPU Cloud Run Jobs + Cloud Workflows fallback**.
Its implementation, acceptance status and TA walkthrough are documented separately
in [cloud_training.md](cloud_training.md). It reuses the ML stages without claiming
Vertex execution or changing this historical quota result.

## Protocol and stage boundaries

```mermaid
flowchart LR
    I[Immutable GCS inputs] --> P[Verify originals and reproduce grayscale exports]
    P --> T[Vertex CustomJob: layer4 and head training]
    T --> W[W&B metrics and model artifact]
    T --> E[Locked-checkpoint test evaluation]
    E --> R[Private GCS outputs and verification receipt]
    R -. separate reviewed promotion .-> C[Existing Cloud Run Vision service]
```

- **Inputs:** the original 391 retained photographs, 274/59/58 split and labels,
  original ImageNet backbone and `resnet18-head-v2` initial head. Public source
  identities/hashes match the existing versioned manifests. No seller messages,
  profiles, runtime database, `.env` or credentials enter the bundle/image.
- **Prepare:** verify original bytes, membership and known group/hash isolation;
  verify frozen grayscale PNG hashes and reproduce their exact decoded pixels
  (PNG compression bytes can differ across platforms); save lossless 224×224 letterboxes
  and their hashes. Training reads the verified grayscale exports through the
  existing shared letterbox/normalization transform. The saved 224px outputs are
  audit artifacts, not inputs that receive a second resize.
- **Train:** shared `expansion_training.fit`, original-data arm only, seed 42,
  batch 32, four Torch threads, AdamW, head LR `1e-4`, layer4 LR `1e-5`, weight decay
  `1e-4`, training-only class weights, 160 updates/5,120 presentations across ten
  validation rounds. Earlier layers and all BatchNorm state remain frozen.
  Validation macro F1 selects the earliest best checkpoint; validation alone
  selects the confidence threshold. There is no early stopping in this recipe.
- **Evaluate:** a separate stage loads both saved weight files after selection;
  reports accuracy, macro F1, confusion matrix, per-image predictions and abstention
  coverage on the unchanged 58-image test set. These previously used public test
  images are not an independent seller-photo benchmark.

The local reproduction selected round 4/threshold 0.5 and obtained 56/58 correct,
macro F1 0.9627. These are **local** results, not a Vertex execution claim. Across
Mac ARM and Linux AMD64, compare predictions and metrics and record any differences;
do not require or promise identical serialized weights. Within one locked execution,
artifact hashes and checkpoint round trips must match exactly.

## Configuration and identity

`config/vertex.json` selects project `ac215-507917`, region `us-east1`, one
`n1-standard-4`, 100 GB boot disk and a two-hour training timeout. No GPU, automatic
job retry, model activation or serving traffic change is configured. The first
acceptance run disables caching on all three stages. The build has a 30-minute
timeout. A quota ceiling does not reserve capacity or impose a spending cap.

Private objects live under `gs://ac215-507917-artifacts/inspectbeforebuy/ms3/`:

| Prefix | Content |
|---|---|
| `inputs/<build-id>/` | Original inputs, archive and completion manifest |
| `pipeline-artifacts/` | Vertex-managed stage descriptors/metadata |
| `runs/<run-id>/` | Atomic run reservation, submission receipt, stage bundles |
| `runs/<run-id>/failed-<stage>/` | Recoverable partial outputs/tracking files after failure |

Uploads use generation preconditions: existing objects cannot be overwritten.
Completion manifests are uploaded last. Downloads verify manifest, archive and
individual-file hashes and reject unsafe archive paths. W&B convenience symlinks
are omitted; their regular target files remain available.

The pipeline account launches jobs; the training account reads the W&B secret.
Both receive storage access restricted to the MS3 object prefix, bucket metadata
access and Artifact Registry read access. The training account has no model
deployment role. No service-account keys are created. Vertex supplies workload
credentials; local commands use ADC. W&B uses the existing team project at
`https://api.forge.coreweave.com`, with its key read from Secret Manager only at
runtime. Secret values never enter command arguments, Git or the image.

Existing setup is already applied. For a new approved project, first create the two
accounts and private W&B secret named in the config, then review/apply the IAM helper:

```sh
python3 scripts/setup_vertex.py
python3 scripts/setup_vertex.py --apply
```

The helper prints nonsecret commands and is additive; it does not remove existing
team permissions or make the bucket public. API enablement, billing and quota are
project prerequisites. [Google's pipeline setup](https://cloud.google.com/vertex-ai/docs/pipelines/configure-project)
describes the service-account and storage requirements.

## Reproduce and run

Install the separate locks; the cloud tooling and Vision environments intentionally
remain separate (including their different protobuf versions):

```sh
uv sync --project services/vision --locked --group tracking
uv sync --project tools/vertex --locked
services/vision/.venv/bin/python scripts/vision_data.py install
services/vision/.venv/bin/python scripts/vision.py models
gcloud auth application-default login
make vertex-preflight
```

Preflight reads billing, APIs, bucket privacy, service-account/secret existence,
regional CPU quota and frozen local source hashes. It does not submit jobs. It
fails while the quota is below four; this does not establish runtime IAM behavior,
which must still pass the real pipeline execution.

Build a new immutable image/input release (billable Cloud Build):

```sh
make vertex-build RUN_ID=ms3-your-build-id
make vertex-compile VERTEX_ARGS='--build-receipt test/output/vertex/ms3-your-build-id/build.json'
make vertex-run RUN_ID=ms3-your-training-id VERTEX_ARGS='--build-receipt test/output/vertex/ms3-your-build-id/build.json'
make vertex-verify RUN_ID=ms3-your-training-id
```

For the saved image, use `docs/evidence/ms3-vertex-20261110/build.json` as the build
receipt. Compilation is local and free of cloud calls. Submission requires an
explicit digest, hashed input descriptor and matching configuration. The run ID is
claimed in GCS before submission. A timeout after submission is an **unknown
outcome**: look up that pipeline ID; never delete the reservation and retry blindly.

`vertex-run` returns the resource name/console URL after submission. `vertex-verify`
returns nonzero until the pipeline and its CustomJob succeed. Then it downloads and
hash-checks outputs, checks train/evaluation lineage, and independently reads back
W&B metrics and downloaded head/layer4 hashes. Recovery of a completed build receipt
does not submit another build:

```sh
make vertex-build RUN_ID=EXISTING_BUILD_ID VERTEX_ARGS='--build-id CLOUD_BUILD_UUID'
```

For code-only rebuilds, `--reuse-inputs PRIOR_BUILD_RECEIPT` reuses a bundle only
after comparing every local input hash. Stages operate in isolated temporary roots;
no command writes the serving pointer. Failed tracking remains incomplete even if
weights exist; retained tracking files may be recovered and verified separately.

## Tests, logs and acceptance

```sh
PYTHONPATH=services/vision/src services/vision/.venv/bin/python -m unittest \
  services.vision.tests.test_vertex_workflow services.vision.tests.test_finetuning \
  services.vision.tests.test_expansion_training services.vision.tests.test_experiment_tracking
tools/vertex/.venv/bin/python -m unittest test.test_vertex_pipeline
```

The ML checks include actual gradients and frozen-state checks. Transport tests use
a labelled in-memory GCS boundary; compiler/submission tests make no paid calls.
The saved local run exercises real preparation, training and test evaluation.

Stage logs use `stage.started`, `stage.completed`, `stage.failed`, run ID, stage,
input/output descriptor hashes and source provenance. Training prints per-round
loss and validation metrics. In Logs Explorer, select the project and search for
the run ID; for CustomJob logs, use `resource.type="aiplatform.googleapis.com/CustomJob"`
and the job ID recorded by `vertex-verify`. The Vertex pipeline console provides
task status and direct log links. W&B provides the training curves; GCS retains
the full reports. No real pipeline log or pipeline graph screenshot exists yet.

The current Vision endpoint is documented in [the deployment guide](vision_deployment.md).
Its captured authenticated HTTP 200 response is paired with the matching Cloud
Logging request ID. GitHub collaboration grants access to repository evidence,
not Cloud Run invocation. A TF Google identity needs `roles/run.invoker`; verify
with that identity before declaring teaching-staff endpoint access complete.

To close MS3, obtain quota, execute one pipeline, run remote verification and save
the successful pipeline graph and W&B run screenshots beside the existing evidence.
Record the final submitted commit; the current image receipt explicitly records a
dirty working tree plus exact source hashes. It does not claim these changes were
already committed. Model promotion remains a separate reviewed release.
