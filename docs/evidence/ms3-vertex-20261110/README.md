# Vertex implementation and current cloud evidence — November 10, 2026

**Partial acceptance: local checks and hosted Vision passed; Vertex training and
pipeline execution are blocked by CPU quota.** Nothing here substitutes a local
run or compiled graph for a successful managed training job.

| Evidence | Meaning |
|---|---|
| [Preflight](preflight.json), [quota request](quota-request.json) | Private bucket/APIs/billing available; requested four training CPUs, Google granted one |
| [Build receipt](build.json) | Successful Cloud Build, immutable training-image digest and input manifest/hash |
| [Clean input download](input-roundtrip.json) | Actual private GCS download into a fresh directory; all 399 file hashes verified, including 391 original images |
| [Pipeline specification](pipeline.yaml) | Compiled prepare → managed train → evaluate graph; caching disabled; not an execution |
| [Local tests](local-tests.txt), [pipeline tests](pipeline-tests.txt), [verification receipt](verification.json) | 36 Vision/training/deployment tests and three compiler/submission tests passed; image source hashes match this checkout |
| [Preparation](local-preparation.json) | 391 grayscale exports match frozen hashes; 274/59/58 membership preserved |
| [Training](local-training.json), [evaluation](local-evaluation.json) | Real local CPU run, 160 updates, selected round 4, test 56/58, macro F1 0.9627 |
| [Service state](service.json), [revision screenshot](cloud-run-revision.png) | Actual Cloud Run revision `ibb-vision-gray-v1-f6c4867`, 100% traffic |
| [Hosted checks](deployed-check.json) | 13 live prediction-contract checks passed with owner credentials |
| [Response](api-response.json), [screenshot](api-response.png), [Cloud Logging](cloud-logging.json) | Actual authenticated prediction and matching request log; screenshot displays the saved real response, not a simulated console |

The repository and the live service select `resnet18-layer4-gray-v1`. The November 6
RGB deployment records remain historical. This implementation did not activate a
model or change Cloud Run traffic.

The final image is build `ms3-vertex-build-20261110-v2`. It reuses the byte-identical
v1 input bundle and includes the W&B archive handling fix. The receipt and compiled
pipeline pin the v2 image digest; the earlier v1 image is not the acceptance image.

The quota request used owner `jackwu021215@gmail.com`. Rechecking that identity did
not change the granted one-CPU quota. The user chose to keep this project and resolve
quota with the TF/GCP. No training/pipeline submission was attempted with insufficient
quota; no successful job ID, training-cloud screenshot or runtime IAM acceptance is
claimed. TF GitHub access is established by the user; TF Cloud Run invocation is not.

The existing independently verified W&B experiments remain in
[the November 8 tracking evidence](../ms3-experiment-tracking-20261108/README.md).
The new local reproduction uses offline W&B and is not presented as a new uploaded
Vertex run. Secret Manager access to the specified W&B team project was checked
without printing the key.

See [commands, architecture and remaining acceptance](../../vertex_training.md).
