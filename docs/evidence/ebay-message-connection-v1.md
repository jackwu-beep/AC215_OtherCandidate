# eBay message connection: first real send passed, waiting for seller

## Seller-message wording correction

The account holder identified that the first real message was an internal numbered checklist without a greeting or thanks. New drafts now pass through the separate deterministic `seller_message.polish_seller_message` step before approval. It produces a friendly, concise buyer message, uses the advertised model when provided, keeps conditional evidence requests and exact conflict readings, and adds no purchase promise. Follow-ups only thank the seller for a reply when a reply was actually received after earlier outreach.

Internal `question_text` is retained alongside final `text` and `message_style_version`. Approval, preview and the eBay transport use that same final body; there is no post-approval rewrite. Draft reuse and invalidation remain in the existing lifecycle. The sent historical question, its receipt and its one-message authorization remain unchanged; no correction or apology was sent to the seller. The wording preview in `test/output/friendly-messages-2026-10-27/wording-preview.json` is **unsent**, not a new platform receipt.

Focused wording, draft-lifecycle and messaging checks passed **29/29**. The production-adapter HTTP fixture verifies that its outgoing body equals the final approved draft and differs from the internal numbered questions. API checks passed **6/6** and App checks **17/17**. These are offline/fixture checks, not a second real send. The pre-deployment native audit confirms one historical send, no new send, no new model request and four reserved model requests.

Acceptance against source `e7accb0`: shared suite **529 run, 522 passed, 7 existing skips** (six PostgreSQL tests without a DSN and deferred photo4); original scenarios **24/24**, checkpoints **73/73**, zero false recommendations; semantic regression **24/24**, zero false recommendations, **22 historical response replays plus 2 rule paths**. Scenarios, gold and scorer remain unchanged. Both frozen regressions made **0 provider requests**.

The update is deployed: API/worker each have **45** matching Python files, App **15**. Native before/after audits confirm the original message ID and body hash are preserved, exactly **one** historical send, a send limit of **one**, private mode-0600 credentials, **0 new real sends**, **0 new model requests** and **4** reserved requests. Evidence is in `test/output/friendly-messages-2026-10-27/`: `before-deploy.json`, `after-deploy.json`, `wording-preview.json`, `original24/`, `semantic24/`, and `logs/`. The new friendly wording was tested through the production adapter with HTTP fixtures; it has **not** been sent to a real seller in this correction.

## Current result: one authorized Production message sent

On 2026-10-27 the account holder explicitly approved the exact existing battery-health question to `gadget-solutions`, for listing `226523060489`, selected option `v1|226523060489|525707284134`. The deployed API enabled only **one** message after rechecking revision 2, the current draft, seller and immutable listing binding. eBay returned message ID **6536400428019**, created **2026-10-27T19:21:41.000Z**, with the exact approved text. The native outbox is **APPLIED**, the tracker advanced to revision **3**, and the request is **AWAITING_REPLY**. Conversation **129764073410** is bound to the sent message and selected listing. Only this listing/seller and this bound conversation were read.

The first immediate conversation lookup did not yet expose the new message. The existing worker recovered on its next poll using the saved send receipt, without another POST or manual database repair. There is exactly **one** native real-send event. Independent real GETs for the filtered conversation list and the bound conversation returned **200**, with request IDs `c2ec6fca5c4465f1f14ad17d1c1f33219` and `c37eac80c7560c866855210fce01ca3de`. The saved response contains the outgoing message, not a seller reply. The temporary lookup delay is consistent with delayed provider visibility; its internal cause is not independently established.

No seller reply has been received at this checkpoint. Real seller-reply ingestion, OCR and reassessment remain **waiting / unpassed**. The persistent worker continues reading only this approved conversation; further outgoing questions require new approval. API and worker remain in offline model mode: **0 new model requests**, allowance used **2**, remaining **4**. The application does not place an order or payment.

Evidence: `test/output/ebay-oauth-2026-10-27/real-first-send.json` contains the explicit approval, pre-send binding, real receipt, native outbox, tracker changes, agent trace and model budget. `selected-conversation-read.json` contains the real read responses and request IDs. Both are private mode-0600, ignored local evidence. A read-only pre-retry audit proved zero sessions/outbox/events before the enable request; the first two operator-script failures occurred before enabling, and an automatic-review rejection prevented a potentially duplicate retry until that check. No duplicate send occurred.

The browser check found that the evidence UI treated an agent execution ID (`exe_…`) as an inspection-run ID (`ins_…`), producing an unrelated 404 at the bottom of the page. The UI now preserves the agent provenance without requesting the wrong endpoint. The waiting copy also states that replies are collected automatically and that a single-message approval does not authorize further questions.

The rebuilt API/worker/app sources match the checkout. The original volume retained the private tokens, single-send allowance, message receipt and bound conversation across the rebuild/restart; the post-restart audit still reports one send, zero replies and four reserved model requests. Browser verification shows the current waiting state, the one-question approval limit and no inspection 404. Evidence: `deployed-after-real-send.json`, `real-send-waiting-ui.png`, `logs/deploy-after-real-send.txt`; the App suite passed **17/17** again in `logs/app-after-real-send.txt`.

Final checkpoint **2026-10-27 19:29 UTC**: both real conversation GETs again returned **200** and contained only the one outgoing question; no seller reply or attachment was present. The native audit remains one **APPLIED** outgoing message, zero incoming messages, a healthy **ACTIVE** session and **AWAITING_REPLY**. `selected-conversation-read-final.json` preserves this separate latest read without overwriting the first provider receipts.

Regression against agent source `fc425dd`: original scenarios **24/24**, checkpoints **73/73**, zero false recommendations, repeated questions or unnecessary human operations; semantic regression **24/24**, correct fact/context and reasonable actions **24/24**, zero false recommendations. The semantic run uses **22 historical provider-response replays plus 2 rule paths**, not new real model coverage. Provider requests are **0** in both runs. Scenario/gold/scorer files were unchanged. Evidence: `original24/`, `semantic24/`, `logs/original24-after-real-send.txt`, `logs/semantic24-after-real-send.txt`.

## Earlier checkpoint: real buyer authorization passed

On 2026-10-27 the account holder completed the buyer consent flow. Real Production calls returned HTTP **200** for authorization-code exchange, conversation permission verification filtered to listing `226523060489`, and basic Identity API verification. Access/refresh tokens remain only in the original local runtime volume, in the private mode-0600 token file. No private contact scopes were requested and no unrelated inbox query was made.

The account holder specified that this is a private account and requested cautious use. Production verification now requires an imported listing reference; the API also binds the seller. A verification request without a tracker is rejected before any eBay call. The deployed listing-scoped verification endpoint returned HTTP **200**. The sender is not enabled automatically by OAuth: native audit counts remain **0 real sends and 0 real replies**, pending explicit review of the first recipient and message.

Send approvals are bounded to one through three messages. The pending first test uses **one** message, bound to the reviewed draft ID; a changed draft or a further question requires fresh approval. Replies in an approved conversation can still be polled after the send allowance is exhausted. Duplicate approval, stale worker checkpoint, known-receipt recovery and unknown-dispatch protection have focused coverage. The latest suites passed: shared **525 run, 518 passed, 7 skipped**; API **6/6**; App **17/17**. The 27 focused OAuth/messaging tests passed. The seven skips remain PostgreSQL 6 and deferred photo4 1.

Evidence under `test/output/ebay-oauth-2026-10-27/`: `real-buyer-authorization.json` contains the real provider request IDs and statuses; `deployed-private-verification.json` records scoped verification, source/image consistency, private token permissions, native zero-send counters and the unchanged model allowance; `pending-send-approval.json` contains the current seller, item, exact draft, revision and one-message allowance. Account-linked reports are mode 0600 and ignored by Git. No token is present in these reports. All work in this authorization phase used **0 model requests**; the existing allowance remains used **2**, remaining **4**.

The next unpassed step is a user-approved real send to the selected seller, followed by a real seller reply and automatic local reassessment. Real token expiry/revocation, platform throttling and send/restart failure behavior have not yet been exercised against the private Production account. The earlier entries below preserve the setup and failure history.

## 2026-10-27 Production authorization setup

Developer sign-in completed. The Production IBB keyset's actual **OAuth Scopes for your app** dialog lists `commerce.message` under Authorization Code Grant Type. The same dialog lists `commerce.identity.readonly`; application-token scopes do not include messaging. This confirms the application's displayed grant, while successful user-token Message API calls remain untested.

The Production User Tokens page has no redirect URLs. Selecting OAuth disables sign-in until a redirect is enabled. Starting first RuName creation opened eBay's **Confirm your Legal Address** form, requiring the account holder's verified contact and legal-address details. The account holder has been asked to complete this directly on eBay. No personal profile values are recorded here, and no buyer authorization or real seller send has occurred.

The connector now requests only public data, basic identity read and messages. Basic identity read is needed to obtain the username used to bind replies. Name, email, address and phone scopes are not requested. Grant errors retain allowlisted OAuth error codes without copying provider descriptions. All **23** related offline OAuth/messaging tests passed, and the update was deployed. The shared model allowance remains used **2**, remaining **4**; this setup used **0** model requests.

Evidence: `test/output/ebay-production-granted-scopes-2026-10-27.json`, `test/output/ebay-message-probe-2026-10-27.json`, and `test/output/ebay-oauth-2026-10-27/status.json`. The earlier HTTP 403 was an application-token probe, not a user-token acceptance result. Current next step: account-holder address confirmation, then RuName configuration and buyer consent.

### Address submission and redirect-registration failure

After the account holder reported completing the address step, the portal showed **Failed to add a redirect URL**, no redirect URLs, and a disabled OAuth sign-in button. One retry returned the same generic error. After a fresh reload, Add eBay Redirect URL reopened the legal-address form with empty address fields. The independent Profile & Contacts page also showed the address as missing. The earlier inference that profile data had been saved was therefore incorrect; the address is not yet persisted.

The independent **Primary Contact** edit form was opened so the account holder can save the address separately from redirect creation. No address was guessed, changed or recorded by the agent. Browser console diagnostics contained no error entries and the page provided no WebMCP configuration tools. The underlying HTTP error and root cause are not exposed by these supported diagnostics; a general eBay outage has not been established. The official legacy `GetRuName`/`SetReturnURL` alternatives are deprecated and nonfunctional, so they were not attempted.

The current gate is successful independent profile saving, then redirect creation and buyer consent. Current evidence: `test/output/ebay-runame-create-failed-2026-10-27.png`, `test/output/ebay-profile-address-save-2026-10-27.png`, and the updated `test/output/ebay-oauth-2026-10-27/status.json`. No user token, real send, real reply or model request has been produced; four model requests remain reserved.

### Independent profile save and RuName setup completed

The account holder saved Primary Contact independently. A fresh reload confirmed all mandatory address fields were populated; personal values were not recorded. Production RuName creation then succeeded. OAuth is enabled, the consent display title is **InspectBeforeBuy (IBB)**, and the request is restricted to public data, basic identity read and messages. The registered RuName is configured in the ignored private `.env` and deployed to API/worker. Return pages use eBay's defaults; no public localhost ingress was added.

The first buyer-consent handoff did not actually enter the buyer flow: the previously used Profile & Contacts tab was still selected, while the buyer sign-in tab was in the background. The agent acknowledged this error, closed the saved profile tab, explicitly verified that the buyer tab was selected, and renewed the OAuth state. The current visible page is `signin.ebay.com`, awaiting buyer login/consent. No authorization code or buyer token has yet been received. Evidence: `test/output/ebay-buyer-login-ready-2026-10-27.png` and the updated OAuth status JSON. Four model requests remain reserved.

## 2026-10-25 acceptance record

Date: 2026-10-25 UTC. Agent source: `9585428`. The following packaging change adds the private operator CLI to the API image and grants read/traverse permission to its code directory. Existing credentials and runtime data were retained.

## Actual connection status

- Production application ID, client secret and developer ID are present. No credential values were printed or committed.
- No buyer access/refresh token or registered RuName is configured. The developer portal opened at `/my/keys` and redirected to its sign-in form. The requested human login is pending.
- Deployed `POST /messaging/buyer/verify` returned HTTP 422, `buyer_oauth_login_required`. No eBay user-token request was attempted without consent.
- `commerce.message` is the scope required by the official API. This application's actual entitlement and the buyer's grant remain **unverified**, rather than proven denied or proven available.
- Native runtime events contain **0 real eBay sends and 0 real eBay replies**. Real send/read/reassessment acceptance is **blocked**, not passed.
- This turn made **0 model requests**. The shared durable allowance remained limit 6, used 2, remaining **4**. API and worker run offline for connection acceptance.

## Implemented and deployed

Buyer authorization-code exchange, expiring one-time state, private persistent tokens, cross-process refresh, conversation-scope/identity verification, per-listing activation, real send/read adapter, bounded pagination, reply provenance, OCR ingestion, deduplication and automatic reassessment are implemented. Unknown dispatches stop automatic reposts, including a process exit before a receipt is committed. Read timeouts can retry. Idle polling backs off from thirty seconds to five minutes. Prior conversation history cannot masquerade as a new reply.

Real eBay media is downloaded without forwarding the buyer token. Unknown image association is retained; unsupported attachments require manual review. The UI distinguishes real conversations, simulated API records and manual fallback. Per-listing activation displays the current draft and seller before enabling real contact.

API and worker each have 44 Python source files matching the checkout; app has 15 matching files. The authorization CLI was executed inside the deployed API container. All existing runtime volumes remain in place. The pre-existing modified RAG manifest retained its original SHA-256.

## Verification

| Check | Result | Evidence type |
| --- | --- | --- |
| Shared test suite | 520 run: 513 passed, 7 skipped | Offline tests |
| API suite | 6/6 passed | Offline tests |
| App suite | 17/17 passed | Offline tests |
| Original purchase scenarios | 24/24, 73/73 checkpoints, 0 false recommendations | Pure offline rules |
| Semantic challenge regression | 24/24, correct facts and actions, 0 false recommendations | 22 fixed historical response replays, 2 rule paths; 0 provider requests |
| Real transport contract → reply/image ingestion → OCR → reassessment | Passed | HTTP fixture through the production adapter; **not real eBay traffic** |
| Container code, CLI and budget audit | Passed | Actual local deployment |
| Buyer OAuth and application `commerce.message` access | Blocked | Login/consent not completed |
| Real eBay send, seller reply and reassessment | Not executed | Requires verified buyer authorization and an agreed test conversation |

The seven skips are six real PostgreSQL tests without `IBB_TEST_POSTGRES_URL` and the explicitly deferred photo4 test. No test was skipped because a model request budget was exhausted.

An initial frozen-benchmark invocation refused the old baseline fingerprint; the rerun explicitly used source commit `9585428`, with scenarios, gold and scorer unchanged. A deployment check found the new CLI directory unreadable by the host-mapped container user. The directory's code permissions were corrected and the installed CLI passed the repeat check. Credential file permissions were not widened.

## Evidence locations

All current run evidence is under `test/output/ebay-messaging-live-v1/`:

- `final-status.json`: deployed source comparison, native real-message counts, private-token status and retained budget
- `connection-status.json`: deployed endpoints and the missing-login response
- `developer-login.png`: actual required login page
- `logs/shared-tests.txt`, `logs/api-tests.txt`, `logs/app-tests.txt`
- `logs/live-wire-test.txt`: fixture send/read/OCR/reassessment check
- `logs/original24-final.txt`, `original24/benchmark.sqlite3`, `original24/cases/`
- `logs/semantic24.txt`, `semantic24/benchmark.sqlite3`, `semantic24/cases/`
- `logs/deploy-permission-fix.txt`: final successful deployment

Next required human action: sign in on the already-open eBay Developers Program page. Then inspect the existing application's actual OAuth scopes/RuName and have the buyer complete the consent shown by eBay. The agent can continue the remaining setup and checks without consuming the four reserved model requests.
