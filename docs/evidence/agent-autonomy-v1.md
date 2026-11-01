# Autonomous investigation v1 — limited acceptance

Date: 2026-10-28. Baseline: `c55ef43`. Final model core: `fdb4981`; final UI: `62b32dd`.
Branch: `agent-scratch`. Raw evidence: `test/output/agent-autonomy-v1/` (local,
ignored by Git; credentials and private runtime data are not committed).

**The representative investigation passed after repairs and unchanged-response
replay. The overall blind quality/generalization gate has not passed.** The four
new real requests are exhausted. No new real seller message or payment was made.

## Delivered behavior

A separate, pinned investigation engine accepts product/use/requirements and
arbitrary check attributes. The model can propose checks, resolve assumptions,
select knowledge/search/read/evidence/question/human tools, and revise its plan
from actual observations. A separate model review checks completion; code owns
comparisons, immutable buyer criteria, source/quote/identity validation and the
published verdict. Buyer-intent quotes can establish buyer premises, never device
facts. Read-only check IDs must match server-derived identities.

New evidence invalidates the previous result. Explicit corrections preserve
history and cannot cross subject/attribute/evidence kind. Seller claims and image
observations remain distinct. OCR text cannot prove boolean visual/function
checks. Model, source and execution budgets, request receipts, jobs, revisions,
leases, checkpoints, audit and artifacts persist. Known responses survive restart;
unknown requests/sends are not blindly repeated. GET and idle waiting do not call
models. The existing legacy tracker/Skill/DAG/controller remains separate.

The buyer page shows recommendation, unknowns, next task and source details. It
records purchase/decline without placing an order. Generic seller questions have
an explicit single-body approval and durable send/read/reassessment path, tested
with simulated eBay HTTP. New real investigation messaging remains disabled.

## Final tests

| Test | Result | Evidence and limits |
| --- | --- | --- |
| Shared suite, including real PostgreSQL | 572 run; 571 passed; one skipped | `logs/shared-delivery.txt`; only photo4, explicitly deferred by the user |
| API / App | 6/6 and 22/22 | `logs/api-delivery.txt`, `logs/app-verified-ui.txt` |
| Focused new engine/messaging | 41/41 | `logs/research-live-id-contract.txt`; included in shared suite |
| Original purchase suite | 24/24, zero false recommendations | `legacy24-delivery/benchmark.sqlite3`; offline legacy rule/DAG path |
| Original semantic suite | 24/24, zero false recommendations | `semantic24-delivery/benchmark.sqlite3`; 22 received-response replays plus rule handling; no new calls |
| New 24-case grounded contract suite | 24/24, zero false recommendations | `contract-delivery/`; hand-authored deterministic model, not real LLM quality |
| Same contract suite, retrieval disabled | 21/24, zero false recommendations | Three source-dependent cases remain incomplete; not a measured real-model RAG accuracy gain |
| New-engine historical fact ingestion | 20/22 before → 22/22 after | `new-engine-semantic-replay-before-strict/`, `new-engine-semantic-delivery/`; adapted historical responses, fixture reviews |
| Streamlit interaction | Five checks pass | `ui-verified.json`: simulated purchase, decline, conflict clarification/continue, refresh without calls, honest offline display |
| PostgreSQL 15.15 | 8/8 | Real disposable local server; concurrency, leases, SQLite→PostgreSQL migration and research receipts/history; included in shared suite |
| Knowledge / public source HTTP | Passed on host and worker | `live-sources-native.json`, `live-sources-container.json`; actual service/text/HTTP receipts |
| New real DeepSeek representative | Passed after repairs + replay | `live/acceptance.json`; one English, narrowly scoped simulated-product case |
| Real web search | Blocked by agreement | No `BRAVE_SEARCH_API_KEY`; HTTP protocol fixture only |
| New real eBay message / GCS | Not executed | Existing private-account message permission was not expanded |

Earlier logs include intermediate counts and failures. The final rows above
supersede them. Early focused test discovery accidentally imported a TestCase
class twice; that import was removed. The 41 focused tests are distinct cases.

## Four real requests and the failure chain

The Google ADC preflight succeeded. All four model requests reached Vertex in
`ac215-508614`, `global`, model `deepseek-ai/deepseek-v4.1-flash-maas`. The raw
request snapshots preserve the project routing header, endpoint and body, while
omitting authorization. Each raw response, HTTP status/hash, request ID and usage
is saved under `live/raw/`. Billing/credit deduction was not independently checked.

| Request ID | Tokens | What happened |
| --- | ---: | --- |
| `08d7f882-7051-41e3-b534-bd9f766f7d43` | 3,875 | Model proposed native USB-C compatibility and port-type checks, then selected official reading and knowledge search. Code incorrectly rejected an exact-quoted freeform buyer requirement. |
| `550ed451-9914-4962-b1d2-32e1ca8099d4` | 11,719 | Model read the real source and extracted correct port facts, but changed desired compatibility from true to observed false. Immutable-criterion enforcement correctly rejected it. |
| `b62f914a-8812-40fb-a6ed-36ef7ee97372` | 12,013 | Desired value and facts were correct; output included the existing check IDs. An overly strict output contract rejected this valid read-only metadata. |
| `795a7f5c-d23f-43cc-ac74-e83c04dd972f` | 12,074 | Fresh independent semantic review accepted the source-backed rejection, with no unnecessary seller/human action. |

Total: **36,899 input + 2,782 output = 39,681 tokens; four real requests; zero
remaining**. First round used one request. The second budget round used three,
with diagnosis between failures. Failed gates still counted. No automatic retries
or fifth request occurred. Both a phase limit of four and the trial's persisted
global limit were enforced; the global ledger is now six used, including two
historical requests before this phase.

The first and third unchanged responses were reused in the execution chain after
contract fixes; separate offline gate checks also replayed them. These are not new
model responses. The second response's attempted criterion change is still
rejected; the guard was not relaxed to make the test pass. A harness retry-event
collision produced no model request, was recorded, and was fixed with distinct
explicit retry events.

The input, expected incompatible verdict, product and model budget were frozen
before request one and were unchanged. Prompt/contract versions were repaired
from v2 through v5. **The final version was not rerun as a fresh empty-task pipeline.**
This is limited end-to-end evidence assembled from genuine responses and real
tool execution, with explicit replay provenance; it is not a clean first-pass
success or a blind quality benchmark.

## What the representative buyer experienced

Product, buyer and final purchase behavior were simulated; no eBay listing was
contacted. The buyer's sole decision was whether an iPhone 13 could use existing
USB-C-to-USB-C cables directly, without a new cable or adapter. No full physical
condition inspection was requested. The candidate Apple URL was supplied in the
product context; autonomous web discovery was not tested.

The model generated new attributes (`native_usb_c_charging`, `charging_port_type`)
without a registry entry, selected and actually read Apple's documentation, and
queried the real knowledge service. The returned source text entered subsequent
model inputs. The semantic review explicitly treated unrelated battery/performance
RAG excerpts as irrelevant. It accepted Lightning-port evidence and a failed
compatibility predicate whose desired value remained true.

The result became `COMPLETE / UNSUITABLE`, with reviewed coverage for that limited
axis and `independent_device_verification=false`. The reviewer explained that the
remaining cable premise was already inherent in the buyer's wording and did not
block this rejection. There was no seller question or human check. A local API
call by a **simulated buyer** then recorded `DECLINED`; no order/payment occurred.
See `live/simulated-buyer-decline.json` and native `live/case/tracking.sqlite3`.

## Other repairs and preservation

Numeric anchors were corrected for sentence punctuation, Chinese boundaries and
existing written-percentage parsing. Unknown/negated unrelated assertions no
longer reject valid supported facts. Explicit evidence corrections preserve older
sources. Int/float representations do not create false conflicts. Seller claims
are ordered by source arrival, not model output order. Material checks cannot be
hidden by relaxing a predicate or dropping its importance. Offline, pause,
continuation and budget states have honest UI next steps.

Docker trial deployment retained a consistent private pre-start backup, the same
persistent volume and loopback-only access. API/worker/App source hashes match
checkout; contracts are separately checked. Models remain offline after acceptance
and the global budget is exhausted. Existing eBay polling keeps its original path.
The original one-message receipt/body hash/send-limit and token mode `0600` were
preserved; no new real send occurred. Private audits remain local.

The browser also created an explicitly simulated camera case and verified that it
survived restarts. Its offline page has no purchase recommendation/button and does
not imply progress. `deployed-ui-final.png` and the native case/trace record provide
this UI/runtime evidence; they do not represent a real intelligent camera review.

The original purchase/semantic gold and scorers were not modified. The existing
unstaged RAG vector-hash edit was preserved and excluded from commits. Existing
GCP/eBay evidence and credentials were preserved.

## Unpassed gates

The new 24 cases are synthetic contracts split 8/8/8, mostly naming the critical
attribute in public requirements. The whole set informed interface debugging;
its holdout label does not establish untouched blind testing. A ran only on the
original phone suite. B/C are deterministic contract fixtures. The single live
English path does not establish real-model A/B/C quality, Chinese generalization,
90% unseen inquiry coverage or a general cost/quality gain.

The new controller uses ToolRuntime directly; generic research Skill/DAG
representation, arbitrary unit conversion, full region/firmware applicability and
cross-category physical evidence adapters are incomplete. New-engine fact
writeback has 22 historical-response checks, but the new planner has not replayed
every old lifecycle/action case. GCS and new real platform conversations were not
validated. These items remain open in `docs/agent-autonomy-todo.md`.

Broader real-model validation needs a new explicit budget. Real search additionally
needs its backend key. Neither step authorizes another seller send. No further
model request is scheduled by this acceptance run.


## Final browser result verification

A temporary loopback-only API/App viewer loaded the accepted isolated database,
with its model and background worker disabled. The real-result page showed
`Does not meet your requirements`, `Manufacturer specification: No`, and
`Your decision is saved`, while labeling the product scenario as simulated.
Screenshot/text: `live/result-ui-verified.png` and `live/result-ui-verified.txt`.
The temporary viewer was stopped after capture. No additional provider request
was made. A development hot-refresh mismatch was caught in the temporary viewer;
optional answer rendering and a clean restart resolved it. The final App suite
passed 22/22 and the three interaction paths remained green.
