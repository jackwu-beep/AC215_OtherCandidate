# Autonomous investigation v1

Investigator is the purchase entry point for every product category. Phones,
cameras and computers use the same loop, contracts and source tools; product,
buyer intent and evidence are inputs. The legacy tracker APIs remain for history
and compatibility. `POST /purchases/from-tracker` binds an existing tracker to one
idempotent Investigator case, preserving its requirements, selected variant,
raw replies and OCR. The same transaction fences legacy jobs. Later tracker
replies queue that case; legacy jobs cannot run for a bound tracker. Closed
purchases remain closed. Seller send permission is never inherited.

The Add listing and reviewed eBay import paths enter this common assistant.
Linked old workspace URLs resolve to the same investigation. Historical
snapshots and old Skill/DAG traces remain available through their existing APIs.

## Control loop

1. The buyer supplies a product and intended use, with optional typed requirements.
2. A bounded generic product query first discovers sources, then Investigator
   sends the full current state and strict action contracts to the
   configured JSON model. It can propose arbitrary check attributes, material
   functional predicates, anchored buyer constraints and unresolved assumptions.
3. Code preserves explicit requirements and exact-quoted constraints extracted from buyer use, validates read-only check IDs, references and quotes, and
   executes bounded actions through the existing ToolRuntime. It can search the
   local knowledge service, search Exa, search community notes, read public HTTPS sources, inspect
   supplied evidence, prepare a seller question or request a human observation.
4. Actual tool observations enter the next model input. A separate model review
   checks coverage, evidence support, conflict, assumptions and action necessity.
   Code computes the verdict; the model cannot publish one directly.
   A rejected review returns its omissions and blockers to the planner, rather
   than ending the investigation. Feedback and review history persist across
   rounds. The same three-request round ceiling and case budget apply to repairs.
   New checks can bind a seller question by unique attribute in the same
   decision. This is identifier binding, not a controller-generated strategy.
   A planned research action is allowed to return its observation before the
   goal controller prepares outreach; unresolved goals cannot interrupt that
   search/read/decision loop merely because a seller question is also possible.
5. New evidence immediately invalidates the old result and queues reassessment.
   Waiting is event driven. GET and repeated worker polls do not call a model.

Prior knowledge proposes investigations. It is not an evidence source. Search
snippets are candidates; only read content can support an assertion. Knowledge
excerpts retain their frozen index hash and are not treated as current device
specifications. Manufacturer specifications never prove physical unit condition.
Initial retrieval queries are generic controller queries, not evidence of model
query generation. Real-model source use and subsequent adaptive research must be
reported separately from transport or scripted-decision tests.

Seller statements and observations remain distinct. New seller statements are
ordered by the arrival of their source evidence, rather than model output order.
An explicit `supersedes` correction can replace evidence of the same subject,
attribute and kind; all history remains stored. Seller text cannot retract an
observation. OCR transcription cannot establish a boolean visual/function check.

## Boundaries

- Dynamic material checks can establish a known fact or an expected boolean.
  Numeric buyer constraints require an exact buyer quote and supported comparison
  direction. Strict inequalities, implicit preferences, units/conversions and
  complex conditional requirements are not comprehensively supported. Such cases
  require further semantic/adapter validation; the v1 contract suite does not
  establish their safety or generalization.
- Generic typed observations are supplied by a trusted adapter or an explicit
  user input. This engine is not a new vision model. A source assertion must have
  a real, unique quote and correct device/time/certainty metadata.
- The new controller directly uses ToolRuntime; the old Skill/DAG execution path
  is preserved. A generic research DAG/Skill representation is not implemented.
- The final review is a separate request to the same configured model. It is not
  an independent human audit. One real representative path passed after repairs
  and unchanged-response replays; broad quality remains unmeasured.

## Sources and deployment

`WEB_SEARCH_PROVIDER=exa` selects the initial keyless Exa MCP search backend. It uses
the shared free rate limits and never invokes Exa Agent or supplies an API key.
Set `WEB_SEARCH_PROVIDER=disabled` to disable public search, or explicitly choose
`brave` with `BRAVE_SEARCH_API_KEY` for the legacy adapter. There is no paid fallback.
Search highlights remain candidates until `read_source` reads the selected page.
The assistant's own web tools are not used as an application backend. Search
results, provider receipts and source availability enter the next investigation
turn, while raw search responses are stored as hashed artifacts.

Source reads support HTML, plain text and text PDFs, up to 1 MiB per HTTP response and 20k
characters in the model snapshot. HTTPS destinations and every redirect are
validated and pinned to public resolved addresses with original TLS SNI. No
private cookies or account authorization headers are forwarded. Public search
rejects email/phone/token-shaped queries and verbatim private evidence; this is a
limited guard, not a complete semantic privacy classifier. PDF extraction uses
pypdf 6.18.1 in a separate process with a ten-second deadline and twelve-page
limit. Encrypted, malformed or scanned-only PDFs return unavailable; no OCR or
complete-document claim is made. JavaScript title-only shells are rejected.

Raw response bytes and extracted text use the existing content-addressed artifact
store, with hashes and case bindings. New reads do not modify the global RAG
corpus. The configured official-domain classification is deliberately limited;
an arbitrary new brand is not automatically an authoritative manufacturer source.

`COMMUNITY_SEARCH_PROVIDER=hybrid` is the default community route. A configured
operator-owned Xiaohongshu connection is tried first; a search limitation falls
back to Exa without asking buyers to log in or disabling note/comment reads.
Exa finds public owner reports and forum discussions without an end-user account. Actual
page reads, not search snippets, enter the planner. Login-gated Xiaohongshu note
candidates are excluded from this route. Public discussion excerpts are marked
as anecdotes and do not imply exhaustive comment collection.

Xiaohongshu is an operator-managed connector, unconfigured in a new installation.
It is never a required buyer login. `XHS_RETRIEVAL_ENABLED` enables the existing
private dedicated profile; it is preserved across requests and browser restarts.
Native search, body and comments have independent availability. A login error
for one action cools that action down for five minutes, leaving others usable.
The application never auto-opens a login window. Genuine server-side revocation
may still require operator reauthorization; stored cookies do not prove that
every site action remains authenticated. Agent-Reach 1.6.0 at
`14c213405669414492bda0f8d52cc6531d062c45`, with OpenCLI 1.8.7, was tested separately
for search, note body, loaded comments/replies and dedicated-browser restart.
The acceptance gate must pass before the local bridge is enabled.
`search_community` discovers notes, `read_source` routes direct Xiaohongshu links
to the bridge, and `read_comments` reads the loaded subset. Only these three
read-only operations are accepted; publication, likes and messaging are absent.
Community content has `evidence_scope=community_anecdote` and cannot write an
offered-unit fact. Raw bytes, text hashes and note identity remain auditable.

The bridge binds to loopback and requires a private random token. The stable
Agent-Reach environment and acceptance gate live under `data/runtime/xhs-retrieval`;
site login lives in Reach's private dedicated browser. `scripts/trial.py start`
starts the bridge when enabled. Native access uses `XHS_BRIDGE_URL`; Docker uses
`XHS_BRIDGE_DOCKER_URL`. No account cookies are passed to Exa or containers.
Loss of login, missing local runtime or an unavailable browser returns an
unavailable source observation. It never becomes a seller refusal or device fact.
This local single-workspace bridge is not a hosted multi-user integration.

Compose passes search configuration to API and worker. The trial remains local
and single workspace. The standard trial command starts models offline. This
prevents background work from consuming a reserved real-provider allowance.

## Persistence, budgets and recovery

The additive `research_*` tables hold cases, external events, jobs, model request
reservations, checkpoints, audit records and the message inbox/outbox. Input
revision/fingerprint and job generation/lease fence stale workers. Heartbeats
renew while model and source requests are in progress.

Per-case default ceilings are six model reservations, four searches, six source
reads and eight decision turns. A single worker round reserves at most three
model requests. The existing persisted provider budget is an additional global
ceiling. Timeouts and failures remain counted. Resume and restart do not reset
reservations. Known responses are reused after a crash; unknown outcomes are not
blindly requested again. Pause cancels active jobs while retaining risks, history
and request counts. Cases cannot switch to the legacy engine to hide new risks.
Downgrading an active research case to an old-schema release is unsupported;
pause and use a consistent database/code backup instead.

SQLite backup/restore and the storage migration allowlist include research state.
Real PostgreSQL testing uses a disposable database, not the trial's formal volume.
No new GCS validation is claimed.

## Messaging and buyer interface

The investigation page separates recommendation from investigation completion,
shows the next pending action, and puts technical state/trace in details. It can
record a purchase or decline; it does not place an order or charge the buyer.

`IBB_INVESTIGATOR_LIVE_MESSAGES=0` is the default. Enabling it only exposes the
one-message approval path. A server-imported eBay listing, verified buyer scope,
exact recipient/body, fresh draft and explicit approval are still required.
Every later draft needs its own approval. The durable outbox preserves a known
receipt even if conversation binding fails; an unknown send blocks retries.
Only the bound counterpart/conversation is read. Accepted new replies enqueue
investigation; idle polling consumes no model calls. This release has no new
authorization to message the private account's sellers.

## Validation status

See `docs/evidence/agent-autonomy-v1.md` and `docs/agent-autonomy-todo.md`. The frozen
24-case suite is a deterministic contract/execution suite. Its requirements
mostly name the critical attribute in advance; a 24/24 fixture result does not
demonstrate autonomous discovery, model accuracy or out-of-domain generalization.
Real model A/B/C quality and the 90% unseen coverage target remain open gates.
