# Managed Vision training evidence

Cloud Build run `9e3d7514-18c6-470a-888f-5de5b44588eb` completed on November 10, 2026 in 2 min 46 s. Data preparation, training and held-out evaluation all succeeded. [Cloud Build run](https://console.cloud.google.com/cloud-build/builds;region=us-east1/9e3d7514-18c6-470a-888f-5de5b44588eb?project=ac215-507917)

- [Build receipt](build.json) pins the source revision, runtime image, stage status and artifact manifest.
- [Data installation](vision_data_install.json) verifies the frozen dataset archive.
- [Training](training.json) records epoch metrics and confirms that the head changed, the backbone stayed frozen and the test set was excluded from training and selection.
- [Evaluation](evaluation.json) records 53/58 correct predictions, macro F1 0.9034 and majority baseline macro F1 0.3830.
- [Model manifest](manifest.json) records source, checkpoint and split hashes.

The job reproduced the W&B-tracked RGB head-training configuration. The hosted application serves the separately evaluated grayscale layer4 release. [Rerun instructions](../../vision_cloud_training.md)
