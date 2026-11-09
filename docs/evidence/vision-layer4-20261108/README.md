# ResNet-18 layer4 fine-tuning — November 8, 2026

One local, validation-only fine-tuning trial improved from the original baseline's
58/59 validation predictions to **59/59 correct**, macro F1 **1.0000**. The selected
checkpoint is epoch **3**, with confidence threshold **0.5**. Six epochs executed
before the patience-three rule stopped training. This is a one-image validation
gain on a small, already-used validation set. A separate locked-checkpoint test
evaluation followed selection, as recorded below. Real seller-photo performance
still needs an independently reviewed dataset.

| Model | Validation accuracy | Macro F1 | Coverage | Threshold |
|---|---:|---:|---:|---:|
| Original serving baseline | 98.31% | 0.9820 | 100% | 0.5 |
| Matched head-only continuation | 94.92% | 0.9693 | 94.92% | 0.6 |
| layer4 + head fine-tuning | **100%** | **1.0000** | **100%** | 0.5 |

These are validation metrics at the validation-selected confidence threshold.
The head-only control abstained on three images; abstentions count as errors.
The original baseline remains active. Both training runs excluded test evaluation;
the candidate received one separate test evaluation only after epoch 3 was fixed.

## Locked-checkpoint test result

| Model | Test accuracy | Macro F1 | Confusion matrix (`no_crack`, `crack`) |
|---|---:|---:|---|
| Original baseline | 91.38% (53/58) | 0.9034 | `[[17,5],[0,36]]` |
| Fine-tuned epoch 3 | **93.10% (54/58)** | **0.9237** | `[[18,4],[0,36]]` |

The candidate detected all 36 cracked images and correctly classified 18/22
intact images. False crack warnings dropped from five to four. This gain is one
test image; one seed and 58 previously reported public test images do not establish
a statistically reliable improvement or real-market generalization.

The [selection lock](locked-test-evaluation-plan.json) was saved before test
inference and records exact head/block hashes, epoch 3 and threshold 0.5. No
weights, threshold or checkpoint selection changed after this test result.
[The report](locked-test-evaluation.json) and
[remote verification](locked-test-evaluation-wandb-verification.json) are separate
from training evidence. The [W&B evaluation run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-layer4-20261108-evaluation)
records the consumed model artifact and final test metrics; the training run
continues to show validation-only selection.

## Experiment design

Both arms started from the same hash-verified `resnet18-head-v2` head and the
same ImageNet ResNet-18 weights. They used 274 original training images, 59
unaugmented validation images, seed 42, batch size 32, AdamW with weight decay
0.0001, at most ten epochs and patience three. No augmentation was used, to
isolate the effect of unfreezing. The earlier augmentation trial is recorded
[separately](../vision-augmentation-20261108/).

- **Control:** all backbone weights fixed, classifier learning rate `1e-4`.
- **Candidate:** only layer4 convolution weights and the classifier trained;
  layer4 learning rate `1e-5`, classifier learning rate `1e-4`.
- Earlier layers and every BatchNorm affine parameter and running statistic
  stayed fixed. Integrity hashes and exact tensor comparisons checked this.
- 8,388,608 backbone parameters and 1,026 head parameters were trainable in the
  candidate. The large last block makes this a meaningful increase in capacity.
- Frozen outputs through layer3 were cached. layer4 forward/backward computation
  was repeated at every training step; final backbone features were not cached.
- Checkpoints were selected by validation macro F1, earliest epoch on ties;
  confidence threshold selection reused the existing validation-only objective.
- The plan compared candidate/control by macro F1, then coverage, retaining the
  control on ties. The original serving baseline is also reported above.

Input-integrity checks hash the complete frozen split, including test files;
no test features, predictions or metrics entered this experiment.

The subsequent test-evaluation stage performs forward inference only after the
selected checkpoint is fixed; it does not feed results back into either trainer.

## Artifacts and integrity

- [Plan written before training](plan.json)
- [Comparison](comparison.json)
- [Control receipt](control-receipt.json), [layer4 receipt](layer4-receipt.json)
- [Control W&B run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-layer4-20261108-control)
- [Layer4 W&B run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-layer4-20261108-layer4)
- [Control remote verification](control-wandb-verification.json),
  [layer4 remote verification](layer4-wandb-verification.json)

The fine-tuned model saves **both** `classifier_head.pt` and `layer4.pt` (about
33.6 MB), plus manifests, training/validation reports and environment/source
provenance. Both weight files are included in its W&B `vision-model` artifact.
The remote verifier downloads and hash-checks both files.

The updated block is ignored by Git's weight-file rule; retrieve it from the
W&B model artifact alongside its manifest/head when restoring on another machine.
The local experiment folder is `artifacts/vision/ms3-layer4-20261108-layer4/`.
Receipts record a dirty checkout based on `9fd8bf7`; W&B contains the exact
executed source snapshots and hashes.

`load_experiment` in
`services/vision/src/inspectbeforebuy_vision/finetuning.py` checks both weight
hashes, loads the original frozen backbone and applies the updated layer4 before
loading the head. The full reloaded model state matched the selected model
exactly. The ordinary serving loader rejects this experimental checkpoint to
prevent accidentally combining the new head with the old layer4. Production
activation requires a separate reviewed serving/deployment change.

## Reproduce locally

With the raw data/backbone already installed and W&B authenticated:

```sh
WANDB_BASE_URL=https://api.forge.coreweave.com \
UV_CACHE_DIR=.cache/uv uv run --project services/vision --locked --group tracking \
  python scripts/compare_vision_finetuning.py --prefix YOUR_NEW_PREFIX
```

Use a new prefix; experiments are never overwritten. The command records the plan
before training and saves a comparison under
`test/output/vision-finetuning/YOUR_NEW_PREFIX/`.

Verify an uploaded arm with its receipt:

```sh
services/vision/.venv/bin/python scripts/check_wandb_run.py \
  --receipt test/output/experiment-tracking/reports/YOUR_NEW_PREFIX-layer4.json \
  --output test/output/YOUR_NEW_PREFIX-layer4-verification.json
```

Twenty-seven targeted checks passed, including actual layer4 backpropagation,
unchanged trunk/BatchNorm state, matched control behavior, checkpoint round-trip,
corruption rejection, serving-loader rejection and W&B integrity gates:

```sh
services/vision/.venv/bin/python -m unittest \
  services.vision.tests.test_finetuning \
  services.vision.tests.test_experiment_tracking \
  services.vision.tests.test_augmentation \
  services.vision.tests.test_vision_model.TrainingTests -v
```

The one final evaluation is reproducible with
`scripts/evaluate_vision_finetuning.py --model-run MODEL_RUN --evaluation-run NEW_EVALUATION_ID --output NEW_REPORT_PATH`.
Keep this separate from training and do not use repeated test results for tuning.
Add `--verify-only` with an existing evaluation ID/report to check the remote
metrics and report artifact without running inference again.
