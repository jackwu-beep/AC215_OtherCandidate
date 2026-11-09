# Validation-only augmentation experiment — November 8, 2026

Mild augmentation did **not improve validation performance** in this one-seed
frozen-backbone trial. Both arms scored 58/59 correct (98.31% accuracy), macro F1
0.9820396, selected epoch 2 and confidence threshold 0.5. Both stopped after
epoch 5. The serving model remains `resnet18-head-v2`.

| Arm | Training rows per epoch | Validation macro F1 | W&B |
|---|---:|---:|---|
| Repeated-original control | 822 | 0.9820 | [Finished run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-aug-20261108-control) |
| Original + augmented views | 822 | 0.9820 | [Finished run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-aug-20261108-augmented) |

## Method

- Frozen ImageNet ResNet-18 and trainable 512-to-2 classifier, seed 42.
- The original grouped split and inference preprocessing were unchanged.
- Only the 274 training originals were augmented: two fixed, deterministic views
  each using horizontal flip with probability 0.5, brightness 0.85–1.15 and
  contrast 0.85–1.15. No crop or rotation removed screen edges.
- The control uses each original three times. Both arms have identical label
  order before shuffling, head initialization, optimizer settings, 822 feature
  rows per epoch, maximum ten epochs and patience three. This controls the
  increased optimizer-step budget that merely adding examples would introduce.
- Validation is unaugmented. The plan selects by validation macro F1, then
  coverage; a tie retains the control. Test features, predictions and metrics
  were not computed for either new model. Raw-image hashes are verified for the
  full frozen split as part of input-integrity validation.

This is a fixed augmented-view bank with a frozen backbone, not fresh augmentation
each epoch or backbone fine-tuning. A tie on 59 images and one seed does not prove
augmentation never helps or establish seller-photo generalization. No new test
accuracy is claimed, and neither new head was activated.

## Evidence and reproduction

- [Plan written before training](plan.json)
- [Comparison](comparison.json)
- [Control receipt](control-receipt.json), [augmented receipt](augmented-receipt.json)
- [Control remote verification](control-wandb-verification.json),
  [augmented remote verification](augmented-wandb-verification.json)

The W&B runs include epoch metrics, selected validation metrics, recipe,
source/config/split hashes and model artifacts. The remote verifier checks run
status, all five epoch records, absence of test metrics and the downloaded
classifier checksum. Receipts record a dirty checkout based on `9fd8bf7`; exact
executed source snapshots are included in the W&B artifacts. The comparison CLI
subsequently received an input-validation guard, without a change to training.

To repeat the validation-only comparison from the repository root with a new
prefix and an existing W&B login:

```sh
WANDB_BASE_URL=https://api.forge.coreweave.com \
UV_CACHE_DIR=.cache/uv uv run --project services/vision --locked --group tracking \
  python scripts/compare_vision_augmentation.py --prefix YOUR_NEW_PREFIX
```

The command never overwrites existing experiments. It saves the two model heads
under `artifacts/vision/YOUR_NEW_PREFIX-{control,augmented}/` and the local plan,
receipts and comparison under `test/output/vision-augmentation/YOUR_NEW_PREFIX/`.

Checks:

```sh
services/vision/.venv/bin/python -m unittest \
  services.vision.tests.test_augmentation \
  services.vision.tests.test_experiment_tracking \
  services.vision.tests.test_vision_model.TrainingTests -v
```
