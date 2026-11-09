# Locked grayscale model evaluation — November 8, 2026

The validation-selected **original-data control**,
`ms3-expansion-20261108-r1-original`, achieved **56/58 correct predictions** on
the existing historical test set. Its macro F1 is **0.9627**. The current serving
baseline previously achieved 53/58 and macro F1 0.9034 on the same sample IDs.

| Model | Accuracy | Macro F1 | Crack recall | False crack alarms | Missed cracks |
|---|---:|---:|---:|---:|---:|
| Current serving baseline: frozen ResNet-18, RGB | 91.38% (53/58) | 0.9034 | 100% (36/36) | 5 | 0 |
| Selected original-data control: layer4 fine-tuning, class weighting, grayscale | 96.55% (56/58) | 0.9627 | 100% (36/36) | 2 | 0 |

The selected model's confusion matrix, with rows = actual and columns = predicted,
in order `[no_crack, crack]`, is `[[20, 2], [0, 36]]`. Threshold 0.5 gives 100%
coverage, so gated and ungated metrics are identical.

This result belongs to the model trained on **274 original training images**.
The 490-image expanded-data model was not selected and was not evaluated on test.
The earlier [controlled comparison](vision_expansion_training.md) did not show an
expanded-data validation macro-F1 benefit. The historical comparison also changes
fine-tuning, weighting and color preprocessing relative to the serving baseline;
it does not isolate the contribution of each change.

The same 58 test images have been used in earlier experiments. They are not a
new independent seller-photo benchmark, and the difference is only three net
additional correct predictions. The serving model was unchanged during evaluation.
The selected checkpoint was subsequently [packaged and activated locally](vision_serving_release.md),
with its original experiment and evaluation records preserved.

## Validation error review

Both saved checkpoints were reloaded with their fine-tuned layer4 weights and
classifier heads. Their validation predictions exactly reproduce the recorded
59-image metrics. The union contains three error images:

| Sample ID | Frozen label | Observation | Control / expanded prediction |
|---|---|---|---|
| `00d8e504e5e8734d` | no_crack | Apparently intact front screen with detailed floral wallpaper | no_crack / crack |
| `3228edf1d011f73f` | crack | White Samsung handset with cracking concentrated near the top edge | no_crack / crack |
| `cf593102eb87aa54` | no_crack | Apparently intact front screen with a textured wallpaper and strong light/dark boundaries | no_crack / crack |

Display texture and small damage regions after resizing are possible explanations,
not established causal findings. The expanded model's correct prediction on the
damaged white handset has a softmax score of only 0.502. Scores are uncalibrated.
No labels, threshold or checkpoint were changed after this review.

The two test false alarms show a reflective screen in a photo containing stacked
phones and a screen displaying a detailed wallpaper. Their frozen labels remain
unchanged. This small review does not establish the physical condition of each
device or justify tuning against these test outcomes.

## Selection and input checks

The evaluator selected the existing comparison winner using validation macro F1
and coverage, with the predeclared tie rule. It wrote
`locked-test-selection.json` **before test inference**, locking:

- Original-data checkpoint, validation round 4, threshold 0.5.
- Classifier head and layer4 file checksums, model manifest, training report,
  training receipt, configuration and split checksums.
- The original 58 test IDs, labels and source-image checksums.
- The serving pointer, serving head and historical baseline report.

Test images come from the exact grayscale RGB exports used by training, followed
by the same 224×224 letterbox and ImageNet normalization. A color file cannot
silently replace the declared grayscale input. Label order is explicit:
`no_crack=0`, `crack=1`. Evaluation loads both saved model components and verifies
the reconstructed backbone state. Input and model checksums are checked again
after inference. The evaluator does not train, select a threshold or activate a model.

## Evidence and W&B

- [Locked selection](evidence/ms3-expansion-20261108-r1/locked-test-selection.json)
- [Full test report](evidence/ms3-expansion-20261108-r1/locked-test-evaluation.json)
- [Validation error records](evidence/ms3-expansion-20261108-r1/validation-error-review.json)
- [Visual observations](evidence/ms3-expansion-20261108-r1/validation-error-observations.json)
- [W&B evaluation run](https://forge.coreweave.com/wandb/yifanxu322-harvard-university/inspectbeforebuy-ms3/runs/ms3-expansion-20261108-r1-test)
- [Remote report verification](evidence/ms3-expansion-20261108-r1/locked-test-wandb-verification.json)

Local contact sheets are at
`test/output/vision-expansion-evaluation/{validation-errors,test-errors}.jpg`.
Full per-image predictions are stored in that same ignored local directory.
W&B receives JSON reports, selection provenance and evaluator source code,
linked to the original model artifact; raw photographs and credentials are excluded.

Nine new guard tests passed, covering validation-only selection, locked thresholds,
checkpoint corruption, changed test identities/labels, grayscale enforcement,
explicit class indices, abstentions and refusal to repeat a completed test.
Validation was reproduced on both real models before one test evaluation of the
selected checkpoint.

## Commands

```sh
services/vision/.venv/bin/python scripts/evaluate_vision_expansion.py review
services/vision/.venv/bin/python scripts/evaluate_vision_expansion.py evaluate
WANDB_BASE_URL=https://api.forge.coreweave.com \
  services/vision/.venv/bin/python scripts/evaluate_vision_expansion.py upload
WANDB_BASE_URL=https://api.forge.coreweave.com \
  services/vision/.venv/bin/python scripts/evaluate_vision_expansion.py verify
```

The completed `evaluate` command refuses to rerun or overwrite its result.
`upload` and `verify` read the saved report and never rerun inference. A failed
upload can therefore be retried without reopening model selection or repeating
the test. Existing training-run receipts remain historical validation-only records;
the new test result is logged as a separate evaluation run.
