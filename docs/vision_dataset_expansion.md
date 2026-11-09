# Reviewed vision dataset expansion — November 8, 2026

The combined **607-image** dataset contains the original 391 retained images,
66 reviewed images from Crack Detection White Version, and 150 reviewed source
views from cracked screen v1. All 216 added images enter **training only**.
No training run or model activation is performed by dataset preparation.

A subsequent [class-weighted training comparison](vision_expansion_training.md)
used this imbalanced dataset. Validation macro F1 was 0.9820 for the original-data
grayscale control and 0.9630 for the expanded-data model. The expanded model
caught all validation cracks but falsely flagged two intact screens. Both runs
were logged in W&B; the serving model was not changed.
The selected original-data control subsequently scored 56/58 correct with test
macro F1 0.9627 in a [locked historical evaluation](vision_expansion_evaluation.md).
This test result does not belong to the expanded-data model.

[Verification evidence](evidence/vision-dataset-expansion-20261108/verification.json)
records all 607 decoded images, matching source/export checksums, identical RGB
channels in every grayscale export, preserved holdout membership, five successful
examples through the existing project training Dataset, and 12 passing targeted
data tests. The serving checkpoint and pointer remain unchanged.

| Split | Original crack / no crack | Expanded crack / no crack | Total |
|---|---:|---:|---:|
| Train | 171 / 103 | 369 / 121 | 490 |
| Validation | 37 / 22 | 37 / 22 | 59 |
| Test | 36 / 22 | 36 / 22 | 58 |

The original validation/test **sample IDs and labels** are preserved. Their new
exported representations are grayscale. Original source files, baseline manifests,
baseline configuration, checkpoints and serving pointer are preserved.

## Sources and review

Both additions list **CC BY 4.0** in their downloaded attribution files. Keep the
publisher attribution and source URLs with any redistributed derivative dataset.

| Source | Files in downloaded export | Accepted training files | Review |
|---|---:|---:|---|
| [Crack Detection White Version — Virtual i Technologies](https://universe.roboflow.com/virtual-i-technologies-ghedr/crack-detection-white-version/dataset/1) | 230: 108 crack, 122 intact | 66: 48 crack, 18 intact | [Per-file decisions](../data/manifests/vision_white_review_v1.json) |
| [cracked screen v1 — detection](https://universe.roboflow.com/detection-bc2gz/cracked-screen-vvrtv/dataset/1) | 1,006: crack only; 386 publisher source names | 150: crack | [Per-file decisions](../data/manifests/vision_cracked_screen_review_v1.json) |

White Version was completely viewed in 12 contact sheets, with larger follow-up
views for ambiguous examples. Exclusions: 84 distracting people; 39 suspected
screen composites or related uncertain edited examples; 19 redundant capture
views; 19 blur/glare/unclear examples; and 3 intact labels contradicting visible
front-glass cracks. For example, the same crack pattern appears on two different
devices, and paired intact examples have flat white replacements in that region.
Those pairs and their related `cc_` / `cnc_` source families were excluded
conservatively. Three `Abd` intact examples visibly show cracked glass and were
excluded rather than automatically relabeled.

For cracked screen, all 1,006 files were grouped by the original names recorded in
COCO metadata. Training contains three upstream augmented views per source;
one canonical view per name was chosen using maximum grayscale Laplacian variance
and then visually reviewed. This cannot recover a pristine original from an
already augmented export.

144 complete source-name groups were quarantined because at least one augmented
view matched an earlier image's rotation/mirror dHash within distance 10. These
are **overlap candidates**, not 144 proven duplicate photographs. The remaining
242 canonical views were completely viewed in 13 contact sheets. Rear glass,
feature phones, advertisements, mixed targets, visible people, unclear images and
redundant captures were excluded. A second similarity screen used grayscale
ImageNet ResNet-18 features against all 520 legacy raw photographs and the 66
accepted White Version photographs. No additional prior-source candidates exceeded
cosine 0.94 across four rotations. A new-versus-new check at cosine 0.975 found
one repost, confirmed visually and excluded, leaving 150 accepted views.

This is a single agent's visual review, not independent human adjudication.
Source filenames, capture clusters and accepted file counts do **not** establish
the number of unique physical devices. Review and similarity checks reduce
contamination risk; they cannot prove that every repost or device identity was found.

Previously rejected Refined-mobile-tablet and Mobile Damage Diagnosis sources,
and the unapproved Mobile screen oil/stain/scratch source, are excluded from this
combined dataset.

## Preprocessing and imbalance

cracked screen was already exported with grayscale, contrast stretching, 640×640
stretching and augmentation. Mixing its grayscale positives with color-only
negatives would introduce a label shortcut. The combined v2 export therefore
applies **EXIF transpose → grayscale → three identical RGB channels → lossless PNG
to every image, both classes and all splits**. Existing 224×224 letterbox and
ImageNet normalization can then be applied to these files. Original files are
preserved. This addresses color availability, while capture, contrast and upstream
aspect-ratio differences remain.

Training now contains 369 crack versus 121 intact images. The new configuration
records inverse-frequency class weights in label-map order
`no_crack=0`, `crack=1`. The controlled comparison applied class weighting in both
arms, calculating weights from each arm's training labels, and used the same
grayscale preprocessing and optimizer-update budget. Generic
ImageFolder loaders sort `crack` before `no_crack`; use the manifest's explicit
label map rather than assuming alphabetical indices match this project.

The serving model still expects its original RGB input. A model trained on this
grayscale variant needs matching inference preprocessing before activation.
The original small validation/test sets have already been used in earlier
experiments, and this expansion does not create a fresh seller-photo benchmark.
The completed comparison does not support a claim of improved validation macro F1
from this expansion. Independent seller-photo performance remains unmeasured.

## Local files and reproduction

- Final dataset: `data/processed/vision_expanded_v2/{train,val,test}/{crack,no_crack}/`
- Final manifest: [vision_split_expanded_v2.json](../data/manifests/vision_split_expanded_v2.json)
- Candidate training config: [vision_expanded_v2.json](../config/vision_expanded_v2.json)
- Source catalogue: [vision_expansion_sources_v1.json](../data/manifests/vision_expansion_sources_v1.json)
- White-only RGB intermediate: `data/processed/vision_expanded_v1/` (457 images)
- Local galleries/audits: `test/output/vision-expansion/{white-version-v1,cracked-screen-merge-v1}/`

With the retained, checksum-pinned raw files on this computer:

```sh
services/vision/.venv/bin/python scripts/prepare_vision_expansion_v2.py
```

For a fresh installation, first reproduce the original 391-image baseline, obtain
the pinned White Version COCO ZIP, and run:

```sh
services/vision/.venv/bin/python scripts/prepare_vision_expansion.py \
  --archive '/path/to/Crack Detection White Version.v1i.coco.zip'
services/vision/.venv/bin/python scripts/prepare_vision_expansion_v2.py \
  --cracked-archive '/path/to/cracked screen.v1i.coco.zip'
```

The review manifests pin source ZIP checksums, every image checksum and original
baseline inputs. The earlier cracked-screen ZIP is no longer on Desktop; its
extracted files remain locally and are individually verified. A fresh rebuild
requires the matching ZIP or the pinned extracted files. Generated data folders
are Git-ignored; manifests, review decisions and build scripts can be versioned.

Re-running verifies frozen outputs and refuses to overwrite changed files.
Existing `make train` / `make evaluate` commands still target the original
baseline. The [comparison runner](../scripts/compare_vision_expansion.py) deliberately
loads the new manifest/configuration and creates separate experiments;
dataset preparation does not switch the live model or its data configuration.
