# Class-weighted dataset comparison — November 8, 2026

The prepared imbalanced dataset was used for a real local fine-tuning experiment.
No additional intact-photo collection was added. The original-data control scored
higher on the existing 59-image validation set. The expanded model caught one
additional cracked screen and produced two additional false crack alarms.

| Training data | Training images | Validation accuracy | Validation macro F1 | Crack recall | False crack alarms / missed cracks |
|---|---:|---:|---:|---:|---:|
| Original, grayscale control | 274 | 98.31% (58/59) | 0.9820 | 97.30% (36/37) | 0 / 1 |
| Expanded, grayscale | 490 | 96.61% (57/59) | 0.9630 | 100% (37/37) | 2 / 0 |

Both selected checkpoints use threshold 0.5 and 100% validation coverage.
The predeclared macro-F1 comparison therefore prefers the original-data control.
This single-seed result on a small, previously used validation set does not establish
which model will perform better on independent seller photographs. Neither model
was tested on the held-out test set or deployed by this experiment. The existing
serving pointer and baseline checkpoint remain unchanged.

Subsequently, the original-data control was locked and evaluated once on the
existing 58-image test set: **96.55% accuracy (56/58), macro F1 0.9627, all 36
cracked screens detected, and two false alarms**. See the
[locked evaluation and error review](vision_expansion_evaluation.md). This is a
historical comparison, and the expanded-data model was not tested or deployed.

## Training protocol

- Both arms start from the same ImageNet ResNet-18 backbone and the same
  `resnet18-head-v2` classifier head.
- Only `layer4` convolution parameters and the 512→2 classifier head are trained.
  Earlier layers, BatchNorm affine parameters and BatchNorm running statistics
  remain frozen and are checked after training.
- Both use grayscale RGB exports, identical 224×224 letterbox/ImageNet
  normalization, seed 42, batch size 32, AdamW weight decay 0.0001, layer4 learning
  rate 0.00001 and head learning rate 0.0001. No extra training augmentation is added.
- Both receive **160 optimizer updates and 5,120 example presentations** using
  seeded shuffled cycles. Validation runs after every 16 updates. There are
  **10 validation rounds**, with no early stopping.
- W&B's `epoch` axis denotes these validation rounds, not complete dataset passes.
  The budgets correspond to approximately 18.69 passes over the original training
  data and 10.45 over the expanded data. Selected rounds are 4 and 9 respectively.
- Checkpoint selection uses validation argmax macro F1, preferring the earliest
  round on ties. Confidence thresholds are selected using validation only.
  Neither model receives test features during training or selection.

Class-weighted cross entropy uses `N / (2 × class_count)` computed from each
arm's **training labels only**, with `no_crack=0`, `crack=1`:

| Arm | Intact / cracked training counts | Intact / cracked loss weights |
|---|---:|---:|
| Original | 103 / 171 | 1.330097 / 0.801170 |
| Expanded | 121 / 369 | 2.024793 / 0.663957 |

The weights change the loss contribution; the dataset counts are preserved.
Actual counts and weights are recorded in each model's `training.json` and W&B
configuration. The real-backward unit check verifies that weighted loss is used,
both the head and layer4 change, and frozen layers and BatchNorm remain fixed.

## Runs and evidence

- [Original-data control in W&B](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-expansion-20261108-r1-original)
- [Expanded-data run in W&B](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-expansion-20261108-r1-expanded)
- [Comparison and per-class metrics](evidence/ms3-expansion-20261108-r1/comparison.json)
- [Predeclared protocol](evidence/ms3-expansion-20261108-r1/plan.json)
- [Original upload verification](evidence/ms3-expansion-20261108-r1/original-wandb-verification.json)
- [Expanded upload verification](evidence/ms3-expansion-20261108-r1/expanded-wandb-verification.json)

Each model artifact contains the selected classifier head **and** fine-tuned
layer4 weights, training history, actual configuration/split, dependency versions
and source-code hashes. Raw photographs and credentials are not uploaded.
Checkpoint round trips reproduce the saved model states. These experiment
checkpoints require the layer4 experiment loader and matching grayscale inference
preprocessing; they cannot be silently activated as frozen-backbone RGB models.

18 targeted training/tracking tests passed. Additional remote checks read back
both complete histories, the 160-update/5,120-example budgets, class counts and
weights, validation metrics, and the downloaded head/layer4 checkpoint checksums.

## Reproduction

With the pinned baseline assets and [prepared dataset](vision_dataset_expansion.md)
available locally, use the locked vision environment and a new run prefix:

```sh
WANDB_BASE_URL=https://api.forge.coreweave.com \
services/vision/.venv/bin/python scripts/compare_vision_expansion.py \
  --prefix ms3-expansion-your-new-run --mode online
```

The default workspace/project are
`yifanxu322-harvard-university/inspectbeforebuy-ms3`. W&B uses your locally saved
login; no API key belongs in source code or commands saved in Git. Use
`--mode offline` for local tracking records without uploading.

The runner verifies pinned data and holdout identities, creates separate
arm-specific manifests/configurations, refuses to overwrite an existing run,
and leaves the serving model unchanged. Model directories are
`artifacts/vision/ms3-expansion-20261108-r1-{original,expanded}/`.
