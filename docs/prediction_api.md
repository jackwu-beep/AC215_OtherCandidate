# Vision prediction API

The Vision service exposes the screen-crack model over HTTP. The repository default
(`artifacts/vision/current.json`) and the Cloud Run deployment both serve
[`resnet18-layer4-gray-v1`](vision_serving_release.md): fine-tuned ResNet-18 layer4/head weights
with grayscale preprocessing. The earlier RGB `resnet18-head-v2` baseline
([vision_baseline.md](vision_baseline.md)) remains in the repository; changing models requires
explicit activation and a redeploy. It is the same FastAPI app locally (port 8002 in Compose) and
on Cloud Run (port 8080). Deployment is in [vision_deployment.md](vision_deployment.md).

A prediction is a **provisional signal about one image**. It never establishes that the photo shows the
offered phone or the whole device's condition (`independent_device_verification` is always `false`).
The interactive OpenAPI schema is at `/docs` on any running instance.

## Endpoints

| Method and path | Purpose | Success | Failure |
|---|---|---|---|
| `GET /health` | Process is up; reports whether the model loaded | `200` `{"service":"vision","status":"ok","stage":"screen-crack-baseline","model_ready":true,"model_version":"resnet18-layer4-gray-v1"}` | — |
| `GET /ready` | Model assets loaded and hash-checked | `200`, same body as `/health` | `503` when model files are missing or fail integrity checks |
| `POST /predict` | Classify one front-screen photo | `200` prediction | `422` invalid input, `503` model not ready |

Every response carries an `X-Request-ID` header. Send your own (8–128 characters of `A-Z a-z 0-9 . _ -`)
to correlate a call with its log line; otherwise one is generated.

## `POST /predict`

Request body (JSON, unknown fields are rejected):

| Field | Type | Required | Notes |
|---|---|---|---|
| `data_base64` | string | yes | Base64 JPEG/PNG. Decoded image: at most 5 MiB, at least 64 px per side, at most 20 million pixels |
| `view_type` | `front_screen`, `back`, `battery_settings`, `device_info`, `other` | no, default `front_screen` | Declared by the caller; the model does not detect the view. Only `front_screen` is classified |
| `image_id` | string, ≤ 200 chars | no | Echoed back; not logged |

Response fields:

| Field | Meaning |
|---|---|
| `finding` | `crack`, `no_crack` or `abstain` |
| `model_score` | Uncalibrated softmax score of the chosen class, `null` when abstaining |
| `score_type` | `softmax_uncalibrated`, or `null` when abstaining |
| `probabilities` | `{"crack": p, "no_crack": p}`, or `null` when abstaining |
| `reason` | Why it abstained (see below), otherwise `null` |
| `image_sha256` | SHA-256 of the decoded bytes, for provenance |
| `model_version`, `dataset_version`, `preprocessing_version`, `head_sha256`, `backbone_sha256`, `threshold` | Exact model provenance |
| `scope`, `execution_mode`, `independent_device_verification` | Always `image`, `live`, `false` |

Abstention reasons (returned with `200`, never as an error):

| `reason` | Cause |
|---|---|
| `front_screen_view_required` | `view_type` is not `front_screen` |
| `blank_or_uninformative_image` | Solid-colour or empty image |
| `below_validation_selected_threshold` | Top score below the validation-selected threshold (0.5) |
| `image must contain 1 byte to 5 MiB`, `image dimensions must be …`, other decode messages | Unreadable or out-of-range image |

## Examples

Local (`make run` exposes Vision only inside Compose; call it through the API's `/vision/predict`, which
forwards the same body) or a deployed URL:

```bash
URL=https://ibb-vision-721196866177.us-east1.run.app
TOKEN=$(gcloud auth print-identity-token)   # omit the header if the service is public
IMAGE=$(base64 < services/app/src/inspectbeforebuy_app/demo_assets/screen_cracked.jpg | tr -d '\n')
curl -s -X POST "$URL/predict" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -H 'X-Request-ID: demo-request-0001' \
  -d "{\"data_base64\": \"$IMAGE\", \"view_type\": \"front_screen\", \"image_id\": \"demo\"}"
```

Example classification (scores are illustrative; provenance fields are those of the deployed model):

```json
{
  "image_id": "demo",
  "image_sha256": "…64 hex characters…",
  "scope": "image",
  "finding": "crack",
  "model_score": 0.97,
  "score_type": "softmax_uncalibrated",
  "probabilities": {"no_crack": 0.03, "crack": 0.97},
  "reason": null,
  "model_version": "resnet18-layer4-gray-v1",
  "dataset_version": "screen_crack_original_gray_v1",
  "head_sha256": "231736f22bfc…",
  "backbone_sha256": "f37072fd47e8…",
  "preprocessing_version": "gray-letterbox-imagenet-v1",
  "threshold": 0.5,
  "execution_mode": "live",
  "independent_device_verification": false
}
```

Example abstention (`"view_type": "back"`): `finding` is `abstain`, `reason` is
`front_screen_view_required`, and `model_score`, `score_type` and `probabilities` are `null`.

Python client:

```python
import base64, json, urllib.request
body = {"data_base64": base64.b64encode(open("photo.jpg", "rb").read()).decode(), "view_type": "front_screen"}
request = urllib.request.Request(URL + "/predict", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": "Bearer " + TOKEN})
print(json.load(urllib.request.urlopen(request)))
```

## Who calls it

- The tracker API forwards `POST /vision/predict` and runs it on listing and reply photos (`VISION_URL`).
- The purchase-goal API calls it from `POST /v1/goals/{id}/candidates/{candidate}/inspect-photo`. With
  `IBB_GOAL_VISION_IAM=1` it attaches a Google identity token, so the Cloud Run service can stay private.

## Tests

| Command | Covers |
|---|---|
| `make vision-check` | Model loading, hash checks, abstention paths and HTTP validation (`services/vision/tests/`) |
| `services/vision/.venv/bin/python -m unittest services.vision.tests.test_vision_logging` | Request logs, request IDs, no image content in logs |
| `python3 -m unittest test.test_vision_deploy` | Cloud Run build context and deploy commands |
| `python3 scripts/check_vision_deployment.py --url URL [--gcloud-token]` | Live contract check of any running instance: readiness, response fields, abstention, 422 handling, request-ID echo and latency |
