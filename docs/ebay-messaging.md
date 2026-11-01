# eBay buyer messaging

The Production connector uses eBay Commerce Message v1: `sendMessage`, `getConversations`, and `getConversation`. Browse application credentials do not authorize buyer messages. A buyer must consent to these user-token scopes:

- `https://api.ebay.com/oauth/api_scope`
- `https://api.ebay.com/oauth/api_scope/commerce.identity.readonly`
- `https://api.ebay.com/oauth/api_scope/commerce.message`

The identity scope is used to bind the connection to the buyer's username. Name, email, address and phone scopes are not requested.

The application keyset must also permit the requested scopes. Until an authorized buyer token successfully reads conversations and returns its Identity API username, connection status stays unverified. An app key or successful product search is not evidence of message permission.

## Authorization

`BuyerOAuth` supports authorization-code exchange, state validation with a ten-minute expiry, refresh, serialized cross-process refresh, and application/environment binding. `EBAY_REDIRECT_URI` is the registered eBay RuName, not an arbitrary callback URL. The registered accepted URL must receive the authorization result. This local trial does not create public ingress or expose its API as an OAuth callback.

`scripts/connect_ebay_buyer.py` operates on `--root`, which must be the same runtime directory used by API and worker (`/app/runtime` in Docker). `begin` returns the consent URL; `complete` accepts the returned URL through hidden input. Alternatively, `import --token-file` accepts an existing private JSON file containing `refresh_token`. Neither command accepts secrets as command-line arguments or prints tokens. `complete`, `import` and `verify` require `--listing-id` so permission checks cannot query an unrestricted inbox. The operator handles this setup; buyers do not need to run commands.

`BuyerOAuth.verify` requires a numeric listing reference. `POST /messaging/buyer/verify` requires an imported tracker ID and adds that listing's reference and seller filters. It does not expose a general inbox endpoint. Identity verification requests only basic account identity, not private contact scopes.

Tokens live in `.ebay-buyer-oauth.json` in the persistent runtime volume with mode 0600. A private atomic replacement and file lock protect refreshes. The file and intermediate files are ignored by Git. Runtime database/attachment exports deliberately exclude this credential file: moving a backup to a new volume requires reconnecting the buyer account. Restarting existing containers retains the original token file.

## Per-listing operation

Seller questions pass through the separate `seller_message.polish_seller_message` step when a draft is created. It adds a friendly opening, natural wording for common evidence requests and thanks, while preserving conditional access, exact conflict readings and safety limits. One question is a short paragraph; multiple questions use bullets. Follow-ups acknowledge a reply only when one was received after earlier outreach. This deterministic wording step makes no model calls and adds no purchase promise.

Each new request stores both internal `question_text` and the final seller-facing `text`, with `message_style_version`. The UI, approval and transport use the same final text; the transport does not rewrite an approved message. Regeneration reuses an equivalent draft or invalidates a changed draft. Already-sent messages and provider receipts are never retroactively rewritten. Existing unsent legacy drafts receive the new style when regenerated through assessment.

After connection, the current listing offers **Enable automatic seller messages**. This approves up to three questions and reply collection for that listing, seller and selected variant. `POST /messaging/trackers/{tracker_id}/enable` requires the current revision and confirmation; `additional_messages` can restrict the approval to one, two or three messages. A one-message approval is bound to the reviewed draft ID, so changed questions require fresh approval. Simulated/manual listings cannot enter the real channel. A changed listing binding stops dispatch.

When the send allowance is used, the worker keeps polling only the approved conversation but does not post the next draft. The UI displays **Approve another seller question**. Duplicate approvals cannot expand the allowance twice, and an older worker cannot overwrite a new approval checkpoint. Existing known receipts can finish their local commit without a new send even when the allowance is used. Unknown dispatches remain blocked.

The worker sends the current executable draft, saves the eBay message ID and receipt, resolves the conversation using the listing reference and that message ID, and records the request as sent through `ebay_message_api`. A known successful receipt is reused after restart. Dispatch intent is committed before the POST. An interrupted or unknown dispatch is blocked rather than automatically reposted. A successful API send and a simulated provider receipt have different audit event types.

Replies are polled without a public webhook, starting at thirty seconds and backing off to five minutes while idle. Read timeouts can retry without repeating a known send. Only the bound seller-to-buyer messages in the bound conversation are accepted; messages older than activation are excluded. IDs and immutable content are deduplicated, while changing `readStatus` does not create a new reply. Replies enter the same durable evidence/event path as other seller evidence, invalidating the old result and enqueueing reassessment. Closed purchase tasks stop polling.

PNG/JPEG attachments are fetched only from HTTPS eBay image hosts, without the buyer token or redirects, with byte/pixel limits. OCR may suggest the view, but offered-unit association remains unknown until supported separately. Unsupported attachments are recorded as requiring manual review and do not become verified image evidence. Download failures retain the inbox record for retry.

## Cost and acceptance

OAuth, sending and polling do not call an LLM. Reassessment may call one when the deployed provider is live. During connection acceptance the trial runs with `LLM_PROVIDER=offline` to preserve the remaining four requests. Rule-based reassessment and transport fixtures must be labelled separately from real eBay send/read evidence and real semantic-model acceptance.

Official references: [Buy Communication Guide](https://developer.ebay.com/develop/guides/buy/buy-communication-guide), [OAuth authorization](https://developer.ebay.com/develop/guides/sell/authorization), [Commerce Message OpenAPI](https://developer.ebay.com/api-docs/master/commerce/message/openapi/3/commerce_message_v1_oas3.json).
