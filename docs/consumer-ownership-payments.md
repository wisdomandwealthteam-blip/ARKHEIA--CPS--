# ClearCheck consumer ownership and paid fulfillment

## Consumer API

Consumers do not use shared enterprise API keys or Stripe IDs as credentials. `POST /api/clearcheck/session` with `{}` returns HTTP 201 and `{owner_token}`. This is a random 256-bit capability, not an account system. Only SHA-256 of the token is stored; the internal owner ID is independently random. Keep the token in private browser storage and send `Authorization: Bearer <owner_token>` on all subsequent consumer calls. Never put it in a URL, analytics, console, support screenshots, or logs. Losing browser storage loses access until a reviewed recovery; knowing a report ID, email, or Checkout ID alone is not recovery proof.

| Method | Endpoint | Body / behavior |
|---|---|---|
| POST | `/api/clearcheck/preview` | Existing bounded account payload, owner required. Random `chk_` ID. Internal deterministic digest deduplicates only within the same owner. |
| GET | `/api/clearcheck/report/{check_id}` | Owner required. 404 for missing/not-owned/legacy-unowned; 402 for locked own report; 200 only after owned paid report or active owned trial. |
| POST | `/api/clearcheck/checkout` | `{plan?,check_id?,customer_email?}`. Default single_report requires own check_id. trial_7d may omit check_id; if supplied it must be owned. |
| POST | `/api/clearcheck/trial/exchange` | `{session_id}` plus owner. Only a trial Checkout created for that same owner can be exchanged. Unknown/not-owned/non-trial returns 404; pending is inactive, never paid by URL claim. |
| GET | `/api/clearcheck/trial/status` | Owner required, no query credentials. Finite trial status; optional recurring-subscription UX boolean. |
| POST | `/api/clearcheck/trial/portal` | `{}` plus owner. The signed owned record chooses the customer. Unknown is 404; one-time $1 fallback is 409 explaining that no renewal exists. |
| GET | `/api/clearcheck/orders` | Owner-only safe list: order_id, nullable check_id, plan, status, amount_cents, currency, created_at. No customer/session IDs or consumer PII. |

Private responses use `Cache-Control: no-store`. Owner bootstrap has 8 nonqueued slots, 120/minute shared quota, 10/minute per peer, and at most 1,024 peer entries; full maps reject rather than evicting active quotas. Shared ASGI ingress caps POST/PUT/PATCH bodies at 1 MiB and five seconds, with 16 nonqueued slots and a production 128-token burst/32 per second refill. Owner report, trial status, orders, and public-key GETs have a separate gate with the same slots and production token rate; receipt verification POSTs and webhooks share the body gate. These limits are per process, not distributed, and a shared gate does not guarantee webhook capacity under abuse: configure proxy/CDN rate and body limits, and reserve webhook capacity with a trusted ingress policy. Monetary inputs must be finite numbers in 0..1,000,000,000, never bool/string/NaN/infinity. Jurisdiction is a bounded two-letter code with optional short region suffix; unrecognized valid codes log only `UNKNOWN`. Email, names, identifiers, account counts and strings are bounded, with controls rejected.

New trial success URLs contain no Checkout session ID. The storefront must use its existing owner capability to query `/trial/status`; a success return is pending until the owned report/status confirms payment. Old return URLs may still contain session IDs: the separately deployed storefront must remove them before third-party resources load and must not send them in query strings or persist them. Initial document requests reach hosting infrastructure before client-side cleanup, so configure query-free or redacted edge/access logs and a restrictive referrer policy there. The API accepts no Stripe query capability, and portal rejects arbitrary body customer/session selectors. The historical frontend in this repository is not compatible with this contract.

## Strict paid predicate

Before returning a Checkout URL the server validates the actual provider session and durably saves its session ID, owner, random order ID, plan/check, expected price, USD currency, mode, live/test classification, exact metadata and client reference. Pricing is frozen per purchase, never rechecked against a later configuration price.

Both signed `checkout.session.completed` and `checkout.session.async_payment_succeeded` require `payment_status=paid` and exact agreement with the saved purchase, including integer amount (not bool/float), currency, mode, session and event live/test booleans, complete metadata, and client reference. Report reference and metadata cannot conflict. Wrong bindings are ignored without consuming the event; unknown actual consumer sessions are retryable 503, never legacy metadata fallback. A valid purchase can later be retried after persistence becomes available. Non-consumer subscription events continue through the enterprise handler.

Entitlement, order status and event ID commit in one locked, fsynced atomic write. Duplicate events and different success events for one paid session cannot move paid timestamps, extend a trial, revive a cancellation or duplicate orders. Trial payment is exactly $1 USD, expires seven days after the signed success timestamp (bounded against future time), and is separate from permanent report unlocks. Revocations are durably reserved even if cancellation arrives before completion. Signature construction/verification remains unchanged; webhook aliases share the real verifier and never use owner/API-key auth.

An owned report's `unlocked` flag alone is insufficient: access requires a matching paid owner/order and processed event, or an explicitly reviewed legacy recovery. Trial records also require a processed paid event and an expiry no later than seven days after the recorded payment processing time. Missing or stale linkage denies access without rewriting existing records; investigate against a consistent backup and authoritative provider evidence.

## Configuration and persistence

Persist `CPS_CLEARCHECK_STORE_PATH` and `CPS_BILLING_STORE_PATH` on the mounted disk. Consumer checkout classifies `STRIPE_SECRET_KEY` as live (`sk_live_` or `rk_live_`) or test (`sk_test_` or `rk_test_`). A `price_` ID, publishable key, or unknown prefix is not a secret key. Production rejects test keys unless `CPS_ALLOW_STRIPE_TEST_MODE=true` is explicitly set. **Test-mode payments grant normal persisted access:** enable this only on an isolated Sandbox deployment and store, never on a public live-payment deployment. Remove the opt-in before using live payments. Stripe restricted keys must have the permissions required for the APIs in use.

For `single_report`, optional `STRIPE_PRICE_ID=price_...` selects an active one-time USD Stripe Price in the same live/test mode, with an integer unit amount of 1..99,999,999 cents. Its amount is frozen in the purchase. If absent or blank, `CPS_CLEARCHECK_PRICE_CENTS` supplies inline USD pricing (default `999`, same bounds); it is ignored when `STRIPE_PRICE_ID` is set. The price ID is never used to classify the secret key. Production returns use the approved HTTPS `PUBLIC_BASE_URL` (`https://ericscott.ai` by default, or `https://www.ericscott.ai`) and never fall back to request Host. Keep all secret values server-side.

With neither trial price variable set, trial_7d is a one-time $1 seven-day purchase without renewal. Configuring exactly one of `STRIPE_TRIAL_SETUP_PRICE_ID` and `STRIPE_MONTHLY_PRICE_ID` is an error. With both configured, Stripe Prices are retrieved and checked for active, matching environment, USD, positive bounded amounts, $1 nonrecurring setup, and a recurring monthly product. Checkout's actual initial total must still be $1. Configure products only after product/payment review; do not promise recurring cancellation for the payment-only fallback.

For an **isolated Render Sandbox** using the one-time report Price and payment-only seven-day access, set:

| Render variable | Expected value |
|---|---|
| `CPS_ENV` | `production` (Render is production regardless) |
| `CPS_ALLOW_STRIPE_TEST_MODE` | `true` |
| `STRIPE_SECRET_KEY` | Stripe Sandbox `sk_test_...` or suitably permitted `rk_test_...` |
| `STRIPE_PRICE_ID` | Sandbox `price_...` for the active one-time USD report Price; omit to use inline `CPS_CLEARCHECK_PRICE_CENTS` instead |
| `CPS_CLEARCHECK_PRICE_CENTS` | Optional integer cents, default `999`, only used without `STRIPE_PRICE_ID` |
| `STRIPE_TRIAL_SETUP_PRICE_ID`, `STRIPE_MONTHLY_PRICE_ID` | Both unset for $1 nonrenewing access; alternatively set both to the matching Sandbox Prices described above |
| `PUBLIC_BASE_URL` | `https://ericscott.ai` or `https://www.ericscott.ai` |
| `CPS_CLEARCHECK_STORE_PATH` | A writable persistent, isolated store, e.g. `/opt/render/project/src/data/clearcheck_checks.json` |
| `CPS_BILLING_STORE_PATH` | A writable persistent, isolated store, e.g. `/opt/render/project/src/data/subscriptions.json` |
| `STRIPE_WEBHOOK_SECRET` | Sandbox endpoint's `whsec_...`; required to fulfill paid sessions, not to create them |

Register the Sandbox webhook endpoint (for example `https://<backend>/api/stripe/webhook`) for `checkout.session.completed` and `checkout.session.async_payment_succeeded`; a checkout return alone does not grant access. Test deliveries must match the saved test-mode purchase. The request also requires an owner bearer token and, for `single_report`, an owned check ID. The historical in-repository frontend sends `X-API-Key` instead and cannot use these consumer endpoints without a separate ownership integration. `POST /billing/create-checkout-session` is a separate API-key-authenticated enterprise subscription checkout: it uses `STRIPE_PRICE_ID_PRO` or `STRIPE_PRICE_ID_ENTERPRISE` and `STRIPE_SECRET_KEY`, not the consumer mode classifier or `STRIPE_PRICE_ID`.

The original checks/events JSON gains version-2 owners, purchases, orders, trials and revocation sections additively. Old records, paid flags, event IDs and unknown legacy metadata are retained. Reads never silently reset corrupt data. Version-2 missing sections, malformed structures, duplicate JSON keys, NaN/infinity and inconsistent security linkage fail retryable/unavailable without overwriting the original. Historical trial SQLite remains intact for operator review but cannot grant consumer ownership.

Both JSON stores use an OS flock plus thread lock, bounded waits, private file modes, unique temporary files, flush/file fsync, atomic replace and directory fsync. A failure after replace but before directory fsync still responds 503; replay then finds the complete transaction, never partial entitlement. This supports several processes sharing one POSIX disk, not horizontal instances with separate disks. Storage grows with legitimate records; monitor disk/latency, enforce retention by reviewed product policy, and migrate to SQLite/Postgres before larger-scale service. Back up JSON and old trial SQLite while writers are stopped or under their locks. Keep file permissions private.

## Legacy and lost-capability recovery: offline review only

There is deliberately **no public claim/recovery endpoint** and no automatic legacy webhook acceptance. A known deterministic legacy check ID or copied Stripe session is insufficient. Never create an expected purchase from webhook metadata after delivery merely to make a replay unlock.

For a historically paid, unowned report, an authorized operator must (1) stop writers or take a consistent backup; (2) independently verify the historical payment/customer and claimant's relationship using private provider records, not a self-asserted email/ID; (3) have a second reviewer approve the linkage; (4) privately obtain the claimant's newly issued internal owner ID through trusted support/admin tooling, without exposing their token; and (5) record a private evidence bundle and SHA-256 review digest. No live payment or webhook fabrication is necessary or authorized by this implementation.

Only after that approval, the offline Python function `clearcheck_store.recover_reviewed_legacy_check(legacy_check_id, owner_id, review_digest)` may be invoked on the appropriate protected store. It is **not wired to any HTTP route** and must not be exposed to consumers. The digest is an audit reference, not cryptographic identity proof. The function checks an existing real owner, requires an unowned already-paid legacy row, preserves that original row, and creates a new random owner-bound report copy while atomically recording the approved review reference. Repeating exactly the same approved recovery is idempotent; another owner/review cannot reassign it. Return only the new report ID through the private support channel. Lost-capability access to an already-owned report, legacy trials, or unbound pending payments is **not** handled by this function: retain the records and use an approved remediation/refund/manual evidence process; never resurrect expired trials or grant fresh seven days from a legacy session ID.

If corruption is detected, preserve and hash the corrupt file and backups privately, return 503, investigate and restore a known-good consistent snapshot or reconstruct only from reviewed authoritative evidence. Do not delete the file to clear an outage: that would erase ownership/payment linkage. If a Checkout creation succeeded upstream but local persistence failed, do not return its URL. Preserve the incident for provider/admin review; do not infer entitlement from an unbound callback.

## Verification boundary

Tests use local mocked provider APIs and real local Stripe webhook signatures. They exercise ownership, immutable amount/currency/environment/metadata matching, async payment, restart/concurrent processes, corrupt files, full disk/fsync/replace failures, interrupted writes, and offline recovery. They do not prove the separate storefront's browser ownership, deployed SPA rewrites, edge logging or CORS settings, actual live webhook registration, or an actual paid delivery. Those require separately authorized deployment review and staging/test payment sign-off; do not infer them from local tests.
