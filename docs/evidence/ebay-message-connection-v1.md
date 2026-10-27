# eBay message connection: awaiting buyer authorization

## 2026-10-27 Production authorization setup

Developer sign-in completed. The Production IBB keyset's actual **OAuth Scopes for your app** dialog lists `commerce.message` under Authorization Code Grant Type. The same dialog lists `commerce.identity.readonly`; application-token scopes do not include messaging. This confirms the application's displayed grant, while successful user-token Message API calls remain untested.

The Production User Tokens page has no redirect URLs. Selecting OAuth disables sign-in until a redirect is enabled. Starting first RuName creation opened eBay's **Confirm your Legal Address** form, requiring the account holder's verified contact and legal-address details. The account holder has been asked to complete this directly on eBay. No personal profile values are recorded here, and no buyer authorization or real seller send has occurred.

The connector now requests only public data, basic identity read and messages. Basic identity read is needed to obtain the username used to bind replies. Name, email, address and phone scopes are not requested. Grant errors retain allowlisted OAuth error codes without copying provider descriptions. All **23** related offline OAuth/messaging tests passed, and the update was deployed. The shared model allowance remains used **2**, remaining **4**; this setup used **0** model requests.

Evidence: `test/output/ebay-production-granted-scopes-2026-10-27.json`, `test/output/ebay-message-probe-2026-10-27.json`, and `test/output/ebay-oauth-2026-10-27/status.json`. The earlier HTTP 403 was an application-token probe, not a user-token acceptance result. Current next step: account-holder address confirmation, then RuName configuration and buyer consent.

### Address submission and redirect-registration failure

After the account holder reported completing the address step, the portal showed **Failed to add a redirect URL**, no redirect URLs, and a disabled OAuth sign-in button. One retry returned the same generic error. After a fresh reload, Add eBay Redirect URL reopened the legal-address form with empty address fields. The independent Profile & Contacts page also showed the address as missing. The earlier inference that profile data had been saved was therefore incorrect; the address is not yet persisted.

The independent **Primary Contact** edit form was opened so the account holder can save the address separately from redirect creation. No address was guessed, changed or recorded by the agent. Browser console diagnostics contained no error entries and the page provided no WebMCP configuration tools. The underlying HTTP error and root cause are not exposed by these supported diagnostics; a general eBay outage has not been established. The official legacy `GetRuName`/`SetReturnURL` alternatives are deprecated and nonfunctional, so they were not attempted.

The current gate is successful independent profile saving, then redirect creation and buyer consent. Current evidence: `test/output/ebay-runame-create-failed-2026-10-27.png`, `test/output/ebay-profile-address-save-2026-10-27.png`, and the updated `test/output/ebay-oauth-2026-10-27/status.json`. No user token, real send, real reply or model request has been produced; four model requests remain reserved.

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
