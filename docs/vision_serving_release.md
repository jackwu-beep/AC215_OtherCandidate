# Vision layer4 serving release

The selected model is **`resnet18-layer4-gray-v1`**, packaged from the
validation-selected `ms3-expansion-20261108-r1-original` experiment. It loads the
ImageNet ResNet-18, replaces `layer4` with its saved fine-tuned weights, then loads
the saved two-class head. All parameters and batch-normalization statistics are
frozen during inference. The repository default and goal API configuration select
`resnet18-layer4-gray-v1`. The previous `resnet18-head-v2` bundle is retained for
rollback. The original experiment receipts below predate the production promotion.
Changing the repository pointer alone does not deploy Cloud Run.

## Production promotion

The goal deployment pins the new model identity in
`config/goals.vision.example.json` and calls the `layer4-gray-v1` revision tag on
`ibb-vision`. Its IAM audience remains the canonical service URL. Deploy that
tagged Vision revision without production traffic, verify readiness and predictions,
then release the API/UI configuration through `milestone3` and `main`. Finally,
promote the verified Vision revision to the service's default traffic. This order
keeps the old API on its old model until the new API can call the new revision.

For rollback, restore the previous default Vision revision before restoring API
traffic to a release pinned to `resnet18-head-v2`. Keep the new revision tag while
any API revision still uses it. Deployment receipts and hosted acceptance determine
which revision is actually serving; the historical receipts below are not live state.

This model used **274 original training images**. The expanded-data model was
not selected. Its [locked historical test result](vision_expansion_evaluation.md)
is **96.55% accuracy (56/58), macro F1 0.9627**, versus the previous RGB baseline's
91.38% and 0.9034. All 36 cracks were detected, with two false crack alarms. These
previously used test images are not an independent seller-photo benchmark.

## Runtime and files

| Purpose | Folder and file |
|---|---|
| Active pointer, changed only by explicit activation | `artifacts/vision/current.json` |
| Serving bundle | `artifacts/vision/resnet18-layer4-gray-v1/{manifest.json,classifier_head.pt,layer4.pt}` |
| Configuration | `config/resnet18-layer4-gray-v1.json` |
| Previous model for rollback | `artifacts/vision/resnet18-head-v2/` |
| Shared preprocessing | `services/vision/src/inspectbeforebuy_vision/preprocessing.py` |
| Verified state loading | `services/vision/src/inspectbeforebuy_vision/model.py` |
| Approved backend identities | `services/api/src/inspectbeforebuy_api/vision_evidence.py` |
| Inspection provenance and cache handling | `services/api/src/inspectbeforebuy_api/inspections.py` |
| Packaging and regression replay | `scripts/prepare_vision_release.py` |

## Shared weight files and paths

These files are included in Git and arrive when this branch is pulled:

| Component | Exact path from the repository root |
|---|---|
| Fine-tuned ResNet-18 layer4 | [artifacts/vision/resnet18-layer4-gray-v1/layer4.pt](../artifacts/vision/resnet18-layer4-gray-v1/layer4.pt) |
| Trained classifier head | [artifacts/vision/resnet18-layer4-gray-v1/classifier_head.pt](../artifacts/vision/resnet18-layer4-gray-v1/classifier_head.pt) |
| Serving manifest and checksums | [artifacts/vision/resnet18-layer4-gray-v1/manifest.json](../artifacts/vision/resnet18-layer4-gray-v1/manifest.json) |

The [GitHub file permalink for layer4.pt](https://github.com/jackwu-beep/AC215_OtherCandidate/blob/82dcf86442d6b69d5649365c697ec4752019426c/artifacts/vision/resnet18-layer4-gray-v1/layer4.pt)
points to the verified 33,603,557-byte file. Its SHA-256 is
`64243ac73f313ba8f484729bd99d5a637a4c11c64f55f8cf068cf5334d821764`.
The GitHub file page offers **Download raw file**. Keep all components in the
paths above; use the installation and candidate-verification commands below.

Photos are EXIF-corrected and converted to grayscale RGB **before** the existing
224×224 letterbox and ImageNet normalization. Colored padding is applied after
conversion, matching training. The version is `gray-letterbox-imagenet-v1`; the
RGB baseline retains its transform. Loading checks the head, layer4, base-weight
file and reconstructed backbone state. Missing/corrupt weights fail readiness.

HTTP formats are unchanged. `backbone_sha256` identifies the **base** ImageNet
file; the manifest additionally pins `layer4_sha256` and `backbone_state_sha256`.
`model_version` identifies the full release. The API accepts both exact approved
old/new identities and rejects mixed metadata. An explicit
`IBB_GOAL_VISION_MANIFEST_JSON` remains strict. Goal capabilities list approved
versions; the prediction identifies the actual model used.

Explicit photo inspections call the live model again instead of reusing cached
front-screen predictions. Findings record the returned version. Historical
evidence retains its original provenance. The 0.9 workflow floor, provisional
image scope and human-review rules remain in place.

## Checks and local preview

- All 58 raw photos reproduce the evaluated grayscale tensors exactly.
- Batch probabilities match saved predictions exactly. Single-image float32
  inference differs by at most 0.000001222; all decisions match. This replay does
  not select weights/thresholds or repeat model evaluation.
- 57 source photos fit the 5 MiB HTTP limit. The larger photo is covered by direct
  regression inference and oversized-input abstention.
- Tests cover actual weight reconstruction, frozen inference, corruption,
  experimental-checkpoint rejection, color handling, activation and rollback.
- Live API and Streamlit upload/back-view checks passed.
- Two existing battery OCR workflow tests fail because this Mac lacks the native
  `tesseract` executable. The vision upload path does not use OCR.

See [parity](evidence/ms3-expansion-20261108-r1/serving-parity.json),
[activation](evidence/ms3-expansion-20261108-r1/serving-activation.json), and
[acceptance checks](evidence/ms3-expansion-20261108-r1/serving-checks.json).
Detailed local logs/reports are under `test/output/vision-serving*` and
`test/output/vision-{http,ui}.json`.

Open **http://127.0.0.1:8501** and choose **Add listing → Demo → Screen crack model
preview**. API/Vision use ports 8000/8002. This verification session uses an
isolated `test/output/vision-serving-runtime/` workspace; your saved tracking
database is separate. No agent worker is started.

## Reproduce and roll back

With the existing experiment/data files installed:

```sh
services/vision/.venv/bin/python scripts/prepare_vision_release.py prepare
services/vision/.venv/bin/python scripts/prepare_vision_release.py verify
services/vision/.venv/bin/python scripts/vision.py activate --run-id resnet18-layer4-gray-v1
```

Preparation refuses to overwrite a release. Activation changes the local pointer;
restart Vision afterward. Compose activation also supports this model after
rebuilding Vision and API. To roll back, activate `--run-id resnet18-head-v2` and
restart Vision. The previous pointer is saved in
`docs/evidence/ms3-expansion-20261108-r1/serving-previous-pointer.json`.

Original experiment manifests, weights and evaluation reports remain unchanged.
Their `active_model_unchanged` flags describe evaluation time; the later activation
receipt separately records this intentional pointer change.

The selected serving `layer4.pt` (about 32 MiB) and classifier head are tracked in
Git, so teammates can install this model without W&B access. Other experimental
layer4 checkpoints remain ignored. Both selected components were also uploaded
and checksum-verified in the [W&B model artifact](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-expansion-20261108-r1-original),
`yifanxu322-harvard-university/inspectbeforebuy-ms3/ms3-expansion-20261108-r1-original:v0`.
Restore the head and layer4 together and verify their manifest hashes on another
machine. Deployment staging includes and checks layer4. The original November 9
preparation did not deploy Cloud Run; its receipts describe that earlier local run.

## Teammate installation after pulling this branch

Pull/check out this branch so the serving manifest, classifier head and `layer4.pt`
are installed together. At the repository root, install the runtime, download the
pinned public ImageNet base weights if missing, and verify the complete model:

```sh
uv sync --project services/vision --locked
services/vision/.venv/bin/python scripts/vision.py models
PYTHONPATH=services/vision/src services/vision/.venv/bin/python -c \
  'from pathlib import Path; from inspectbeforebuy_vision.model import Predictor; root=Path.cwd(); print(Predictor(root, root / "artifacts/vision/resnet18-layer4-gray-v1").manifest["model_version"])'
```

The final command verifies all three weight files and the reconstructed backbone.
It should print `resnet18-layer4-gray-v1`, without changing the default model.
To activate the candidate, run
`services/vision/.venv/bin/python scripts/vision.py activate --run-id resnet18-layer4-gray-v1`,
then rebuild/restart Vision and API. Cloud promotion is a separate deployment.
A W&B account is not needed for this installation.

If the Git-tracked weights need restoring from the matching W&B artifact instead,
use your own W&B login with project access:

```sh
uv sync --project services/vision --locked --group tracking
WANDB_BASE_URL=https://api.forge.coreweave.com services/vision/.venv/bin/wandb login
WANDB_BASE_URL=https://api.forge.coreweave.com services/vision/.venv/bin/wandb artifact get \
  --type vision-model --root .cache/vision-selected-weights \
  yifanxu322-harvard-university/inspectbeforebuy-ms3/ms3-expansion-20261108-r1-original:v0
cp .cache/vision-selected-weights/model/layer4.pt artifacts/vision/resnet18-layer4-gray-v1/layer4.pt
cp .cache/vision-selected-weights/model/classifier_head.pt artifacts/vision/resnet18-layer4-gray-v1/classifier_head.pt
services/vision/.venv/bin/python scripts/vision.py models
PYTHONPATH=services/vision/src services/vision/.venv/bin/python -c \
  'from pathlib import Path; from inspectbeforebuy_vision.model import Predictor; root=Path.cwd(); print(Predictor(root, root / "artifacts/vision/resnet18-layer4-gray-v1").manifest["model_version"])'
```

Keep the **serving** manifest committed on this branch; do not replace it with the
experimental manifest from W&B. The final command performs the same complete model
integrity check as the Git installation above.

This installs inference weights. Reproducing training additionally requires the
[reviewed data sources and preparation steps](vision_dataset_expansion.md).
Do not commit raw photos, downloaded datasets, local credentials or virtual environments.
