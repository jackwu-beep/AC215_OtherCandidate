# Single-workspace local trial

The product goal is an automatic buying-assistant loop: discover an evidence gap, send a seller question, collect the response, qualify the evidence, reassess, and return the current recommendation to the buyer. The buyer supplies necessary visual checks and the final purchase decision.

This release executes that complete loop with a clearly labelled simulated seller and Message API transport. Production eBay listing reads are a separate real integration. Real seller messaging is not enabled or accepted as tested.

## Interface

The main navigation is My listings, Add listing, and a listing workspace. The workspace shows the item, selected option, price, current recommendation, reasons and one primary buyer action. Board and workspace use the same Agent projection and presentation helper; legacy record status does not decide the next action. A queued/running/stale assessment cannot expose an old purchase action or draft.

The default automatic demos are:

| Demo | Automatic seller sequence | Necessary buyer operations |
|---|---|---|
| Purchase | Ask for battery evidence → 92% reply and OCR 92% → reassess | Review the staged whole-front image; record simulated purchase |
| Decline | Ask → 87% reply and OCR 87% → recommend not suitable | Record not buying; no unnecessary visual review |
| Conflict | Ask → seller 88% / OCR 92% → automatic clarification → second reply 92% / OCR 92% → reassess | Review the staged front image; record simulated purchase |

The buyer never copies or forwards seller messages in these automatic demos. Simulated sends and replies are explicitly labelled. They use real application events, OCR, Agent jobs, Tools, Skills, DAG execution, assessment and SQLite storage. The scripted seller is not a model, a real marketplace participant, or evidence of an actual phone's condition.

Seller claims and image observations remain distinct. Technical versions, planner mode, budgets and trace are in details. Images used for a required review are fetched by the App server rather than asking the browser to access the internal Docker API hostname.

## Message connector boundary

The current official integration is the [eBay Commerce Message API](https://developer.ebay.com/develop/guides/buy/buy-communication-guide), with its [OpenAPI contract](https://developer.ebay.com/api-docs/master/commerce/message/openapi/3/commerce_message_v1_oas3.json):

- `POST /commerce/message/v1/send_message` (`sendMessage`) starts a conversation or sends into an existing one.
- `GET /commerce/message/v1/conversation` (`getConversations`) discovers conversations for the listing and party.
- `GET /commerce/message/v1/conversation/{conversation_id}` (`getConversation`) retrieves the messages. Member conversations use `conversation_type=FROM_MEMBERS`.

`EbayMessageClient` implements the bounded HTTP send/read shape and accepts a user-token provider. `MockMessageClient` supplies deterministic HTTP responses using that same shape. Its separate durable provider ledger implements mock idempotency; this is not a claim that eBay provides an equivalent idempotency header.

The running `MessagingLoop` intentionally enables only simulated sessions. Production connection still needs buyer OAuth consent and the `commerce.message` scope, a refresh/identity implementation, production-session activation, real media download/qualification, and verification against a designated seller conversation. App ID / Cert ID authorize application reads; they are not buyer authorization. The application keys supplied for this task are local configuration, not proof of Message API access. See [eBay token types](https://developer.ebay.com/api-docs/static/oauth-token-types.html).

Local polling avoids a public webhook or tunnel. The loop stores its outbox, inbox, source binding, known platform receipt, conversation association, lease and audit before advancing the purchase state. A successful send receipt is saved before conversation lookup or domain mutation. A restart can complete the local commit without resending; a send with an unknown outcome is blocked rather than blindly retried. Incoming IDs are deduplicated, changed contents and foreign parties/listings are rejected, and pending evidence wakes the existing Agent worker. No model is called just to wait or read status.

Production messaging is deliberately reported as `NOT_CONNECTED`; no real seller was contacted in this acceptance. Connecting the live transport and real attachments is a remaining integration step, followed by a fresh live messaging acceptance. The three simulated paths prove application flow completeness, not external authorization or marketplace delivery.

## Run locally

The delivered instance uses the existing `inspectbeforebuy_tracking_data` and `inspectbeforebuy_qdrant_data` volumes. App and API bind only to `127.0.0.1` at ports 8501 and 8000; other services have no published ports. There is no cloud deployment, public tunnel, login or tenant isolation in this release. A separate Docker host has its own workspace and credentials.

From the repository root on a Docker host:

```sh
python scripts/trial.py start
python scripts/trial.py start --live
python scripts/trial.py status
python scripts/trial.py backup
python scripts/trial.py stop
```

The default is offline. Live mode uses the requested Vertex model and existing ADC file. The original ADC stays outside Git and is mounted read-only; API and worker use the host user's non-root UID so a private credential file need not be made world-readable. The launcher backs up the existing workspace before a restart and only adjusts runtime-volume ownership, not original credential permissions. Linux root callers should supply a non-root runtime arrangement appropriate to their credential owner before live use.

The project remains the deployment package: pinned Dockerfiles/locks, Compose and the trial override, launcher, data/model manifests and this guide. Prepared RAG/Vision assets remain required by the existing services; an independent host must prepare or restore them using the existing setup workflow. Neither personal `.env`/ADC nor runtime records or private backups belong in a shared package or image. Production credentials use the local ignored `.env`; the Docker build context excludes it.

Do not remove persistent volumes to restart. Private pre-start backups are under `data/backups/trial-*/snapshot/`. SQLite, content-addressed originals and the trial model ledger are included. A restore goes into an independent empty volume and is verified before cutover; the original volume is retained. Keep the newest consumed-budget ledger when restoring an older workspace snapshot; cloning an old snapshot does not authorize additional model requests.

## Trial model allowance

Acceptance and later trial use share a new persistent six-request ceiling, three requests per round. The file is `/app/runtime/trial-provider-budget.sqlite3` on the same runtime volume, shared by API and worker. Every attempt is reserved before execution; failures and timeouts do not refund it. It is distinct from previous exhausted experiment ledgers.

This acceptance spends at most two new requests and leaves the rest for trial. Three complete browser paths run offline with mocked messages; a separate deployed Vertex test exercises real semantic review and planning. When no allowance remains, unavailable semantic facts stay unverified and the UI explains why. A status GET reads the budget without creating requests or enqueueing work.

Repeatable acceptance entrypoints:

- `test/check_trial_browser.cjs`: actual browser clicks for all three automatic-message paths; screenshots and HTTP/native-trace references.
- `test/check_ebay_browser.cjs`: actual Production item preview and local import through the App.
- `scripts/check_trial_live.py`: one tightly bounded two-request deployed-model test, refusing an already-used trial ledger or existing evidence output.
- `test/test_messaging_loop.py`: transport contract, OCR, lifecycle, duplicate receipts, foreign messages, concurrency, leases, known/unknown send outcomes, restart and backup recovery.

Current acceptance evidence and exact limits are recorded at the top of `docs/agent-v2.md` and in the private local `test/output/trial-v1/` directory.
