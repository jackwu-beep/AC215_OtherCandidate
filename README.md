# InspectBeforeBuy

**[Watch the MS2 demo](https://drive.google.com/file/d/1Hx6BJobbJMSl_5s36BcrgkFZJZN-FGgg/view?usp=sharing)**

We use listing text, phone photos and seller replies to check used iPhone
listings against buyer requirements. The app keeps seller claims, image
observations and general guidance separate, with their sources and history.

Harvard AC215 project · current branch: `milestone2`.

[Milestone 2 report](docs/InspectBeforeBuy_MS2.md) — pipeline, data versions,
model results and end-to-end evidence.

## Current scope

| Milestone step | Implemented |
| --- | --- |
| MS2 Step01 | Docker Compose infrastructure, isolated service dependencies, pinned images, health endpoints, App/API communication and Tesseract setup |
| MS2 Step02 | Shared Pydantic contracts, 15 generated JSON schemas, source integrity checks, synthetic fixtures and regression tests |
| Vision data and baseline | Pinned Figshare v1 archive, 391 retained images, grouped train/validation/test split, shared preprocessing and a trained ResNet-18 classifier head |
| RAG ingestion and retrieval | Seven frozen Apple articles plus four eBay condition/parts sources, scoped retrieval, real embeddings, persistent Qdrant and optional reranking; native and Docker server checks passed |
| Seller tracking MVP | Registry-based gap selection, manual request/reply tracking, real settings OCR, image association, reassessment, history and a multi-seller Streamlit board |
| Post-MS2 eBay import | Paste a listing URL, preview its attributes/photos, select an exact variant and confirm import into the existing board; [setup and API](docs/ebay_import.md) |

The merged tracking implementation passed Docker acceptance on Apple Silicon
on 2026-10-14, including source hashes, locks, indexing, recall, OCR, model tests,
App/API interaction and restart persistence. `make ms2-check` also passed from
empty model/application storage on 2026-10-14 and cleaned its isolated resources.
The local tracking loop runs with rule extraction and manual seller interactions.
Optional DeepSeek extraction is wired but has not been tested with credentials.
The post-MS2 URL importer uses eBay's read-only Browse API. Automated messaging,
LLM planning, ranking and price evaluation remain future work. The system does not independently verify a physical device. The older synthetic contract fixtures remain
hand-authored expected outputs, separate from the executable tracking tests.

## Services

| Service | Role in the skeleton |
| --- | --- |
| `app` | Streamlit UI, connects to API |
| `api` | FastAPI, typed tracking inputs, SQLite history, rules, Tesseract and retrieval gateway |
| `rag` | CPU retrieval service with frozen models and Qdrant |
| `vision` | CPU screen-crack inference using a frozen ResNet-18 backbone and trained classifier head |
| `qdrant` | Vector database with a persistent named volume |

## Run locally

Install Docker Desktop or Docker Engine with Compose v2.24+, and start Docker.
The host scripts require Python 3.11+. Run from the repository root:

```bash
git clone --branch milestone2 https://github.com/jackwu-beep/InspectBeforeBuy.git
cd InspectBeforeBuy
```

Copy `.env.example` to `.env` only if `.env` does not already exist. No LLM API
key is required for the rules-based tracking loop.

```bash
make run
```

This builds the four service images sequentially for the host architecture,
imports the frozen corpus, downloads checksum-pinned RAG/Vision models, prepares
the server Qdrant index, and waits for the app and backends. It then prints a
real retrieval response and a Vision response for a bundled photo. These checks
are read-only. The supplied classifier head is reused, not retrained.

First use needs network access for container images and public models. Later
runs reuse verified assets and the index. Build cache remains enabled. To reuse
images already built from the same source, run
`python3 scripts/run_pipeline.py --skip-build`. Normal startup leaves services
running and preserves tracking/Qdrant volumes. It writes no test report.

Open [App](http://localhost:8501) and select **Check API connection**.
For ready-to-use examples, choose **Add listing → Demo** and click **Add demo
listing**. Start with the battery conversation to try example seller replies and
compare before/after findings. See [app testing](docs/app_testing.md) for the cases, demo removal
and the commands to refresh API/App after development changes.
The [API health endpoint](http://localhost:8000/health) reports process health.

For native Apple Silicon development without Docker socket access, sync the
four service environments, then start App/API/RAG/Vision together:

```bash
uv sync --project services/api --frozen --python 3.11
uv sync --project services/app --frozen --python 3.11
uv sync --project services/rag --frozen --python 3.11
uv sync --project services/vision --frozen --python 3.11
make native-run
```

This requires the installed models/corpus, a native Qdrant index prepared with
`services/rag/.venv/bin/python scripts/rag.py index --local`, and native `tesseract`.
The runner binds to loopback, loads permitted settings from `.env`, saves logs
under `data/runtime/logs/`, uses the local index in ignored
`data/cache/qdrant_native/`, and preserves records in ignored `data/runtime/`.
Use **Add a listing**, set buyer requirements, review the draft, copy it to eBay,
and record the send. Enter the seller's reply and classify each uploaded image's
view and association. Demo data uses explicitly labelled simulated sends.
The board tracks several sellers and marks overdue requests `NO_REPLY` when
refreshed; it does not poll eBay. At most one follow-up is allowed.

```bash
make agent-check
```

The check runs policy/integrity regressions and then real local API/RAG processes,
Tesseract on generated settings images, Streamlit interactions, and restart
persistence. Seller/listing data is simulated. This is a local workflow acceptance
check, not a live seller or LLM quality benchmark. Results stay in
`test/output/agent-e2e/report.json`. For profile-aware App shortcuts, real
OCR/Vision calls and restart checks, run `make profile-fixes-check` with the
installed native environments/assets. It prints results and removes its
temporary data and logs. See [app testing](docs/app_testing.md).
Run Docker acceptance after rebuilding the current branch; an earlier Docker
report does not verify newer source changes. Live eBay messaging and
credentialed DeepSeek calls are outside these checks.

For MS2 reproduction from empty application/model storage:

```bash
make ms2-check
```

This copies the current tracked working files to a temporary directory, including
the new runner files during development. It copies no `.env`, local environments,
raw training data, model cache or runtime databases. It uses a unique Compose
project and dynamically assigned loopback ports. It checks first startup,
repeat startup, RAG recall, containerized image ingestion/preprocessing,
head-training reproduction and evaluation, App conversations, OCR/Vision reply
analysis, and persistence after API/Qdrant/RAG restart. Its files, containers,
volumes and generated project image tags are removed at exit. Shared BuildKit
cache is retained. Results print to the terminal; there is no permanent report.
Docker and network access are required. This tests the workflow with staged
listings/replies, not live eBay or LLM quality.

The existing-stack acceptance command remains available:

```bash
make docker-check
```

This builds native images one service at a time to limit peak export disk usage,
populates the server Qdrant index, checks current
running source hashes, health/locks, container tests, App/API/RAG communication,
the manual/demo request/reply/OCR loop, and named-volume persistence after API
container recreation and retrieval restart. It requires installed corpus/model
files and Docker daemon access. It adds explicitly labelled demo records and
preserves existing volumes. Reports print to the terminal; temporary logs and
intermediate test files are removed at exit.
After a successful build, `python3 -m test.check_docker --skip-build` reuses the
images and still checks current source hashes, locks, and the complete runtime
flow. `python3 -m test.clean_docker` previews obsolete project images and stopped
project containers that reference them; `--apply` executes that plan. It preserves
tagged images, running containers, all volumes, and other projects.

```bash
make infra-logs
make infra-down
```

`infra-down` preserves Qdrant data. `make infra-up` rebuilds and starts services
when needed.

## Dependency environments

Each Python service has its own `pyproject.toml` and `uv.lock`, targeting Python
3.11. Dockerfiles pin the base images and uv **0.12.23**. A shared course virtual
environment is not required to run or validate the containers.

For optional native development, use uv matching `.uv-version`:

```bash
make lock-check
uv sync --project services/api --locked
```

Repeat `uv sync` for each service being developed. A different host uv version
can affect native dependency commands; Docker uses its own pinned uv version.
Native macOS ML locks target Apple Silicon. Intel Macs should use Docker.

## Repository layout

| Path | Contents |
| --- | --- |
| `services/` | API, App, RAG and Vision service code, Dockerfiles and lockfiles |
| `contracts/` | Shared models, generated schemas and source validation |
| `config/` | Shared configuration and image pins |
| `scripts/` | Native image build and schema generation |
| `test/` | Tests, validation commands and synthetic fixtures |
| `test/output/` | Local reports, logs and temporary test environments; Git-ignored |
| `data/` | Reserved corpus and provenance directories |
| `artifacts/vision/` | Trained classifier head, model metadata, evaluation and reproduction reports |
| `docs/` | Local and GCP setup instructions |

Secrets, `.env`, raw training datasets, caches, local environments and full model
checkpoints are ignored by Git. The frozen `iphone_guidance_v2` public document
snapshots and cleaned text are tracked. Docker contexts also exclude secrets, tests and
training assets. Small synthetic fixtures remain versioned under `test/fixtures/`.

See [setup](docs/setup.md), [GCP setup](docs/gcp.md),
[contract semantics](contracts/README.md), and [image pins](config/images.lock.json).

## Public vision dataset

```bash
make data-install
make data-audit
```

`data-install` uses the Vision container to fetch the pinned
Figshare v1 archive, verify SHA-256/MD5 and safely extract it. Cached files are
validated on every run. `data-audit` uses the Vision container and requires
Docker access. Source and sample manifests are in `data/manifests/`; raw files
are Git-ignored under `data/raw/`. Reports and contact sheets go to `test/output/`.

The package contains 520 readable images (257 cracked, 263 not cracked).
The local audit found two exact duplicate groups crossing the publisher's
splits, and visual inspection found back-view images in the negative class.
The publisher's split has not been accepted for training. The initial local
audit used Pillow 12.0.0; container auditing is a separate check.

Dataset attribution: Ogechi Chiama and Swathi Ganesan,
[Smartphone Screen Damage Detection, version 1](https://doi.org/10.25421/yorksj.29108471.v1),
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The archive is preserved;
the audit adds hashes, label mappings and duplicate candidates without changing
the original images. Published package licensing is recorded; per-image
provenance and suitability still require review.

## RAG ingestion and retrieval

No LLM key is needed for this stage. The active `iphone_guidance_v2` corpus
contains seven frozen English Apple Support articles and four eBay sources:
phone condition definitions, phone listing disclosures/photos, official
Refurbished program membership/warranty, and the cellphone grading PDF linked
from Seller Center. Existing Apple snapshots are reused without re-fetching.
Software licensing and price prediction are outside the current iPhone scope.
`config/rag_sources.json` selects sources; `data/manifests/` records source URLs,
fetch dates, raw/cleaned hashes, fixed model revisions and index configuration.
The eleven frozen HTML/PDF snapshots in `data/corpus/raw/iphone_guidance_v2/`
and cleaned `sections.jsonl`/`chunks.jsonl` in `data/processed/iphone_guidance_v2/`
are tracked so a clone includes the exact corpus used for acceptance. Model
weights, embedding arrays and database storage remain local and Git-ignored.
Collection reuses hash-verified snapshots and rejects changed live pages for an
existing corpus version. Download the pinned models and rebuild vectors/indexes
with the commands below.

With Docker running, import data and download the public models, then run the
container acceptance command:

```bash
make rag-import
make rag-models
make rag-check
```

`rag-check` builds RAG/API, indexes twice, verifies stored vectors and provenance,
evaluates recall, tests API → RAG communication and repeats checks after a
Qdrant/RAG restart. `make rag-index` and `make rag-eval` run those stages
individually. Reports stay under `test/output/`. The service mounts `data/`
read-only; Qdrant server data stays in its persistent Compose volume.
`/health` reports process health; `/ready` returns 503 when the retrieval index
is missing or fails verification.

For native development in the RAG service's own locked Python 3.11 environment:

```bash
uv sync --project services/rag --locked
services/rag/.venv/bin/python scripts/rag.py collect
services/rag/.venv/bin/python scripts/rag.py models
services/rag/.venv/bin/python scripts/rag.py index --local
services/rag/.venv/bin/python scripts/rag.py eval --local
RAG_INTEGRATION=1 services/rag/.venv/bin/python -m unittest test.test_rag -v
```

`--local` uses Qdrant client's persistent local backend under `test/output/`;
it does not validate the Qdrant server container. The current native run used
host uv 0.9.25 with `sync --frozen`; lockfiles were unchanged and installed RAG
packages matched the lock. The preferred uv version remains 0.12.23.

The v2 index has 80 sections and 102 overlapping chunks. Each embedding input
includes the article title and section heading; the longest is 217 tokens,
below MiniLM's 256-token limit. Embeddings are normalized 384-dimensional
vectors searched with cosine similarity. Public model revisions and downloaded
file hashes are fixed in `rag_models_v1.json`.

The v2 benchmark freezes 18 development and 18 holdout questions before retrieval.
It retains the original 20 Apple questions unchanged and adds 16 scoped eBay
questions. The original v1 corpus, benchmark and manifests remain available.
Vector search supplies the same top-20 chunk pool to both modes, which return
three distinct sections. Hit@3 means at least one relevant section; Recall@3/20
counts recovered relevant sections, with duplicate chunks counted once. Recall
is averaged per question.

| Native v2 English holdout, 18 queries | Baseline | Reranked |
| --- | --- | --- |
| Hit@3 | 100% (18/18) | 100% (18/18) |
| Recall@3 | 92.1% | 92.1% |
| Candidate Recall@20 | 96.3% | 96.3% |
| MRR@3 | 0.963 | 1.000 |
| Warm CPU median query time, first v2 run | 4.4 ms | 158.2 ms |

The default remains baseline: the development set showed no MRR improvement,
so reranking did not meet the frozen enablement rule. Holdout results were not
used to choose the default. This small corpus-derived English benchmark is a
smoke check, not independent human evaluation or validation for Chinese queries.
Reranking cannot recover relevant sections missing from the candidate pool.

Call `POST /retrieve` on API (port 8000) with
`{"query":"How do I check carrier lock?","top_k":3,"rerank":true}`.
Omit `rerank` to use the frozen default. Responses include text, source URL,
section/chunk IDs, character offsets and index provenance. `vector_score` is
cosine similarity; `rerank_score` is a separate cross-encoder logit. Neither is
confidence. Retrieved material has `evidence_scope: general_guidance_only` and
cannot establish the condition of a particular seller's device.


Example from the accepted Docker run, abbreviated to the retrieved context:

```json
{
  "input": {"query": "How do I check carrier lock?", "top_k": 3},
  "output": {
    "evidence_scope": "general_guidance_only",
    "results": [{
      "section_id": "carrier_unlock:overview",
      "source_url": "https://support.apple.com/en-us/109316",
      "text": "Your iPhone might be locked to your carrier. Unlocking your iPhone means that you can use it with different carriers."
    }]
  }
}
```

The full response has three passages and their hashes, offsets, model revision
and index hash. `make run` prints that response without saving a report.


### eBay source scope and table ingestion

| Source | Selected material | Scope |
| --- | --- | --- |
| [Item condition by category](https://www.ebay.com/help/selling/listings/creating-managing-listings/item-conditions?id=4765) | Cellphone Used, Open box and For parts definitions; unrelated category definitions excluded | US, cellphones, selected condition |
| [Perfect cellphone listing](https://www.ebay.com/sellercenter/listings/perfect-cell-phone-listing) | Item specifics, modification/battery/defect disclosure and photos | US, cellphones; seller guidance |
| [eBay Refurbished](https://pages.ebay.com/refurbished/) | Official program versus Seller Refurbished; warranty terms | US; program membership must be established from the listing |
| [Phone grading PDF](https://ir.ebaystatic.com/cr/v/c01/Refurb_Grading_Criteria_Q2-2025_05.23.24_US.pdf) | Cellphone battery/parts/function criteria on page 5 and appearance summary on page 6 | US, cellphones, official eBay Refurbished, specific grade |

PDF cells are visually reviewed and normalized per grade, rather than flattened
across columns. Import rejects any PDF whose SHA-256 differs from the reviewed
edition. Records preserve the page, edition, raw hash, scope and structured
battery/parts criteria. The source's term is `battery life`; we do not silently
substitute a measurement procedure or infer a particular device's capacity.
The current Seller Center-linked table specifies Certified 100% with a new
battery/OEM parts, Excellent 85%, Very Good 85%, and Good 80%; the latter three
permit non-OEM parts. Other official PDFs can contain different values, so
mixing editions is prohibited. New editions require visual review and a new
corpus version. Detailed cosmetic limits still require the linked page-6 table;
the current appearance summary cannot classify arbitrary scratch sizes.

`POST /retrieve` accepts optional scope filters. For example:

```json
{
  "query": "What battery life and OEM parts requirements apply?",
  "scope": {
    "publisher": "ebay",
    "marketplace": "US",
    "category": "cellphones",
    "program": "ebay_refurbished",
    "condition_grade": "very_good"
  }
}
```

Refurbished-grade filters require explicit program scope. Unknown filters or
unsupported markets return 422. Generic passages may accompany matching
criteria; grade-specific passages from another grade are excluded. A Used
scope cannot retrieve a refurbished battery minimum. The Agent must establish
program membership and grade before using those filters; a title adjective
alone does not establish membership. Every returned passage remains general
guidance, never evidence that a seller's device passed a test.

The four grade thresholds, Used/refurbished separation, challenge-page rejection,
PDF edition integrity, scoped HTTP retrieval and persisted index restart are
covered by native tests. Eight eBay holdout questions achieved Hit@3 and
Recall@3 of 100% in both modes; they are corpus-derived smoke cases, not
independent product evaluation. Tests and reports stay in `test/`.
Scope tests supply the market/program/grade explicitly; they do not validate
automatic classification of a real listing's program membership.

## Vision baseline

A trained ResNet-18 screen-crack head is available in the app's **Screen crack
model preview**. It reports findings for an uploaded front-screen image and
keeps uncalibrated scores and model hashes visible. The held-out dataset result
is 91.4% accuracy / 0.903 macro F1 on 58 images; the public data has domain bias
and unknown device identities. Listing/reply front photos also produce stored,
provisional model observations. Screen requirements still need explicit human
review. See [the Vision runbook](docs/vision_baseline.md) for upload examples, data
review, training, evaluation, limitations and artifact locations, and the
[MS2 branch handoff](docs/ms2_status.md) for completed work and remaining integration.

```sh
make vision-models
docker compose build vision api app
docker compose up -d --no-deps --no-build --wait vision api app
make vision-check
make vision-smoke
```

`make train` creates an experiment and refuses to overwrite one. The supplied
checkpoint is already trained; `make evaluate` evaluates it. Use a fresh run ID
(`make train VISION_ARGS='--run-id resnet18-head-my-run'`) for a reproduction.

## Agent evidence loop — local MVP and remaining design

API coordinates a persisted, deterministic tracking loop. The shared
`config/field_registry_v1.json` supplies field definitions and request templates;
the planner supplies buyer predicates and capability gates. Initial and reply
images use real Tesseract for applicable settings views. Eligible front photos
produce stored Vision predictions; human review is required for a definitive
screen result. The standalone image preview remains available. Rule extraction preserves
source quotes/spans; optional DeepSeek output passes the same validation and
falls back to rules on failure. Templates generate drafts without an LLM call.
Live eBay adapters and the broader quality evaluation below remain future work.

### 1. Detect decision-relevant gaps

A missing field is not automatically a seller question. Each candidate must
be tied to a buyer decision, a minimum useful answer and a feasible response
path. Use a versioned field/evidence registry, not an LLM-generated checklist.
Each registry entry defines applicability, normalization, buyer predicates,
observable artifacts, evidence limits, capability prerequisites, effort tier
and fallback. RAG explains standards and possible evidence; it does not prove
that a seller can access a device or owns repair records.

The detector runs five gates:

1. **Resolve locally first.** Inspect item specifics, selected variant,
   description, policies and relevant existing images. Extract quoted claims
   and normalize values/ranges without inventing missing data. Run targeted
   OCR when an existing image could answer a relevant question; retrieve
   scoped guidance only for unresolved standard/evidence interpretation.
   Extraction/tool failures are internal issues, not reasons to ask the seller
   to repeat information already published.
2. **Tie the uncertainty to a buyer goal.** Separate hard requirements, soft
   preferences and allowed repair/price trade-offs. Default usability checks
   must be visible to the buyer; do not require every phone feature to be
   tested. A vague user preference routes to the buyer, not the seller.
3. **Test whether an answer could change the decision.** Write two plausible
   answers and their different outcomes. For example, 82% versus 94% changes
   a >=90% battery requirement. If all supported interpretations yield the
   same action, suppress the question unless that confirmation was explicitly
   requested. An admitted hard failure can justify declining the listing
   without further questions; this is a decision based on a seller statement,
   not verification of the device. For valuation, name the comparable group
   or permitted repair trade-off affected, without inventing dollar penalties
   or information-gain probabilities.
4. **Classify and route the gap.** Preserve current evidence, field/unit/time,
   decision blocked and minimum adequate answer. Lookup missing platform
   metadata first. Missing buyer preference routes to the buyer; tool errors
   route to retry/error. Neither is a seller gap.
5. **Check askability.** Select the least burdensome adequate response path
   using explicit seller access/dispatch context and field applicability.
   Infeasible paths stay unknown with a reason; no request is a valid result.

| Gap type | Trigger | First response |
| --- | --- | --- |
| `MISSING_VALUE` | Critical value absent or vague, e.g. “good battery” | Ask for value/range or dispatch minimum |
| `MISSING_SUPPORT` | Material claim exists but buyer's evidence requirement is unmet | Ask for a feasible relevant artifact; not every claim requires a photo |
| `CONFLICT` | Comparable statements/observations disagree for same unit, property and time | One targeted clarification; resolve unit/time ambiguity before declaring a conflict |
| `AMBIGUOUS_UNIT` | Stock/sample image, unclear variant, unassigned inventory or unrelated reply image | Establish single-unit versus batch/dispatch scope first |
| `APPLICABILITY_UNKNOWN` | Program/grade/model/OS scope unresolved | Check authoritative metadata; do not apply guessed thresholds |
| `UNREADABLE_EVIDENCE` | Relevant artifact remains unusable after permitted OCR/crop processing | Request a clearer version of that exact view if still critical |
| `INTERNAL_FAILURE` | Invalid extraction or unavailable tool/model | Retry/disclose limitation; do not manufacture a seller question |

Each buyer predicate also carries an explicit evidence expectation:
`seller_statement`, `observable_artifact`, or `existing_record`. Listing
terms such as included accessories are declarative; positive device-condition
claims on hard requirements default to seeking low-effort observable support
where applicable, with that default visible and overridable by the buyer.
Unavailable support remains unknown and is not repeatedly demanded. A known
negative seller statement can exclude a listing without falsely verifying it.
Do not silently switch evidence expectations after receiving a reply.

The fact ledger separates listing fields, quoted seller statements, image
observations and standards, with source/time/unit association. Planned gap
records add `buyer_goal_id`, `decision_impact`, `counterfactual_outcomes`,
`minimum_answer`, `evidence_options`, `capability_status`, `effort_tier`,
`priority`, `route`, and `suppression_reason`. Suppressed/deferred gaps remain
visible for audit, and an empty draft is valid.

### 2. Decide what the seller can actually provide

Capability is field-specific: `available`, `conditional`, `unavailable`, or
`unknown`, backed by explicit statements or supplied artifacts. A listing
alone does not prove current physical access. Unknown low-effort actions can
be requested conditionally once; unknown high-effort actions are suppressed.
Known unavailable actions never enter a draft. A sealed device or a phone
explicitly unable to power on has no routine settings-photo path; physical
access alone is insufficient. Do not request unsealing or a repair just to
obtain proof. Willingness is separate from
capability; infer neither from seller rating, shop size or polished listings.
Check model/OS eligibility before asking for a settings page.

| Decision field | Reasonable request | Capability gate / fallback | Never assume |
| --- | --- | --- | --- |
| Battery meets buyer minimum | Current capacity; relevant settings photo if accessible | Access to powered-on offered unit; for unassigned inventory ask dispatch minimum instead | Seller can photograph the specific future shipment |
| Exterior damage | Close-up of missing relevant surface/corners | Physical access; use existing views first | Front photo proves the back intact or seller can technically classify cracks |
| Carrier/network compatibility | Known carrier/lock status; applicable About/settings image if accessible | Device/menu access; otherwise written selected-variant guarantee | Carrier unlock proves no account lock, financing obligation or blacklist |
| Account/Activation Lock concern | Known setup/account-lock state; existing relevant screen photo | Actual buyer concern or listing trigger; accessible relevant state | Seller must erase a personal phone, reveal credentials or complete buyer activation |
| Replaced screen/battery | Known replacement details; supported Parts and Service History page if accessible | Model/OS support; request records only if seller says they have them | Complete pre-ownership repair history, receipts or proof every part is original |
| Specific function defect | Direct confirmation; existing diagnostic or simple user-level check if willing | Relevant feature, accessible unit, non-destructive routine action | “Fully working” is a test report or seller can run specialist diagnostics |
| Program/grade/warranty | Listing badge/condition/policy lookup; clarify ambiguous seller coverage | Platform metadata first | Buyer can demand OEM authorization certificates |
| Batch/random dispatch | Selected option's minimum condition/battery/function guarantee and remedy | Dispatch policy; unit proof only if seller can reserve an actual unit | Sample photo measures all stock or the eventual shipped unit |

Do not default to disassembly, internal-water-damage inspection, full repair
history, certified reports, original purchase receipts or proof of future
battery life. If the buyer requires an unavailable verification, explain the
limit and keep it unknown. Ask for an existing record only when availability
is established; absence of records alone does not imply a defect.

Evidence requests have different purposes:

- **Declaration:** clarifies what seller knows, promises, includes or will
  ship. It updates seller-reported facts, not verified device facts.
- **Observable artifact:** supports what the image actually shows; preserve
  image quality and unit-association limits, without forensic authenticity claims.
- **Existing record:** supports its documented unit, scope and date, not an
  entire repair history. Repeated statements/images are not independent proof.

### 3. Select and validate the questions

Prioritize with rules rather than an uncalibrated numerical information-gain
score: `P0` blocks a hard requirement; `P1` affects an allowed price/repair
trade-off or material condition discrepancy; `P2` is optional background and
excluded by default. Within priority, prefer fewer/less burdensome artifacts
that resolve more relevant gaps, then the buyer's stated ordering. Shared
settings evidence can cover multiple applicable fields without requesting
unnecessary views.

Start with at most three concise asks and two ordinary photo/settings views.
This is a provisional UX budget, not an eBay limit. Extra critical gaps remain
in a visible backlog. A known hard disqualifier can stop outreach. Do not
repeat answered questions or request known unavailable evidence. At most one
follow-up addresses still-critical feasible gaps; refusal/confirmed inability
closes that path while retaining the uncertainty.

The LLM receives selected gap IDs, approved evidence options, source context
and budget; it returns `question_id`, `gap_ids`, `text`, `requested_artifact`,
`fallback`, and `unit_scope`. A deterministic validator enforces active-gap
coverage, capability prerequisites, artifact allowlist, effort/budget limits,
no invented context and no duplicate asks. Reject invalid output; allow one
repair attempt, then use a versioned plain-language template. The LLM can
phrase requests but cannot add fields, requirements or tool calls.

Examples:

- Single unit, capacity absent, buyer requires >=90%: “What maximum capacity
  does this phone show? If you can access it, could you send a photo of the
  Battery Health page?” A text-only answer remains seller-reported.
- Random-dispatch inventory: “For this selected option, what minimum battery
  capacity do you guarantee for the phone that will ship?” Do not demand an
  unselected unit's screenshot or label the guarantee a device measurement.
- Replacement screen, no records: ask known replacement details and an
  applicable settings page only if accessible; do not repeat a receipt request
  or demand a professional authenticity certificate.

### 4. Tool orchestration

The following are logical interfaces; implemented HTTP routes use `/trackers`.
Pure policy functions stay tested ordinary code. API owns the state, typed
arguments, tool allowlist, budgets, persistence and retry decisions.

| Interface | Inputs -> outputs | Call condition | Current availability |
| --- | --- | --- | --- |
| `read_listing_snapshot` | Item/variant -> immutable fields, sources and images | Initial input or changed variant | Manual snapshot/hash implemented; live Browse adapter pending |
| `extract_claims` | Source text + registry -> typed values, exact quotes/spans, ambiguity | New listing/reply text only | Rules implemented; optional DeepSeek adapter awaits credential testing |
| `inspect_image` | Image + target/view -> OCR observations or visual abstention | Supplied settings images; bounded by count | Tesseract and trained ResNet-18 run on listing/reply attachments; hashes and model versions retained; screen judgment requires human review |
| `retrieve_guidance` | Interpretation question + established scope -> passages/provenance | Unresolved interpretation/standard; cache by query/scope/index | Existing `POST /retrieve`; English checked |
| `evaluate_requirements` | Fact ledger + buyer predicates -> results/candidate gaps | After validated claims/observations | Implemented; RAG guidance is shown separately, not automatic condition certification |
| `assess_askability` | Gap + explicit access/dispatch context -> capability/evidence options | Before selection | Implemented registry/rules; unknown access stays conditional |
| `select_requests` | Gaps + capabilities/budget -> selected/deferred/suppressed asks | Relevant revision only | Implemented deterministic selection |
| `draft_and_validate` | Approved asks -> bounded template draft | After selection | Implemented shared templates; no LLM drafting |
| `send_request` / `receive_reply` | Confirmed manual send / supplied reply -> events and attachments | Explicit confirmation; matching current request | Manual/demo mode implemented; Message API adapter pending |
| `reassess_revision` | New events + prior ledger -> findings/gaps/change explanation | New valid events only | Implemented SQLite revisions, idempotency and concurrency guards |

Order: snapshot -> claim extraction/targeted image inspection -> optional
scoped RAG -> requirement evaluation -> decision-change gate -> askability ->
selection -> draft validation -> review/send. Independent read-only calls can
run concurrently once inputs exist; dependent judgments and mutations stay
ordered. Do not use repeated LLM calls for simple numeric comparisons. Use
controlled English retrieval vocabulary initially; Chinese retrieval is not
validated.

Without a trained Vision model, return unavailable/abstain and route a relevant
photo for buyer inspection; never claim automatic crack detection. Missing
tools do not justify unrelated questions. Tool-call caps and dependency retry
limits belong to job configuration; exhaustion returns partial analysis with
errors, not invented findings. On a reply, recompute only affected fields and
run the same gates before any follow-up, rather than restarting outreach.

Provisional per-revision execution budgets, to be adjusted using pilot data:

- One optional claim extraction call for new text; deterministic fields are
  parsed first. Failed output retains rules; no repair call in the MVP.
- Inspect at most four decision-relevant existing images initially and two
  requested images on a reply. Each gets one OCR pass. A targeted crop/rotation
  retry and a background image backlog are not implemented.
- At most three distinct RAG interpretation questions, top three passages each;
  reuse applicable retrieved standards across fields and retain baseline ranking.
- Drafts use validated registry templates; no model drafting call.
- External calls have timeouts and explicit errors. Delivery reconciliation
  and external retry scheduling belong to the future live adapter.
- One initial seller message and at most one follow-up. Planned polling starts
  at 15-minute intervals while awaiting a reply, with a configurable 48-hour
  default deadline. The current MVP records manual sends and checks the deadline
  on list refresh; background polling and a scheduler are not implemented.
  These are application defaults, not eBay service limits or seller obligations.

An ambiguous unit/context is not resolved by repeated tool calls: when no
local source can answer it, choose the feasible clarification or stop with
unknown. Without matched price data, the planner must not claim that a part
question has a quantified price benefit.

### Pipeline and state transitions

The stage names below describe the target live adapter. Current persisted UI
statuses are `DRAFT_READY`, `AWAITING_REPLY`, `NO_REPLY`, `REVIEW_READY`,
`UNRESOLVED`, `DECLARED_UNSUITABLE`, `REQUIREMENT_UNMET`, and `LISTING_UNAVAILABLE`. Reply analysis runs in the
request and commits a revision atomically; there is no background job queue.
Changing a variant or buyer requirements invalidates old drafts; changing a
variant also clears active facts while preserving the original snapshot/history.

| Stage/state | Input and operation | Persisted output and transition |
| --- | --- | --- |
| `INGESTED` | Snapshot the listing, item specifics, selected variant, seller, images and buyer requirements. Preserve raw source hashes and timestamps. | Immutable listing revision; extraction job |
| `ANALYZED` | Build the ledger, resolve locally, evaluate buyer predicates and apply decision-change/gap gates. | Candidate and suppressed gaps with reasons; no-request is valid |
| `REQUEST_DRAFTED` | Assess field-level capability, select feasible asks under budget, then draft and validate. | Target/variant, approved evidence options, covered gap IDs, fallback and deferred gaps |
| `AWAITING_REPLY` | Send only after the buyer has authorized the concrete request or enabled outreach within a defined scope. Save the provider message/conversation IDs. | Send result and deadline; permission failure stays unsent and offers manual copy/upload |
| `REPLY_RECEIVED` | Fetch text and attachments; validate sender/conversation/item association. Deduplicate messages and hash originals. | Append reply event and attachments; queue analysis |
| `REASSESSED` | Extract new claims; OCR readable settings and inspect relevant photos. Recompute affected judgments against existing evidence and applicable standards. | New bundle revision, parent reference and explicit before/after changes; unresolved gaps may produce one follow-up draft |
| `CLOSED` / `WAIT_EXPIRED` | Close when the user stops or decision-critical questions are resolved; deadline expiry records no response. | Remaining unknowns and reasons preserved; no fabricated answer or repeated sending |

Persist state before external calls. A request uses an idempotency key derived
from listing revision, seller, variant and question set. If sending times out,
mark delivery uncertain and reconcile against provider messages before any
retry; never blindly resend. Duplicate reply delivery must not create another
revision. Restart resumes a saved state and does not send another question.
Use explicit retry limits, a configurable deadline and a default maximum of
one follow-up draft. Authentication/rate-limit failures are service errors,
not judgments about seller honesty. Listings, replies and retrieved passages
are untrusted input and cannot grant tool permissions or change the pipeline.

### Evidence and judgment rules

Maintain three distinct outputs:

- **Claim assessment:** whether a seller statement is supported, conflicting or
  unknown, with evidence IDs and the scope of that conclusion.
- **Buyer requirement:** met, unmet or unknown; a missing seller claim does not
  prevent checking a requirement once suitable evidence exists.
- **Condition assessment:** whether the disclosed/observed facts are consistent
  with an applicable condition standard. A policy mismatch is not proof of fraud.

A seller's reply is another seller statement, not independent confirmation.
OCR produces an image observation; a screenshot must not become a verified
attribute of the offered device without an established association. Store
`association_status` separately from message provenance, including whether the
image is claimed to show this unit, linked to a unit, or unresolved. A message
referencing a listing does not prove that its image depicts that particular
unit. Batch listings require confirmation of the actual unit that will ship.
Repeated screenshots of one source are not independent evidence.

Missing, unreadable, unrelated or unlinked evidence stays unknown. Vision
abstains on unsuitable images and reports only the photographed view; an intact
front does not establish an undamaged back or fully working device. OCR/model
scores and retrieval scores are not probabilities of seller truthfulness.
Preserve an unresolved conflict across revisions until a recorded explanation
and suitable evidence resolve it; a new seller message cannot erase it.

Examples of policy behavior (artifact requests always depend on feasibility):

| Available information | Information gap and next action | Judgment boundary |
| --- | --- | --- |
| No battery percentage; buyer requires at least 90% | Ask for actual maximum capacity and a readable settings photo for the offered unit | Unknown until relevant evidence arrives |
| Seller states 92%, buyer accepts declarations | Record seller-reported 92%; no automatic photo request | 92% satisfies a 90% goal only at the buyer's accepted evidence scope |
| Seller states 92%, buyer requires image support | Request relevant feasible support unless an applicable existing image already resolves it | The number is not a contradiction; the missing support depends on buyer policy |
| Comparable capacities 92% and 93%, buyer only requires >=90% | Preserve the discrepancy but do not ask to resolve a difference that cannot change eligibility | The buyer's acceptable evidence scope still applies |
| Seller says screen or battery was replaced, and buyer has a parts preference | Ask only missing details relevant to that preference; applicable settings if accessible | No valuation claim without comparables; no demand for unavailable records |
| Confirmed official Very Good, buyer requires 90% | Cite the grade's 85% program minimum, then request the actual unit's value | Grade does not establish the buyer's 90% requirement |
| Reply contains only “works perfectly” or seller declines proof | Record the reply and keep the unanswered fields open | No response/refusal alone does not prove a defect |
| Reply screenshot shows 87% against an earlier 92% claim | Record the image observation and investigate unit association, timing and explanation | Conflict is conditional on comparable evidence; never overwrite the original claim |

### Current tracking records and future contract migration

`tracking_models.py` defines strict versioned MVP inputs separately from the
older Step02 bundle contract. SQLite stores snapshots, claims, observations,
requests, replies and revision history. Existing generated bundle schemas have
not been migrated, and the new endpoints do not claim to return that bundle.
Before adopting a shared public analysis bundle:

- Add `ClaimAssessment` and `ConditionAssessment` separately from
  `RequirementResult`; current contracts couple some evidence/requirement states.
- Add `InformationGap` with field, reason, buyer priority, requested evidence
  and guideline references; add `EvidenceRequest` with delivery status,
  idempotency key, provider IDs and deadline.
- Preserve original listing images separately from reply attachments in a
  bundle-level image registry. Existing contracts currently require reply
  attachments to appear in `listing.images`; this must change without rewriting
  the original listing snapshot.
- Extend source origin and association records for real listing/message data.
  Add selected unit/variant, timestamps, condition/program fields and component
  replacement facts. Generate versioned schemas and migrate fixtures together.

The [eBay Message API communication guide](https://developer.ebay.com/develop/guides/buy/buy-communication-guide)
documents starting a conversation with a recipient username and listing
reference, retrieving messages, and attaching media. It is the planned adapter;
Browse API is for listing ingestion. Account OAuth scope, production access,
pre-purchase sending, reply retrieval and attachment download must be verified
using an authorized test interaction before calling outreach live. Until then,
manual copy/upload and explicitly labelled simulated conversations use the same
analysis inputs; neither is reported as a successful API send.

### Implementation order and acceptance

Before live sending, evaluate gap detection and request selection separately.
Gold labels include ask / suppress / defer / route-to-buyer-or-tool, gap type,
decision impact, capability, allowed artifacts, minimum useful answer and
acceptable judgment scope. Capability is labelled only from explicit context;
otherwise unknown. Freeze labels before tuning and adjudicate disagreements
without consulting model outputs.

| Required scenario | Expected planner result |
| --- | --- |
| Critical field already in specifics/readable existing evidence | Resolve locally; no repeated ask |
| Missing battery, >=90% goal, accessible single unit | Value plus conditional relevant photo |
| Seller admits 82%, >=90% hard goal, no repair/negotiation | Decline based on disclosure; verification remains separate; no redundant proof request |
| 92% claim; buyer accepts seller declaration for this field | Preserve seller-reported scope; no automatic screenshot requirement |
| 92% claim; buyer requires visual corroboration | Smallest feasible relevant artifact; association limits preserved |
| Unassigned batch/random dispatch | Dispatch guarantee, not unselected-unit proof |
| Seller explicitly cannot access phone | Suppress settings/photos requiring access |
| Unsupported settings menu or known absent records | Suppress artifact; feasible alternative or unknown |
| Cosmetic detail cannot change buyer decision | Suppress optional background |
| Program/grade unresolved | Platform lookup before using grade thresholds |
| Extraction/OCR dependency failure | Retry/error, not a fabricated seller gap |
| Vague reply, refused proof or unrelated image | Unanswered evidence requirement remains unknown; no forced follow-up |
| More P0 gaps than message budget | Select highest-priority feasible set; retain backlog |
| Comparable same-unit evidence conflict | Targeted clarification; original conflict retained |

Measure actionable-gap precision/recall, critical-gap recall, feasible-request
rate, redundant-question rate, relevant gaps covered per message, and scope
accuracy. Require 100% on deterministic impossible-ask, duplicate-ask and scope
integrity cases. Provisional pilot targets: actionable-gap precision >=90%,
critical-gap recall >=90%, feasible-request rate >=95%, redundant-question rate
<=5%. Report denominators by access mode and gap type; no-request gold cases
must count as correct rather than penalizing fewer questions. Real seller
response/completion rates require a separate authorized live pilot and cannot
be inferred from synthetic replies. The offline feasible-request metric means
that human-labelled context permits the action or an appropriate low-effort
conditional request; it does not mean the seller actually fulfilled it.

For the first planner pilot, annotate 30 real listing snapshots across explicit
unit/access/dispatch contexts, plus 20 labelled synthetic boundary cases.
Unstated capability stays unknown rather than being filled in to meet quotas.
Freeze a seller/content-grouped development/holdout split before tuning; count
all suppressed and no-request cases. Use this small pilot to refine the
registry, not to claim production quality; a larger untouched evaluation set
is required before live rollout.


1. **Contracts and analysis:** introduce the records above, then extraction,
   applicable-guideline retrieval and gap detection. Freeze gold annotations
   before prompting/evaluation. Keep real and synthetic examples separate; split
   listings/conversations by seller and duplicate content to prevent leakage.
2. **Request generation:** produce reviewable drafts and test that questions are
   relevant to buyer requirements, request only missing information and include
   no invented seller claims. Do not send in this stage.
3. **Reply processing and revision:** use staged replies to check parsing,
   attachment scope, conflict preservation and before/after changes. Replaying
   an event must produce no duplicate request, evidence or bundle revision.
4. **Live adapter:** validate the authorized eBay interaction, delivery
   reconciliation, restart behavior and errors. Keep manual fallback available.
5. **End-to-end evaluation:** exercise real listings, clearly simulated missing
   evidence/replies, and an untouched holdout. Require 100% passing integrity and
   scope cases: no-reply, vague reply, unreadable/wrong-unit photo, program/grade
   mismatch, conflicting evidence, duplicate delivery, send timeout and restart.
   Provisional quality targets are claim span/value precision >=95%,
   decision-critical gap recall >=90%, and relevant/nonredundant request rate
   >=90%; report per-field counts and denominators, not just an aggregate score.

Price evaluation remains a later consumer of recorded condition/component
facts. Price adjustments require matched sold comparables or repair quotes,
with sample counts and uncertainty. There is no hard-coded dollar penalty for
non-OEM parts and no double-counting of defects already reflected in a matched
condition group. The current RAG supplies standards and explanations only.
DeepSeek credentials are now needed to test the optional extraction adapter
against real model responses. Configure `DEEPSEEK_API_KEY` in ignored `.env` and
restart the native runner. The rules/RAG/OCR loop works without it; no live LLM
quality or seller response-rate claim is made.

The app now opens on **Tracked listings** and uses focused pages for adding,
inspecting and reviewing listings. See [guided workflow](docs/guided_workflow.md)
for navigation, photo correction, permanent removal and development commands.
