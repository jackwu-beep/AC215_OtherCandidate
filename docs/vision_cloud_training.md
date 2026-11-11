# Managed Vision training and evaluation

The [Cloud Build configuration](../config/cloudbuild.vision-training.yaml) is the Milestone 3 managed training and ML workflow. A single submission installs the checksum-pinned dataset and creates the grouped splits, trains a ResNet-18 classifier head with a frozen backbone on CPU, and evaluates the selected checkpoint on held-out images. Validation chooses the checkpoint and threshold. Training uses four CPU threads, which is sufficient for this small frozen-backbone workload.

The workflow reuses the locked Python and PyTorch environment from the pinned Artifact Registry image. The Cloud Build runner needs access to pull that image and write to the artifact bucket. The build exports logs, the checkpoint, the dataset and split receipts, training metrics and held-out metrics. The [successful run](evidence/ms3-cloud-training-20261110/) and the [W&B run](evidence/ms3-experiment-tracking-20261108/) record the same RGB head-training configuration. For W&B login, run settings and the tracked experiment command, see [experiment tracking](experiment_tracking.md).

## Run the workflow

From a checkout that contains the configuration, run these commands with access to the course GCP project. The archive limits the build input to committed training source, manifests and the dependency lock. Use a unique run ID for each invocation.

```sh
ibb_training_context="$(mktemp -d)"
ibb_training_revision="$(git rev-parse HEAD)"
ibb_training_run="ms3-cloud-$(date -u +%Y%m%d-%H%M%S)"

git archive "$ibb_training_revision" \
  scripts/vision.py scripts/vision_data.py services/vision/src services/vision/uv.lock \
  config/vision_v1.json data/manifests/vision_source_v1.json \
  data/manifests/vision_raw_v1.json data/manifests/vision_review_v1.json \
  data/manifests/vision_backbone_v1.json data/manifests/vision_split_v2.json \
  | tar -x -C "$ibb_training_context"

gcloud builds submit "$ibb_training_context" \
  --project=ac215-507917 --region=us-east1 \
  --config=config/cloudbuild.vision-training.yaml \
  --substitutions="_RUN_ID=$ibb_training_run,_SOURCE_REVISION=$ibb_training_revision"
```

For an exact repeat of the recorded run, set `ibb_training_revision` to `031b079de542b4c9b7cfdd5f7bfc8020ecdba14f` before creating the archive. Keep the pinned image and use a fresh run ID.

Open **Cloud Build → History** in `us-east1` to see the three stage results and logs. Use the run ID to find the files in Cloud Storage.

```sh
gcloud builds log BUILD_ID --project=ac215-507917 --region=us-east1
gcloud storage ls "gs://ac215-507917-artifacts/ms3-training/$ibb_training_run/"
```

The produced head checkpoint has its own run directory. Serving promotion is explicit and follows the [Vision deployment procedure](vision_deployment.md).
