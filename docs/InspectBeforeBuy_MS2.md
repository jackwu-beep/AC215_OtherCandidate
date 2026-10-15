# InspectBeforeBuy — Milestone 2

**[Watch the MS2 demo](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing)**

**Harvard AC215 · October 14, 2026**

**Team:** Zhuolun Wu, Yifan Xu, Yanle Lyu, Yuan Zhang, Zheng Ma

**Repository:** [jackwu-beep/InspectBeforeBuy](https://github.com/jackwu-beep/InspectBeforeBuy) · branch `milestone2`

**Validated runtime commit:** [`6ede0f8`](https://github.com/jackwu-beep/InspectBeforeBuy/commit/6ede0f82db6fcf32f9cfbc2da2e24139375eac26)

## Project and MS2 results

Buying a used phone often means deciding with incomplete information. A listing may describe the battery or screen without supplying the image needed to assess it. InspectBeforeBuy turns that uncertainty into a practical workflow: record the buyer's requirements, identify useful information gaps, request evidence the seller can provide, and update the assessment when a reply arrives.

Our MS2 deliverable connects this workflow to a reproducible local system. A single command builds and starts five services, prepares a versioned reference corpus and vector index, loads a trained screen-crack model, and runs sample retrieval and inference. The app combines these services through the API and keeps a history of seller claims, image observations and decisions.

| Deliverable | Result |
| --- | --- |
| Reproducible runtime | Four locked Python service environments; five running Docker services |
| End-to-end acceptance | Cold startup, repeat startup, data jobs, training reproduction, App workflows and restart persistence passed on Apple Silicon |
| RAG | 11 frozen documents, 102 chunks, server Qdrant retrieval; holdout Hit@3 100% and Recall@3 92.1% |
| Vision baseline | 391 retained images; held-out accuracy 91.38%, macro F1 0.9034 |
| Working application | Multi-seller tracking, requirement-aware requests, reply processing, real OCR, Vision observations and reassessment |

## 1. Reproducible environment and execution

We use Docker Desktop to run Linux ARM64 containers on an Apple Silicon Mac. Each Python service has its own Dockerfile, `pyproject.toml` and `uv.lock`. Python 3.11.14 and uv 0.12.23 are pinned inside the images, giving contributors the same runtime dependencies without requiring a shared host environment.

The host needs Git, Python 3.11+, Docker and Compose v2.24+. First startup downloads public images and model assets. From a fresh clone:

```bash
git clone --branch milestone2 https://github.com/jackwu-beep/InspectBeforeBuy.git
cd InspectBeforeBuy
make run
```

Open the app at **http://localhost:8501**. The API defaults to **http://localhost:8000**. Default settings support the MS2 workflow without an LLM key; `.env` provides optional overrides.

`make run` executes [`scripts/run_pipeline.py`](../scripts/run_pipeline.py). It builds the four service images sequentially, imports the frozen corpus, installs checksum-pinned models, starts Qdrant, prepares or verifies the index, and waits for service readiness. It then prints a real retrieval response and a Vision prediction for a bundled phone photo. Verified assets and indexes are reused on subsequent starts.

| Service | Role | Dependency project |
| --- | --- | --- |
| App | Streamlit interface and API client | `services/app/` |
| API | FastAPI, evidence rules, Tesseract OCR and SQLite tracking | `services/api/` |
| RAG | Ingestion, embeddings and scoped retrieval | `services/rag/` |
| Vision | Trained screen-crack inference | `services/vision/` |
| Qdrant | Persistent vector database, version 1.15.5 | Pinned container image |

![Five running Docker services](figures/ms2/docker_services.png)

*Figure 1. App, API, RAG, Vision and Qdrant running locally in Docker Desktop.*

Recorded `docker compose ps` output on October 14, showing selected columns:

```text
SERVICE  STATUS
api      Up 4 hours (healthy)
app      Up 4 hours (healthy)
qdrant   Up 4 hours
rag      Up 35 minutes (healthy)
vision   Up 4 hours (healthy)
```

Normal startup preserves tracking and vector data in project-specific named volumes. `docker compose down` stops the stack while retaining those volumes. [Setup documentation](setup.md) covers platform requirements, overrides, native development and training commands.

## 2. Data management and end-to-end validation

We version the inputs that determine a run: document snapshots, image inventory, review decisions, split membership, model revisions, preprocessing settings and checkpoints. Manifests connect these inputs through hashes so the services can verify that their assets match the expected version.

| Data or model | Version and repository record |
| --- | --- |
| RAG documents | `iphone_guidance_v2`; [source manifest](../data/manifests/iphone_guidance_v2.json) and [frozen snapshots](../data/corpus/raw/iphone_guidance_v2/) |
| Sections and chunks | [Processed corpus](../data/processed/iphone_guidance_v2/) with source and section attribution |
| Embedding model | `all-MiniLM-L6-v2`, revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` |
| Retrieval index and policy | [Index manifest](../data/manifests/rag_index_v2.json), [selection policy](../data/manifests/rag_policy_v2.json) |
| Vision source | `screen_crack_v1`; [archive manifest](../data/manifests/vision_source_v1.json) and [image inventory](../data/manifests/vision_raw_v1.json) |
| Vision review and partition | [Review decisions](../data/manifests/vision_review_v1.json), [grouped split](../data/manifests/vision_split_v2.json) |
| Vision checkpoint | `resnet18-head-v2`; [head, training, evaluation and reproduction records](../artifacts/vision/resnet18-head-v2/) |

Git contains the frozen reference text, data manifests and small trained classifier head. Public backbone weights, model caches, raw training images, embedding arrays and runtime databases are regenerated or downloaded from their recorded sources. Secrets remain outside version control.

The cold-start acceptance command is:

```bash
make ms2-check
```

[`test/check_ms2.py`](../test/check_ms2.py) creates an isolated Compose project in a temporary copy with empty application and model storage. It exercises first startup, repeat startup without reindexing, RAG evaluation, Vision archive ingestion and preprocessing, repeat head training, held-out evaluation, App conversations and service restart persistence.

The complete run passed on the Mac terminal on October 14. Its final output was:

```text
{"passed": true, "restart_verified": true, "profile_checks": 12, "vision_checks": 12, "data": "simulated listing/reply; real OCR, Vision and server Qdrant"}
MS2 cold-start reproduction: PASS. Temporary files and isolated project resources removed.
```

This verifies the components together: the App calls the API, replies invoke real OCR and Vision, guidance comes from server Qdrant, and records and retrieval survive restart. The demonstration uses labelled simulated listings and replies. The checker removes its disposable files, containers, volumes and image tags while retaining shared build cache.

## 3. RAG: versioned guidance with traceable retrieval

The reference corpus contains seven Apple support articles and four eBay sources covering listing condition, refurbished items and phone grading. We preserve 11 frozen documents as 80 sections and 102 chunks, with source URLs, hashes and applicability metadata. This makes the same reference text available across machines and subsequent runs.

Section-aware chunking targets 180 body wordpieces with 30-token overlap. Document titles and headings accompany the text, with complete inputs kept below the embedding model's 256-token limit. MiniLM produces normalized 384-dimensional vectors. Qdrant retrieves 20 candidates using cosine similarity, and the service returns three distinct sections. Marketplace, category, program and grade metadata constrain the guidance applied to a listing.

RAG supplies practical reference context for evidence requests. For example, carrier-unlock guidance identifies the settings field a seller can show; condition and grading guidance helps distinguish relevant defects and disclosures. The API retains this material as attributed guidance alongside listing-specific evidence.

### Complete retrieval example

Query submitted through the API's `POST /retrieve` endpoint:

```json
{"query": "How do I check carrier lock?", "top_k": 3}
```

Selected fields from the actual response:

```json
{
  "backend": "qdrant_server",
  "corpus_version": "iphone_guidance_v2",
  "evidence_scope": "general_guidance_only",
  "candidate_count": 20,
  "rerank": false,
  "elapsed_ms": 214.8313749985391,
  "index_hash": "db0713d0db1376c9222ab2eb45a012718b57e6c1f6b51f54f193530bdbd1ba27"
}
```

| Returned section | Cosine similarity |
| --- | ---: |
| `carrier_unlock:overview` | 0.5370172 |
| `carrier_unlock:about-unlocking` | 0.5360996 |
| Carrier-contact section about activating another carrier's eSIM | 0.52431667 |

The second result includes this context:

> Tap About. If "No SIM restrictions" appears next to Carrier Lock, your iPhone is unlocked.

Source: [Apple — How to unlock your iPhone for use with a different carrier](https://support.apple.com/en-us/109316). The retrieved text gives a concrete evidence request, with the source and index identity preserved in the response.

### Retrieval evaluation

We use 18 frozen development and 18 holdout English questions derived from the corpus. The evaluation reports both relevant-section coverage and ranking quality:

| Holdout metric | Vector retrieval | With cross-encoder reranking |
| --- | ---: | ---: |
| Hit@3 | 100% | 100% |
| Recall@3 | 92.1% | 92.1% |
| MRR@3 | 0.963 | 1.000 |

Vector retrieval achieves 96.3% Recall@20. Optional reranking uses the pinned `cross-encoder/ms-marco-MiniLM-L6-v2` model. The default is selected using development data under a recorded MRR and coverage rule; the delivered configuration uses vector retrieval. [Evaluation results](../data/manifests/rag_eval_v2.json) preserve both modes for comparison.

## 4. Vision: reproducible screen-crack baseline

We adapted a pretrained ResNet-18 to classify visible screen cracks. Head-only training gives us a compact baseline that can be trained and served on CPU while keeping the pretrained visual features fixed.

The source is the versioned [Smartphone Screen Damage Detection dataset](https://doi.org/10.25421/yorksj.29108471.v1) by Ogechi Chiama and Swathi Ganesan, licensed under CC BY 4.0. Ingestion verifies the archive checksum and all 520 image records. Recorded review decisions filter unsuitable screen views and uncertain examples; exact pixel deduplication and candidate grouping produce a frozen set of 391 images.

Known duplicate and perceptual candidate groups stay in a single partition. File-hash, pixel-hash and candidate-group intersections across partitions are zero.

| Partition | Crack | No crack | Total |
| --- | ---: | ---: | ---: |
| Train | 171 | 103 | 274 |
| Validation | 37 | 22 | 59 |
| Test | 36 | 22 | 58 |

Training and inference share EXIF-aware RGB conversion, aspect-preserving bilinear resizing, padding to 224×224 and ImageNet normalization. Preserving the full screen avoids losing edge damage through a centre crop.

| Training setting | Value |
| --- | --- |
| Backbone | ResNet-18 `IMAGENET1K_V1`; frozen parameters and batch-normalization statistics |
| Trainable classifier | Linear head, 512 features → 2 classes |
| Seed / batch size | 42 / 32 |
| Optimizer | AdamW, learning rate 0.001, weight decay 0.0001 |
| Epoch limit / patience | 10 / 3 |
| Model selection | Validation macro F1; selected epoch 7 |
| Confidence threshold | 0.5, selected on validation data |

The [saved training history](../artifacts/vision/resnet18-head-v2/training.json) records the learning progression:

| Epoch | Training loss | Validation macro F1 |
| --- | ---: | ---: |
| 1 | 0.6076 | 0.7156 |
| 2 | 0.3557 | 0.9261 |
| 7, selected | 0.1023 | 0.9820 |

The selected checkpoint achieves **91.38% accuracy and 0.9034 macro F1** on the 58-image test partition. The train-majority baseline achieves **62.07% accuracy and 0.3830 macro F1**.

| Actual class | Predicted no crack | Predicted crack |
| --- | ---: | ---: |
| No crack | 17 | 5 |
| Crack | 0 | 36 |

Repeating training with the same seed, split and locked environment reproduced the complete epoch history and byte-identical classifier head. The [reproduction record](../artifacts/vision/resnet18-head-v2/reproduction.json) also confirms that the backbone stayed unchanged. The model manifest connects the checkpoint to its source data, preprocessing, dependency versions and configuration.

To reproduce ingestion and training in the Vision container, use a fresh run ID:

```bash
make data-install
make data-audit
make vision-prepare
make train VISION_ARGS='--run-id resnet18-head-my-run'
make evaluate VISION_ARGS='--run-id resnet18-head-my-run'
```

Checkpoint and threshold selection use validation data; evaluation uses the frozen test partition. The result measures this public dataset, whose publisher labels and candidate groups have unverified device identities and mixed photo domains. Our next experiment is a separately reviewed seller-photo evaluation set, followed by validation-led comparisons of augmentation and partial backbone fine-tuning. [Vision documentation](vision_baseline.md) provides the complete preparation and experiment configuration.

## 5. Application: evidence that changes a decision

The Streamlit app provides listing input, buyer requirements, image uploads, a multi-seller tracking board and a request/reply history. Ten bundled demo presets make the workflow easy to reproduce. The API performs rule-based extraction and assessment, retrieves relevant guidance and processes supplied images with real OCR and Vision.

We extended the initial design around the information buyers can realistically obtain. Settings screenshots can be requested after reviewing a listing. The field registry connects each request to a buyer requirement and checks seller access, phone power and sealed packaging before asking. Required and preferred criteria have distinct effects, and the board tracks unanswered requests across multiple sellers.

Decision rules distinguish a material disagreement from a harmless difference. A seller's 92% battery claim and a 93% image both meet a 90% minimum; the exact discrepancy remains in the evidence history. A disagreement across the buyer's threshold prompts clarification. This keeps requests focused on information that can change the assessment.

![Seller tracking board](figures/ms2/app_tracking.png)

*Figure 2. Multiple demo listings are tracked by status, outstanding gaps and last activity.*

### Listing → request → reply → updated assessment

The **Battery conversation: compare seller replies** preset starts with a required 90% battery minimum and missing battery evidence. The app drafts a request, the user records a simulated send, and a sample seller reply supplies:

```text
Battery health 92%. This screenshot shows the offered phone.
```

Real Tesseract OCR reads the attached synthetic settings image. The API preserves the image association, OCR text and assessment history, and the requirement changes from UNKNOWN to MET with image support. Other reply branches exercise unreadable evidence, refusal, a sample-phone image and threshold disagreement through the same API.

![Battery image and supported requirement](figures/ms2/battery_supported.png)

*Figure 3. A processed demo record shows a 92% image observation satisfying the 90% target, with MET / SUPPORTED and the seller-asserted image association visible.*

Eligible front-screen photos also invoke the trained Vision service and record the model identity with the provisional observation. Human image review resolves the screen requirement using coverage and association. The app therefore connects model output to a reviewable decision record, with claims, observations and reference context each retaining their source.

**Demo recording:** [Watch the app walkthrough](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing).

The next application work is live eBay listing import and seller communication, ranking and price evaluation. The current MS2 workflow already provides the data, service interfaces and evidence history these features will use.

## Reproduce the retrieval example

With the stack running, this command prints the input and complete API response:

```bash
docker compose exec -T api python - <<'PY'
import json
import urllib.request

query = {"query": "How do I check carrier lock?", "top_k": 3}
request = urllib.request.Request(
    "http://127.0.0.1:8000/retrieve",
    data=json.dumps(query).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(request, timeout=60) as response:
    result = json.load(response)
print("INPUT:", json.dumps(query))
print("OUTPUT:", json.dumps(result, indent=2))
PY
```

The [Compose configuration](../compose.yaml), service Dockerfiles, [setup guide](setup.md), [Vision experiment records](../artifacts/vision/resnet18-head-v2/) and [App walkthrough](app_testing.md) provide the commands and versioned artifacts needed to reproduce the deliverable.
