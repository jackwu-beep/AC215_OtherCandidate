# InspectBeforeBuy — Milestone 2

Harvard AC215 · updated October 19, 2026

**Team:** Zhuolun Wu, Yifan Xu, Yanle Lyu, Yuan Zhang, Zheng Ma
**Repository:** [jackwu-beep/InspectBeforeBuy](https://github.com/jackwu-beep/InspectBeforeBuy)
**Demo:** [App walkthrough](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing)

InspectBeforeBuy checks used-phone listings against buyer requirements, identifies
useful evidence gaps, prepares feasible seller questions and reassesses recorded
replies. It distinguishes seller claims, image observations and general guidance,
with source attribution and history.

This report maps the MS2 deliverables to implementation and evidence. Operational
instructions have one home in [setup](setup.md); technical behavior is documented
in [architecture/API](architecture.md) and [app workflow](app_workflow.md).

## Deliverables and submission status

| Deliverable | Implemented evidence |
|---|---|
| Running environment | Five Docker services, pinned images/locks, screenshot and dated Compose status below |
| End-to-end pipeline | Four application Dockerfiles/uv projects, Compose and `make run`; real sample retrieval/Vision outputs; isolated acceptance runner |
| RAG | Frozen corpus, chunking, embeddings, Qdrant integration, retrieval evaluation and saved query/context/answer trace |
| Vision | Audited data, frozen split, preprocessing, head training/evaluation/reproduction and measured MobileNet comparison |
| Application skeleton | Working Streamlit pages and API interaction; profile/evidence/conversation history, demos and eBay import |
| Required data versioning | Private DVC/GCS release, verified empty-cache download, database recovery and explicit model rollback |

The latest implementation, moved service tests and DVC pointer remain working-tree
changes until committed. Record/push the final submission commit and update any
submission links before grading. A separate mock-up/wireframe artifact has not
been recorded; the current page map and working-app screenshots are available.
Arrange read-only release access or an alternative private artifact download for
TAs. **Qdrant's native snapshot is the documented Chroma equivalent; instructor
acceptance is needed if the rubric requires literal Chroma.**

## Environment and containerized pipeline

App → API → RAG/Qdrant and Vision, with SQLite/attachments owned by API. Each of
the four Python services has its own Dockerfile, Python 3.11 project and uv lock;
Qdrant uses its pinned upstream image. Containers run on local Linux ARM64 via
Docker Desktop; AMD64 is also covered by dependency/image pins. Collection,
processing and training run as container jobs in their owning services.

```sh
make run
```

The runner builds the application images, verifies/installs pinned assets,
prepares the vector collection, waits for readiness and prints a real API
retrieval response plus a prediction for a bundled phone photo. It does not
retrain the head. App is on **8501**; API defaults to **8000**, locally overridden
to **18000**. See [exact build/run/test commands](setup.md) and the
[service connections/storage](architecture.md#services-storage-and-data-flow).

![Five running services, recorded Compose CLI output](evidence/ms2/containers.png)

This screenshot renders actual Compose status, not Docker Desktop.
[Dated source status](evidence/ms2/containers.json) accompanies it. The earlier
[Docker Desktop screenshot](figures/ms2/docker_services.png) belongs to the
October 14 acceptance.

## RAG retrieval example and results

The frozen `iphone_guidance_v2` corpus has seven Apple and four eBay documents,
80 sections and 102 chunks. Section-aware chunking uses 180 wordpieces with
30 overlap and title/headings under a 256-token input limit. Pinned MiniLM
embeddings are normalized 384-dimensional vectors in Qdrant; cosine search
retrieves 20 candidates and returns three distinct sections by default.
[Source applicability and retrieval contract](architecture.md#rag-pipeline-and-source-applicability)
cover the program/grade restrictions.

The [complete input/output trace](evidence/ms2/rag_example.json) records:

> How should I check battery maximum capacity and screen condition before buying a used iPhone on eBay?

The five requested results include Apple preowned-iPhone/battery guidance and
the frozen eBay refurbished grading PDF, with text, URLs, scores, chunk IDs and
index/model provenance. The documented answer asks for a readable Maximum
Capacity screenshot associated with the offered unit, clear screen photos and
comparison with the advertised condition. Refurbished grading applies only to
eligible program listings. This answer is manually written from the retrieved
context; no LLM generation or particular phone verification is claimed.

| Frozen English holdout: 18 queries | Vector retrieval | With reranking |
|---|---:|---:|
| Hit@3 | 100% | 100% |
| Recall@3 | 92.1% | 92.1% |
| MRR@3 | 0.963 | 1.000 |

Reranking remains disabled because the development-selection rule was not met.
These corpus-derived questions are smoke evaluation, not independent seller-data
or Chinese-language validation. Reproduce collection/index/evaluation using the
[RAG service commands](../services/rag/README.md).

## Vision baseline and architecture choice

The public Figshare archive contains 520 images. Review, conflict quarantine
and deduplication retain **391**: **274 train / 59 validation / 58 test**. Known
candidate groups, file hashes and decoded-pixel hashes do not overlap across
partitions. Device identities are unverified, so complete leakage independence
is not claimed.

The ImageNet ResNet-18 backbone and batch-normalization state remain frozen;
a 512-to-2 head is trained. The delivered run selected epoch 7 and threshold
0.5 using validation. [Dataset attribution, preprocessing, hyperparameters,
per-class results and error analysis](vision_baseline.md) are the experiment reference.

| Model | Validation macro F1 | Test accuracy | Test macro F1 |
|---|---:|---:|---:|
| ResNet-18 frozen features + head | **0.9820** | 91.38% | 0.9034 |
| MobileNetV3-Small frozen features + head | 0.9439 | **94.83%** | **0.9434** |
| Train-majority reference | — | 62.07% | 0.3830 |

MobileNet used the same split/preprocessing/training protocol and is smaller and
faster on the measured CPU setup. The predeclared validation-first decision
retains ResNet; MobileNet's better test result is reported without selecting on
it. This one-seed, small mixed-domain dataset establishes a baseline, not
production accuracy on seller photos.

Evidence: [ResNet training](../artifacts/vision/resnet18-head-v2/training.json),
[evaluation](../artifacts/vision/resnet18-head-v2/evaluation.json),
[byte-identical reproduction](../artifacts/vision/resnet18-head-v2/reproduction.json),
and [architecture comparison](../artifacts/vision/comparison-v1/comparison.json).

## Working application demonstration

The six-page app supports buyer profiles, eBay/manual/demo inputs, persisted
photo runs, evidence correction, manual sends/replies and removal. Each inspection
shows the profile/revision it used. Readings are displayed before qualification;
raw OCR alone cannot meet an offered-unit requirement. Screen-model outputs
remain provisional until an adequate human front-screen review.

For a demonstration, add **Battery conversation: compare seller replies**, record
a labelled simulated send, and try its 92%, 87%, conflicting, unreadable or
sample-phone reply. Real OCR plus evidence rules changes the result; the app
does not substitute preset assessments. See the [walkthrough and expected branches](app_workflow.md#quick-demo-and-seller-reply-branches).

![Recorded battery evidence demonstration](figures/ms2/battery_supported.png)

The recording/screenshots use staged conversations and synthetic battery images;
Vision/RAG execute real components. The selected-listing Browse adapter is live
read-only functionality; autonomous discovery and messaging are not implemented.

## Data versioning, recovery and verification

**`ms2-data-v1`** is a 1,383-file private DVC/GCS release containing raw listing/image
inputs, retained/processed images, frozen splits, RAG chunks/vectors/Qdrant
snapshot and model versions. Git holds small metadata and DVC pointers.
Full runtime profiles/conversations have a separate private backup. Source bytes
and historical evidence are preserved.

The [recovery runbook](data_versioning.md) defines release download/publication,
SQLite restore into a new volume, Qdrant native-snapshot/saved-vector recovery,
and validated model activation/rollback. Its linked reports prove an empty-cache
GCS release download, independent private backup download, API image/history/profile
serving after restore and restart, and matching retrieval after both Qdrant paths.

[Recorded October 19 verification](evidence/ms2/verification.json) reports 309 tests:
308 passed, one opt-in original-photo test skipped. Following the test-layout
reorganization, service suites, all 21 real RAG tests and the 261-test shared
workflow suite passed; 19 infrastructure checks passed in an isolated staged
checkout. Do not count overlapping suites as independent quality measurements.

The complete cold-start runner passed on October 14 at historical runtime commit
[`6ede0f8`](https://github.com/jackwu-beep/InspectBeforeBuy/commit/6ede0f82db6fcf32f9cfbc2da2e24139375eac26).
It was **not repeated for the latest working tree**. Before submission, commit
new/moved files, run `make ms2-check` on the final checkout, and retain the terminal
log plus a small actual sample input/output artifact. Local `test/output/` logs
are ignored and are not automatically handed in.

Next: independently reviewed seller-photo evaluation, bounded LLM extraction
comparison and a labelled gap/request evaluation set. Search/agents, messaging,
pricing, MCP, cloud orchestration and larger quality claims remain later work;
see [remaining architecture work](architecture.md#remaining-work).
