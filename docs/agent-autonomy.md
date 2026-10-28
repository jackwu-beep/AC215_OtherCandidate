# Autonomous investigation v1

This is an opt-in engine alongside the existing purchase agent. Existing trackers,
their Skill/DAG executions, buyer authorization and message sessions keep their
original path. `/investigations` creates a different, version-pinned case; it does
not silently upgrade a tracker or inherit permission to contact its seller.

## Control loop

1. The buyer supplies a product and intended use, with optional typed requirements.
2. Investigator sends the full current state and strict action contracts to the
   configured JSON model. It can propose arbitrary check attributes, material
   functional predicates, anchored buyer constraints and unresolved assumptions.
3. Code preserves explicit requirements and exact-quoted constraints extracted from buyer use, validates read-only check IDs, references and quotes, and
   executes bounded actions through the existing ToolRuntime. It can search the
   local knowledge service, search Brave, read public HTTPS sources, inspect
   supplied evidence, prepare a seller question or request a human observation.
4. Actual tool observations enter the next model input. A separate model review
   checks coverage, evidence support, conflict, assumptions and action necessity.
   Code computes the verdict; the model cannot publish one directly.
5. New evidence immediately invalidates the old result and queues reassessment.
   Waiting is event driven. GET and repeated worker polls do not call a model.

Prior knowledge proposes investigations. It is not an evidence source. Search
snippets are candidates; only read content can support an assertion. Knowledge
excerpts retain their frozen index hash and are not treated as current device
specifications. Manufacturer specifications never prove physical unit condition.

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

`BRAVE_SEARCH_API_KEY` enables the project-owned Brave Search adapter. Without it,
web search returns an explicit unavailable observation. The assistant's own web
tools are not used as an application search backend.

Source reads support HTML and plain text, up to 1 MiB per HTTP response and 20k
characters in the model snapshot. HTTPS destinations and every redirect are
validated and pinned to public resolved addresses with original TLS SNI. No
private cookies or account authorization headers are forwarded. Public search
rejects email/phone/token-shaped queries and verbatim private evidence; this is a
limited guard, not a complete semantic privacy classifier. PDF is unsupported.

Raw response bytes and extracted text use the existing content-addressed artifact
store, with hashes and case bindings. New reads do not modify the global RAG
corpus. The configured official-domain classification is deliberately limited;
an arbitrary new brand is not automatically an authoritative manufacturer source.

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
