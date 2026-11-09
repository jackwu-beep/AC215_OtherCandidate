# Screen crack vision baseline

**Default serving:** the verified RGB `resnet18-head-v2` baseline remains active.
The optional [layer4 candidate](vision_serving_release.md) uses grayscale
preprocessing, with historical test accuracy 96.55% and macro F1 0.9627. It requires
the complete weights and explicit promotion. The sections below document the RGB baseline.

The implemented baseline predicts `crack`, `no_crack`, or `abstain` for a supplied **front-screen image**. It uses real trained weights. Open http://localhost:8501, choose **Add listing → Demo**, and expand **Screen crack model preview**, upload a JPEG/PNG, select its view, and click **Run screen crack model**. A listing is not needed.

The MS2 checkpoint is `artifacts/vision/resnet18-head-v2/classifier_head.pt` (about 6 KiB). Its fixed ImageNet ResNet-18 backbone is separately cached in `data/cache/vision/resnet18-f37072fd.pth`. Both are hash-checked at load time. This workflow needs no RAG corpus or API key. The existing Compose API still has a RAG startup dependency; the Vision CLI and training jobs run independently with `--no-deps`.

This is **head-only training with a frozen backbone**: the new classifier learned the crack labels, while the pretrained convolutional layers and batch-normalization statistics were unchanged. There was no backbone fine-tuning. See [MS2 report](InspectBeforeBuy_MS2.md#deliverables-and-submission-status) for the current implementation and submission checks.

## Images to try in the app

Use JPEG/PNG photos of one phone's front screen, with the full screen visible and enough resolution to inspect cracks. Uploads must be at most 5 MiB and at most 20 million pixels, with both dimensions at least 64 pixels. Select `front_screen` for these photos.

Two real images from the frozen test partition are already installed:

| Example | Repository-relative path | Current baseline result |
|---|---|---|
| Cracked screen | `data/raw/screen_crack_v1/project_data/train/cracked/Datacluster Labs Phone Dataset (61).jpg` | `crack`, uncalibrated score about 0.958 |
| Intact screen | `data/raw/screen_crack_v1/project_data/train/not_cracked/images (87).jpeg` | `no_crack`, uncalibrated score about 0.996 |

These files are in the publisher's `train` directory but in **our frozen test partition**. The folder name does not determine our split; `vision_split_v2.json` does. Trying these two examples demonstrates wiring, not an independent quality evaluation. To inspect failures, open `test/output/vision/resnet18-head-v2/errors.jpg` and use the original paths in `errors.json` to upload any of the five false positives.

To test abstention, upload `data/raw/screen_crack_v1/project_data/test/not_cracked/download (14).jpeg` and select **back**. It should return `abstain` because the caller declared a back view. The service does not automatically recognize the view; labelling that photo `front_screen` asks the screen classifier to process an unsuitable image. A solid-color JPEG/PNG also exercises blank-image abstention. Settings screenshots, unrelated scenes, collages and device backs are outside the classifier's task.

You can also upload your own single-phone front-screen photos to explore generalization. Their predictions are exploratory; they do not inherit the dataset's reported accuracy. `test/fixtures/golden_v1/` images are staged pipeline fixtures, not a suitable real-photo quality benchmark.

## Prepare, train, evaluate

Use [setup](setup.md) for complete startup and the
[Vision service README](../services/vision/README.md) for component build/test
commands. `make run` installs inference assets; training also requires raw data:

```sh
make data-install
make data-audit
make vision-prepare
make train VISION_ARGS='--run-id resnet18-head-my-run'
make evaluate VISION_ARGS='--run-id resnet18-head-my-run'
```

Use a fresh run ID; existing experiments, including the delivered v2 baseline,
are never overwritten. Training verifies review/split inputs, extracts only
train/validation features and trains the head. Evaluation reads the frozen test
partition without changing weights or thresholds and saves error/prediction
artifacts under `test/output/vision/<model-version>/`.

Training leaves `artifacts/vision/current.json` unchanged. Explicit activation
checks the API image's approved provenance pin, configuration, split and weight
hashes before changing the pointer, recreating Vision and checking a prediction.
A new checkpoint requires reviewing/versioning API's `EXPECTED_MODEL` pin and
rebuilding API first. Rollback is `make vision-activate MODEL_ID=resnet18-head-v2`
with matching API/configuration/split assets restored when necessary. The
[recovery runbook](data_versioning.md#model-regression-and-rollback) owns the full
activation procedure. Never select runs using test scores; changed data/config
requires a separately frozen experiment version.

## Measured architecture comparison (October 19)

`make vision-compare` runs a separately recorded, frozen ImageNet MobileNetV3-Small feature extractor with a 576-to-2 linear head. It uses the same 274/59/58 group split, RGB letterboxing, seed 42, AdamW settings, maximum ten epochs, patience three, and validation-only checkpoint/threshold selection. MobileNet selected epoch 3 and threshold 0.5. Its backbone and batch-normalization state remained frozen. This command refuses to overwrite the saved comparison and never changes the runtime model.

| Metric | ResNet-18 | MobileNetV3-Small |
|---|---:|---:|
| Validation macro F1 | **0.9820** | 0.9439 |
| Test accuracy | 91.38% | **94.83%** |
| Test macro F1 | 0.9034 | **0.9434** |
| Test confusion matrix (`no_crack`, `crack`) | `[[17,5],[0,36]]` | `[[19,3],[0,36]]` |
| Frozen feature parameters | 11,176,512 | 927,008 |
| Trainable head parameters | 1,026 | 1,154 |
| Downloaded ImageNet weight file | 46,830,571 bytes | 10,306,551 bytes |
| Head checkpoint | 6,053 bytes | 6,565 bytes |
| Median CPU preprocessing + inference | 21.10 ms | 17.23 ms |
| CPU p95 | 22.07 ms | 17.77 ms |

Latency used batch one, four CPU threads, ten warmups and fifty measured repetitions in the same Linux ARM64 container; it excludes decoding/file I/O and HTTP. Downloaded weight sizes include the original ImageNet classifier, which the feature extractor does not use.

ResNet-18 remains the serving baseline because the predeclared comparison prioritizes **validation macro F1**, followed by validation coverage and then latency. MobileNet's better test score is reported honestly but does not override the validation decision. MobileNet is attractive for a later resource-constrained deployment; this one-seed, small-dataset comparison does not establish universal architecture superiority. The train-majority reference remains 62.07% test accuracy and 0.3830 macro F1. No additional architectures are claimed as tested.

Full reports and hashes: [comparison](../artifacts/vision/comparison-v1/comparison.json), [MobileNet training](../artifacts/vision/mobilenetv3-small-head-v1/training.json), [manifest](../artifacts/vision/mobilenetv3-small-head-v1/manifest.json). Data/model recovery is documented in [data versioning](data_versioning.md).

For source changes during development:

```sh
make vision-check
docker compose build vision              # Add api/app when changing those services.
docker compose up -d --no-deps --no-build --wait vision api app
make vision-smoke
```

`make native-run` now also launches Vision on local port 8002. It requires all four locked service environments (`uv sync --project services/<service> --frozen --python 3.11`), prepared RAG assets and free local ports. Docker is the verified path for this baseline.

## Data and review

The source archive and raw-image inventory are pinned by `data/manifests/vision_source_v1.json` and `vision_raw_v1.json`. `vision_review_v1.json` records an inclusion/exclusion decision for all 520 images, keyed by sample ID and original hash. This is an assistant thumbnail review retaining publisher labels, not expert-adjudicated ground truth. Back/side views, insufficient screen views, obvious multiple devices/views, and uncertain screen labels were excluded.

Grouping unions file SHA-256, decoded-pixel SHA-256, and the audit's perceptual candidate clusters before exclusions. Generic publisher filenames (`download.jpeg`, `images.jpeg`, etc.) are not identities. Groups containing conflicting labels are quarantined; exact decoded-pixel duplicates retain one deterministic representative. The original publisher train/valid/test folders are ignored. All known members of a candidate group stay in one partition.

Final inventory:

| Partition | Crack | No crack | Total |
|---|---:|---:|---:|
| Train | 171 | 103 | 274 |
| Validation | 37 | 22 | 59 |
| Test | 36 | 22 | 58 |
| Total | 244 | 147 | 391 |

113 images were excluded, including the mixed-label candidate group; 16 retained candidates were exact pixel duplicates. The split is approximately 70/15/15. Validation and test contain at least ten candidate groups per class. Group, file-hash and pixel-hash intersections across partitions are zero. `vision_split_v2.json` preserves each image's split, group, label, original publisher split and hashes, plus excluded and deduplicated records.

A draft run incorrectly merged generic filenames; it was invalidated when that data-preparation bug was found. The corrected model and split use version 2. The invalid draft is only in ignored local test output and is not the baseline. The data correction was based on filename collisions, not its test score.

Candidate groups are **not verified device IDs**. Perceptual hashes can miss related photos, transformations or prior publisher augmentation. Unknown original-device and preaugmentation identities prevent a complete leakage guarantee. The retained data mixes phone models, stock/renders and real damaged-phone photos; label/domain shortcuts remain a serious limitation. An independent, manually reviewed seller-photo test set is the next quality evaluation. Review the full-size images before using this as authoritative annotation.

## Training and preprocessing

`config/vision_v1.json` freezes the settings; the config schema is v1, while the delivered model/split are v2. `preprocessing.py` supplies the same transform for feature extraction and inference: EXIF-aware RGB conversion, bilinear aspect-preserving resize, centred padding to 224x224, then ImageNet mean/std normalization. There is no centre crop, random crop or training augmentation. Verified training originals may be up to 20 MiB; HTTP uploads are limited to 5 MiB. Both enforce a 20-million-pixel limit and dimensions of at least 64 pixels.

ResNet-18 uses torchvision `IMAGENET1K_V1`; all backbone parameters are frozen and the whole backbone stays in evaluation mode, including batch normalization. Feature extraction verifies that its state does not change. Training caches features in memory, then trains a 512-to-2 linear head using seed 42, batch size 32, AdamW, learning rate 0.001, weight decay 0.0001, up to ten epochs, patience three. The head's initial and selected parameter hashes differ. Epoch 7 was selected by validation macro F1.

A second run on the same locked CPU environment reproduced the complete training history and byte-identical head checkpoint (SHA-256 `b9e00f90b8463f49a9a4a932bd2fccae213ab595c07a35669998e9cd29bc9cd7`). `reproduction.json` records that check. The model manifest records source-file hashes, dependency versions, Git revision/dirty state, configuration and split hashes. Bitwise equivalence across different hardware or library versions is not assumed.

The confidence threshold is selected from 0.5/0.6/0.7/0.8/0.9 using validation macro F1 with abstentions counted as false negatives; ties prefer coverage. The selected threshold is **0.5**, so this run does not reject nonblank front-screen images by confidence. A higher threshold must be selected using validation data in a new experiment, not chosen from the five test errors. Softmax scores are uncalibrated and must not be described as probabilities that a phone is safe to buy. The service relies on the caller's view label; it does not automatically detect backs, stock photos, unrelated scenes or wrong devices.

## Held-out result

| Metric | Model | Train-majority baseline |
|---|---:|---:|
| Accuracy | 91.38% | 62.07% |
| Macro F1 | 0.9034 | 0.3830 |

| Class | Precision | Recall | F1 | Test images |
|---|---:|---:|---:|---:|
| No crack | 1.0000 | 0.7727 | 0.8718 | 22 |
| Crack | 0.8780 | 1.0000 | 0.9351 | 36 |

Confusion matrix (rows actual, columns predicted; order `no_crack`, `crack`):

```text
             no_crack  crack
no_crack        17       5
crack            0      36
```

All five errors are no-crack publisher labels predicted as crack. Several show dark screens, reflections or oblique views. The gallery preserves all five; it is diagnostic material, not a reason to tune on the test set. Test coverage at the validation-selected threshold is 100%, so abstention-aware metrics equal ordinary metrics. These 58 images are small and biased; this result establishes a working dataset baseline, not validated performance on iPhone listings or real seller evidence.

## Files and boundaries

| Purpose | Location |
|---|---|
| One-off commands | `scripts/vision.py`, Make targets |
| Frozen review / split | `data/manifests/vision_review_v1.json`, `vision_split_v2.json` |
| Backbone checksum / download source | `data/manifests/vision_backbone_v1.json` |
| Shared preprocessing | `services/vision/src/inspectbeforebuy_vision/preprocessing.py` |
| Group split and verification | `services/vision/src/inspectbeforebuy_vision/preparation.py` |
| Training / evaluation | `services/vision/src/inspectbeforebuy_vision/training.py` |
| Asset loading / inference | `services/vision/src/inspectbeforebuy_vision/model.py` |
| HTTP prediction / readiness | `services/vision/src/inspectbeforebuy_vision/main.py` |
| Head, metadata, epoch history, results | `artifacts/vision/resnet18-head-v2/` |
| Local confusion matrix / all five errors | `test/output/vision/resnet18-head-v2/` |
| Live HTTP and UI reports | `test/output/vision-http.json`, `vision-ui.json` |

Vision accepts `{data_base64, image_id?, view_type?}` on `POST /predict`; the API forwards the same body through `POST /vision/predict`. Its typed response preserves the image hash, image scope, model/dataset/preprocessing versions, head/backbone hashes, validation threshold and `execution_mode: live`. Missing or corrupt model assets return 503. Invalid base64/view labels return 422. Unsupported views, undecodable/blank images and low confidence return `abstain` with a reason and null score/type.

The standalone preview does not change a tracker. Eligible listing/reply front photos use the same model and store provisional observations with source and model hashes. Screen requirement results still need explicit human review. See [screen-image assessment](architecture.md#photo-inspection-and-screen-review) for the evidence rules.

The original preview checks covered 13 Vision tests, 45 API/contract tests, archive/audit and Compose checks, plus live HTTP/UI uploads. Current combined acceptance is described in [MS2 report](InspectBeforeBuy_MS2.md#deliverables-and-submission-status). The live smoke checks wiring and nonconstant scores; it does not require the two example images to be correctly classified. Quality is reported separately on the full held-out test set.

## Next experiments

The [November 8 controlled augmentation trial](evidence/vision-augmentation-20261108/)
tested mild horizontal flips and brightness/contrast changes on training images
only, with the backbone frozen. A matched repeated-original control and the
augmented arm both achieved validation macro F1 0.9820 (58/59 correct). No new
test evaluation or model activation was performed. This recipe showed no gain
in that one-seed validation experiment; partial backbone fine-tuning remains a
separate follow-up.

The subsequent [layer4 fine-tuning experiment](evidence/vision-layer4-20261108/)
selected epoch 3 and achieved 59/59 correct on validation (macro F1 1.0000),
compared with the original baseline's 58/59. Earlier layers and BatchNorm stayed
fixed; both the changed block and head were saved and reloaded exactly. This
one-image validation gain was followed by one locked-checkpoint evaluation on the
existing 58-image test partition: accuracy 93.10% and macro F1 0.9237, versus the
baseline's 91.38% and 0.9034. That is one additional correct test image; a new
seller-photo dataset is still needed for generalization evidence. The serving
model remains unchanged.

We will first review full-resolution labels and freeze a separate seller-photo
evaluation set. The current data mixes stock/renders with damaged-phone photos,
so a larger model may learn the same shortcuts. If validation errors justify
changes, compare augmentation and partial backbone fine-tuning against this
head-only baseline, using the same grouped split. Select settings on validation
data and report held-out results once. Scratch severity and device-wide damage
are separate tasks; this baseline only classifies visible screen cracks.
