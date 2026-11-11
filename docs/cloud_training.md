# One-CPU cloud training and TA walkthrough

This is the **Cloud Run Jobs + Cloud Workflows equivalent** allowed by the MS3
rubric. It does not claim a successful Vertex Pipeline or CustomJob. The Vertex
implementation is retained in [the Vertex guide](vertex_training.md); its N1/E2
training quota remains insufficient.

**Verified run:** `ms3-cloudrun-20261110-r2` succeeded on November 10 in about
18 minutes. All three job executions, 1,225 output file hashes, W&B history and
uploaded checkpoint hashes passed independent verification. Test accuracy was
96.55%, macro F1 0.9627. [Screenshots and receipts](evidence/ms3-cloudrun-workflow-20261110/README.md).

## Design and reproducibility

```text
Private GCS inputs + digest-pinned training image
    → Workflows: prepare → train → evaluate
                  ↓         ↓        ↓
             Cloud Run Jobs (one task, one CPU, 4 GiB each)
                            ↓        ↓
                           W&B   GCS reports/checkpoints

Existing Cloud Run Vision API stays on its approved model.
```

Each stage runs sequentially with one task, no automatic task retries, and a
two-hour task timeout. The Workflows connector waits for each execution to finish;
a failed stage stops the workflow. Jobs have immutable deployment names and image
digests. A new release uses new names rather than changing a running experiment.

The shared ML stages preserve the original **391 images, 274/59/58 split**, grayscale
conversion, letterboxing, seed, class weights and optimizer settings. Training
updates layer4 and the classifier head for **160 updates across ten validation
rounds**, freezing the earlier trunk and all BatchNorm state. The sole compute
change is **one PyTorch thread**, recorded in the protocol and W&B configuration.
Validation selects the checkpoint and threshold; the separate final stage reads
the locked checkpoint before evaluating the previously used test set. The full
recipe is documented in [the shared protocol](vertex_training.md#protocol-and-stage-boundaries).

Private GCS `inspectbeforebuy/ms3/cloudrun-runs/<run-id>/` holds reservations,
stage claims, create-only bundles, descriptors, context and reports. Each stage
verifies the preceding bundle's hashes. The manifest is published last; a next-stage
descriptor is published only after a complete stage upload. Both CLI submission
and runtime stage claims reject duplicates. A direct Console rerun with the same
run ID cannot repeat training. An ambiguous submission must be investigated before
using a new ID; it is not silently retried.

The existing training service account reads the private inputs and W&B Secret
Manager secret. The orchestrator receives permission to execute only these three
jobs with overrides. No key is baked into the image, stored in workflow arguments,
or included in the evidence. No public endpoint is added for training.
The orchestrator also receives a project custom role containing only
`run.operations.get`, needed to poll completion of those job executions.

PNG byte encoding differs between the local Mac and Linux zlib builds. The input
bundle therefore includes all 391 frozen grayscale PNGs as well as originals.
Preparation checks their exact saved file hashes, regenerates grayscale from each
original, and requires identical dimensions and RGB pixel bytes. Compression-only
differences are recorded; pixel differences fail the run. Frozen files are never
overwritten. Lossless 224×224 outputs are produced from the verified pixels.

## Commands

Use the existing project `ac215-507917`, region `us-east1`, and approved service
accounts. Local ADC and the locked tooling/Vision environments are prerequisites:

```sh
uv sync --project tools/vertex --locked
uv sync --project services/vision --locked --group tracking
gcloud auth application-default login
gcloud services enable workflows.googleapis.com workflowexecutions.googleapis.com --project ac215-507917
make cloud-training-preflight
make cloud-training-compile
```

`config/cloud_training.json` sets job/workflow names and execution limits;
`config/vertex.json` retains shared project, storage and tracking configuration.
Build inputs include the original raw images, frozen grayscale exports and initial
weights. Prefer rerunning the saved deployment below for a clean-checkout demo;
rebuilding additionally requires materializing those exact input files.

```sh
make vertex-build RUN_ID=YOUR_NEW_BUILD_ID
make cloud-training-deploy CLOUD_TRAINING_ARGS='--build-receipt test/output/vertex/YOUR_NEW_BUILD_ID/build.json'
make cloud-training-run RUN_ID=YOUR_UNIQUE_RUN_ID CLOUD_TRAINING_ARGS='--deployment test/output/cloud-training/ibb-ms3-training-v2/deployment.json'
make cloud-training-verify RUN_ID=YOUR_UNIQUE_RUN_ID
```

To reproduce using the saved release, skip rebuilding and redeploying: use the
published deployment receipt with a **new run ID**. Its pinned image downloads
and verifies all private inputs automatically; no local training dataset is needed.
This requires team GCS/Workflows access plus the existing runtime identities.

The build and execution commands incur cloud charges. Deployment creates the three
jobs, grants the existing orchestrator a job-scoped executor role, and deploys the
workflow. It refuses existing job names; for a code release, choose new names in
the configuration. The build command can reuse byte-identical inputs with
`VERTEX_ARGS='--reuse-inputs PRIOR_BUILD_RECEIPT'`.

Verification returns nonzero while execution is incomplete. After success it
checks all three job executions, image/CPU identity, stage-to-stage input hashes,
the selected checkpoint, evaluation lineage, W&B history and downloaded model
artifact hashes. Evidence is written under `test/output/cloud-training/<run-id>/`.

## Saved release: exact demo commands

The saved deployment uses `ibb-ms3-training-v2` in `us-east1`. To inspect the
recorded run without paying for another training job:

```sh
make cloud-training-verify RUN_ID=ms3-cloudrun-20261110-r2
gcloud workflows executions describe b7bdab2e-6083-48d0-842b-12035e930486 \
  --workflow ibb-ms3-training-v2 --location us-east1 --project ac215-507917
```

To execute the same pinned release again (billable), choose an unused ID:

```sh
make cloud-training-run RUN_ID=ms3-ta-your-unique-id CLOUD_TRAINING_ARGS='--deployment docs/evidence/ms3-cloudrun-workflow-20261110/deployment.json'
make cloud-training-verify RUN_ID=ms3-ta-your-unique-id
```

Open the [W&B run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-cloudrun-20261110-r2)
(team sign-in required), the [recorded workflow graph](https://console.cloud.google.com/workflows/workflow/us-east1/ibb-ms3-training-v2/execution/b7bdab2e-6083-48d0-842b-12035e930486/summary?project=ac215-507917)
and the [dated evidence index](evidence/ms3-cloudrun-workflow-20261110/README.md).
Never click **Execute again** with the old ID: the duplicate fence intentionally
rejects it. To redeploy code, build a new digest and choose new job/workflow names.

## TA presentation sequence (about five minutes)

Use a previously completed run for the presentation. A fresh training execution
took about 18 minutes in the recorded one-CPU execution and should be launched
beforehand.

1. **Inputs (30 seconds).** Open the private bucket's MS3 inputs folder. Explain
   that the bundle freezes the original images, split membership and initial
   weights; its manifest lets a fresh machine detect changed or missing bytes.
2. **Automation (60 seconds).** In Google Cloud **Workflows**, open the training
   workflow and its completed execution. Walk through prepare, train and evaluate.
   Show the input run ID and successful execution status. Explain that this is the
   documented serverless equivalent, chosen because Vertex CPU quota was blocked.
3. **Real training (60 seconds).** In **Cloud Run → Jobs**, open the matching train
   execution. Show one CPU, 4 GiB, one task, zero retries and the logs. In W&B, show
   ten rounds of training loss/validation F1 and the saved layer4/head artifact.
4. **Evaluation and lineage (45 seconds).** Open the verification receipt and
   evaluation JSON. Show that the evaluated checkpoint and input hashes match the
   training run, and that model selection did not use the test split.
5. **Working inference (60 seconds).** Follow the authenticated example in
   [the prediction API guide](prediction_api.md#examples). Submit a front-screen
   photo, show the model version and prediction, then its request ID in Cloud
   Logging. Explain that training creates an experiment; deployment is a separate
   reviewed action, so the demo does not silently replace the approved model.

For the product portion, separately demonstrate the labelled simulated seller
Purchase/Decline/Conflict scenarios in [the trial guide](trial-v1.md). They exercise
the app/agent workflow, not a real marketplace seller conversation.

## Logs, recovery and boundaries

Use Logs Explorer in project `ac215-507917`:

```text
resource.type="cloud_run_job"
resource.labels.job_name="ibb-ms3-cpu1-v2-train"
```

Stage events include `stage.started`, `stage.completed` and `stage.failed`, with
the run ID, Workflows execution ID, Cloud Run execution name, image and input hashes.
Training emits one loss/validation line per round. If a task fails, its private
partial bundle is retained when possible. Platform termination/OOM can prevent that
last upload, so Cloud Logging remains the source for termination diagnostics.

Resolve the cause and explicitly start a new run ID; do not delete claims or retry
an unknown-outcome run blindly. Training outputs never write the serving pointer.
The recorded run passed cloud verification; workflow, W&B and hosted API
screenshots are saved in the evidence index. Direct TA invocation of the private prediction endpoint requires Cloud Run IAM
access; GitHub collaboration alone is insufficient. The [hosted course trial](cloud-release.md#teaching-staff-access)
provides a separate app-level path, with [hosted acceptance evidence](evidence/ms3-production-20261110/README.md).

References: [Cloud Run Jobs CPU limits](https://cloud.google.com/run/docs/configuring/jobs/cpu),
[Workflows job orchestration](https://cloud.google.com/workflows/docs/tutorials/execute-cloud-run-jobs).
