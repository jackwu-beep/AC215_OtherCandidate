# Data versions and recovery

The MS2 release is **`ms2-data-v1`**. Git stores code, configuration, review/split manifests, small model reports/heads and the DVC pointer. DVC stores the release bytes in the private bucket `gs://ac215-507917-artifacts/inspectbeforebuy/releases/dvc`. The initial bundle contains 1,383 files including its manifest (about 1.26 GB before content deduplication).

The application uses **Qdrant 1.15.5**, so its native collection snapshot is the submitted equivalent of the requested Chroma snapshot. No Chroma database is claimed. Confirm that substitution with the instructor if literal Chroma is required.

## What the release preserves

| Asset | Frozen contents |
|---|---|
| Raw vision data | Original Figshare archive and all 520 source images, with source license and hashes |
| Raw public listing | Explicitly selected eBay listing `820232774546`: saved Browse response bodies, item/variant identity, fetch time, gallery URLs, and seven previously inspected original photos; uncaptured gallery entries remain references |
| Cleaned images | 391 retained originals, complete review/exclusion/deduplication records, and 391 lossless 224×224 RGB letterbox PNGs |
| Splits | 274 train, 59 validation, 58 test; labels, group IDs, file/pixel hashes, and original publisher membership |
| RAG | Eleven frozen Apple/eBay documents, 80 sections, 102 chunks, normalized 384-dimensional embeddings, model locks/policy and a native Qdrant snapshot |
| Models | ResNet-18 backbone/head and reports, frozen MobileNetV3-Small comparison backbone/head and reports, embedding and reranker files |

`cleaned/index.json` links each processed file to its raw image, split and preprocessing version. Export checks exact tensor equality against the existing Vision transform. These materialized PNGs document the model input; the existing training pipeline still reads the verified originals and applies that same transform once.

`manifest.json` inventories relative paths, sizes and SHA-256 hashes, release ID, creation time, source Git revision/dirty state and tooling lock hash. The initial export was made from an uncommitted working tree: its base revision is provenance, not a claim that the implementation was committed there. Commit the implementation and DVC pointer together before publishing a Git release tag. Never overwrite a published release ID.

Runtime profiles, conversations, seller replies and arbitrary trackers are excluded from the ML release. They have separate private backups. Original image bytes are never rewritten. Tokens, keys and `.env` are excluded from both source exports and Docker build contexts.

## Download and run

Requirements: Git, Docker/Compose, `uv`, Python 3.11 and access to the private team bucket. The separate `tools/versioning/uv.lock` pins DVC/GCS dependencies without changing any serving container.

```sh
# One-time local authentication. Do not commit generated credential files.
gcloud auth application-default login
gcloud auth application-default set-quota-project ac215-507917

# Checks the actual ADC identity, bucket access, required object permissions,
# enforced public access prevention and absence of public bucket IAM members.
make version-cloud-check
make version-pull RELEASE_ID=ms2-data-v1
make version-verify RELEASE_ID=ms2-data-v1

# Restore into a NEW directory, never over a running workspace.
make version-restore RELEASE_ID=ms2-data-v1 DEST=/private/tmp/ibb-restored-assets
```

The restored directory contains `data/`, `config/` and `artifacts/` in their original relative layout, plus `data/listing_examples` and `data/qdrant_restore`. Use a separate source checkout at the release's recorded revision with its implementation changes committed, copy these asset directories into that checkout, and then run `make run`. All model weights and text inputs are present; normal bootstrap verifies/reuses them rather than requiring live source pages. Inspect the recorded dirty-state caveat above for the initial release.

The main app remains at http://localhost:8501. The API defaults to 8000; this workstation's `.env` publishes it on 18000. No GCS credentials are passed to the API, RAG, Vision or App services.

## Publish another version

Prepare and audit data first. Run comparison experiments separately; `make vision-compare` refuses to overwrite the recorded v1 comparison. If datasets/configurations change, version their manifests rather than editing the baseline split.

```sh
make version-export RELEASE_ID=ms2-data-v2
# Optional explicit public listing selection:
# make version-export RELEASE_ID=ms2-data-v2 VERSION_ARGS='--listing-id 820232774546'
make version-push RELEASE_ID=ms2-data-v2
make version-roundtrip RELEASE_ID=ms2-data-v2
```

Export reads existing snapshots and inspected photos; it does not contact sellers or silently fetch missing gallery images. Push checks bucket privacy before registering/uploading the DVC object graph. Roundtrip uses a separate Git checkout and a genuinely empty cache, downloads every object, and verifies all hashes plus split/lineage constraints. It does not rely on the source checkout's DVC cache. Git-track the matching `.dvc` pointer and reports in the same implementation commit; create the release tag only after roundtrip passes. There is deliberately no automatic commit/tag of an uncommitted tree.

For a different authorized destination, run `make version-setup GCS_URL=gs://BUCKET/PREFIX`, then `make version-cloud-check`. This changes a non-secret URL, never bucket IAM. Keep all MS2 release objects; do not run remote garbage collection while releases are needed.

## SQLite and attachments

Use a fresh backup ID each time, before destructive maintenance and releases:

```sh
make runtime-backup BACKUP_ID=before-next-release
# Offline/local backup only:
# make runtime-backup BACKUP_ID=offline-copy BACKUP_ARGS=--local-only
# Upload an existing verified local backup later:
# make runtime-upload BACKUP_ID=offline-copy
```

The command briefly stops a running API, creates a consistent database using SQLite's backup API, copies attachments, checks integrity and references, and returns the API to its original running/stopped state even on backup failure. The database copy uses DELETE journal mode: WAL/SHM files are not needed to restore it. A completed backup is published only after verification. Cloud objects live under the **separate** `runtime-backups/<backup-id>/` prefix with the manifest uploaded last as the completion marker. They include private runtime data and remain outside Git/DVC release exports.

The verified initial cloud backup is **`ms2-runtime-v2`**: three trackers, nine tracker revisions, one reusable buyer profile with four revisions, and 25 original attachments. An earlier local development backup `ms2-runtime-v1` is not the documented recovery point.

```sh
# Fetch from GCS automatically if that backup is absent locally.
make runtime-restore BACKUP_ID=ms2-runtime-v2 PROJECT=ibb-recovery-20261020
```

Restore requires the recorded code Git revision and creates a **new** `ibb-recovery-20261020_tracking_data` volume. It verifies the database, attachment hashes, current tracker/profile revisions and eBay links, preserves pinned profile snapshots, and marks queued/running inspections interrupted for explicit retry. Existing volumes are never removed or overwritten.

Validate the recovered API on an isolated port/project before cutover. Retain the damaged volume for diagnosis. Checking out the matching source revision is necessary; the recovery tool does not silently migrate an incompatible backup. Restoring an older backup also restores its older application state, including records deleted since that backup.

## Qdrant corruption and recovery

```sh
# Creates and verifies a new persistent recovery volume; leaves it available.
make rag-restore RELEASE_ID=ms2-data-v1 PROJECT=ibb-qdrant-recovery

# Disposable rehearsal using the saved vector matrix, without embedding again:
make rag-restore RELEASE_ID=ms2-data-v1 PROJECT=ibb-qdrant-rehearsal \
  RESTORE_ARGS='--rebuild --cleanup'
```

The tool starts a temporary Qdrant using the same pinned image as the running service, uploads the native snapshot, verifies every point/payload/vector, and compares the saved example's retrieved IDs. If native snapshot recovery fails, it reconstructs the collection from the hash-verified chunks and embeddings. It never refetches documents or re-embeds them. The temporary container is removed after verification; the new volume remains unless `--cleanup` was requested. A name already in use is rejected.

After validating both recovered volumes, an explicit cutover can use:

```sh
RESTORED_TRACKING_VOLUME=ibb-recovery-20261020_tracking_data \
RESTORED_QDRANT_VOLUME=ibb-qdrant-recovery_qdrant_data \
docker compose -f compose.yaml -f config/compose.restore.yaml up -d --no-build --wait
```

This override attaches only existing external volumes. Preserve it in subsequent commands for that recovered deployment. The original named volumes remain available. Do not use `docker compose down -v` as a recovery step.

## Model regression and rollback

```sh
make train VISION_ARGS='--run-id resnet18-next-experiment'
make evaluate VISION_ARGS='--run-id resnet18-next-experiment'
# For a NEW checkpoint, first review/version its API provenance pin and rebuild API.
# Activation rejects a mismatch before changing the active pointer.
make vision-activate MODEL_ID=resnet18-next-experiment
# Restore the delivered baseline:
make vision-activate MODEL_ID=resnet18-head-v2
```

Training no longer updates the active pointer. Explicit activation first checks the checkpoint against the API image's frozen evidence-provenance policy, then validates configuration, frozen split, backbone/head hashes and runtime architecture compatibility before atomically replacing it. The Make command recreates Vision and checks readiness plus a fixed image against the loaded checkpoint. A new model requires reviewing/updating `EXPECTED_MODEL` in the API's `vision_evidence.py` and rebuilding API; simply changing the Vision pointer would otherwise make its output unsupported by inspection. For rollback, restore the matching API policy/code together with the older model release. MobileNet remains an offline comparison and is rejected by the ResNet-only serving activator. Historical observations retain their original model/hash attribution; rollback does not rewrite them.

## Recorded evidence

- [Private bucket/ADC check](evidence/ms2/gcs_access_check.json)
- [Empty-cache GCS download and verification](evidence/ms2/dvc_roundtrip.json)
- [Native Qdrant recovery](evidence/ms2/qdrant_restore.json) and [saved-vector fallback](evidence/ms2/qdrant_rebuild.json)
- [Private runtime backup download](evidence/ms2/runtime_cloud_download.json) and [real restored API/restart](evidence/ms2/runtime_restore.json)
- [Five-container screenshot](evidence/ms2/containers.png) and [dated Compose status](evidence/ms2/containers.json)
- [Query → retrieved guidance → grounded answer](evidence/ms2/rag_example.json)
- [Measured model comparison](../artifacts/vision/comparison-v1/comparison.json)

GCS object storage is authoritative for uploaded artifacts; Git manifests alone are not a backup. Private bucket access is required for other contributors to download them.
