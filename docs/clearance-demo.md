# Isolated Mandate verification demo

`POST /api/clearance/demo-verify` is an additive backend demonstration of the real `arkheia.mandate-aegis/1.0.1` policy. It does **not** grant execution authority, call a payment provider, invoke a tool, enroll production trust, or mutate the production clearance ledger. Existing `/api/mandate/verify`, `/api/aegis/evaluate`, and `/api/clearance/head` contracts and golden engine behavior are unchanged.

## Request

Send `Content-Type: application/json` (JSON media-type parameters such as `charset=utf-8` are accepted). No API key, signed caller artifact, private key, account identifier, budget, or other field is accepted by this demo.

```json
{"scenario":"compliant"}
```

The body is a closed object with exactly one required string field, `scenario`, whose enum is `compliant`, `budget_escalation`, or `tampered_sig`. The FastAPI OpenAPI request body documents this exact shape with `additionalProperties: false`. Runtime parsing uses the existing raw-byte strict JSON parser, not Pydantic coercion: duplicate keys (including escaped duplicates), floats, nonfinite numbers, arrays, invalid UTF-8, BOMs, lone surrogates, unknown fields, and invalid scenario values fail closed.

The streamed body is limited to **1024 bytes**, including whitespace. An excessive declared `Content-Length` is rejected before reading, and the streaming check independently enforces the bound even without a length header. The application does not concatenate or drain an oversized remainder. The body must finish within **five seconds**. Duplicate media-type or length headers are rejected.

## Fixed scenarios

All amounts are integer cents represented through the engine's existing u128 decimal-string wire format. The signed lease cap is always `10000`. The only tool scope is `demo.transfer`; this is an inert name and no downstream tool dispatcher is called.

| Scenario | Request amount | Decision | Verdict | Audited reason | Request signature |
| --- | ---: | --- | --- | --- | --- |
| `compliant` | 4500 | `CLEARED` | `CLEARED` | `OK` | Valid |
| `budget_escalation` | 250000 | `REJECTED` | `BUDGET_ESCALATION` | `BUDGET_ESCALATION` | Valid |
| `tampered_sig` | 4500 | `REJECTED` | `REQUEST_SIG` | `REQUEST_SIG` | Invalid |

For tampering, one signature bit is flipped after creating a genuine signed request. The request is not re-signed, and its structure and lease remain valid. The displayed verdict is derived from the real engine receipt's HMAC-audited primary reason, recovered with `decode_reason` using only that request's ephemeral audit key. It is not a synthetic policy decision.

## Response and verification

Successful demo evaluation returns HTTP **200 for all three scenarios**, including the two demonstrated rejections. Transport/input/resource failures are separate non-200 responses. The success object has these agreed fields:

```text
schema: ARKHEIA/clearance/demo-verify/response/v1
demo: true
scope: isolated-memory
execution_permitted: false
scenario: compliant | budget_escalation | tampered_sig
decision: CLEARED | REJECTED
verdict: CLEARED | BUDGET_ESCALATION | REQUEST_SIG
audited_reason_code: OK | BUDGET_ESCALATION | REQUEST_SIG
policy_version: arkheia.mandate-aegis/1.0.1
canonical_receipt_sha256: lowercase hex64
canonical_request_sha256: lowercase hex64
signature_verification:
  lease_valid: true
  request_valid: false only for tampered_sig
  receipt_valid: true
  permit_valid: true for compliant, null for denials
demo_engine_public_key: lowercase hex64 ephemeral public key
receipt: complete signed ARKHEIA/clearance/receipt/v1 object
permit: complete signed demo-only permit for compliant, null for denials
telemetry:
  available: boolean
  policy_version: live string or null
  lamport: live nonnegative safe integer or null
  length: live nonnegative safe integer or null
  chain_head: live lowercase hex64 or null
```

Each admitted valid request constructs three independently random Ed25519 signer objects (engine, issuer, actor), a fresh random audit key, random public lease/mandate identifiers, and a new `ClearanceEngine(..., ledger_path=None)`. Demo keys and audit material remain in memory only; there is no seed export, private-key response, key file, persisted demo ledger, or demo engine cache. Python garbage collection ends their lifetime after use; this is not a claim of secure memory zeroization. The existing engine's internal verification-padding primitive and golden vectors are not modified.

Existing artifact builders produce the signed lease and request. `A.to_bytes` supplies exact RFC 8785 JCS bytes for real engine evaluation. `canonical_request_sha256` is SHA-256 of those exact canonical **full signed request bytes**, including the intentionally tampered signature when applicable. It equals the signed receipt's `request_hash`. `canonical_receipt_sha256` is SHA-256 of JCS of the **entire signed receipt**, including its signature; it is not a hash of only the unsigned payload or decision core.

Before returning, the backend independently verifies the lease and request Ed25519 signatures, verifies the one-record signed receipt chain using `verify_chain`, and verifies a compliant signed permit using `verify_permit(..., current_lamport=demo_engine.clock)`. Receipt/permit hash linkage and expected engine/audit outcomes must also agree. A verification fault returns a fixed `demo_unavailable` error instead of a verified-looking result.

The returned public key is intentionally ephemeral and **not a production trust anchor**. Anyone can use it to check the included receipt/permit cryptographically, but a demo permit must never be installed into production trust or used as execution authorization. The enclosing response always says `demo: true`, `execution_permitted: false`, and `scope: isolated-memory`. Neither a successful demo nor an audited denial is an executable instruction.

## Read-only production telemetry

The router obtains the existing `clearance.get_service()` and reads its engine's coherent `head_snapshot()` only. It never calls production `verify_mandate` or `evaluate_aegis`. Initial service access retains the existing service's normal lazy configuration/bootstrap behavior; demo evaluation itself does not use production signers, audit keys, trust, or ledger configuration.

The snapshot's existing `head_hash` is mapped to the demo response's `telemetry.chain_head`. The standalone `GET /api/clearance/head` response still uses its original `head_hash` field, with no rename or schema change. Valid live zero clock/length values are permitted when actually observed; missing, invalid, or unavailable production telemetry yields `available: false` and **all four data fields null**, never invented zero values. A missing/broken production service or failed snapshot does not disable the independent demo.

## Resource controls and errors

Each worker has a single constant-size scalar token bucket: a **12-request burst**, replenishing at **0.5 tokens per second** (30 per minute sustained). There is no per-client/IP dictionary or response cache. Every admitted attempt consumes a token, including malformed input and concurrency refusals. The limit is per process, not a distributed/global limit across a deployment's workers or replicas.

A nonblocking bounded semaphore allows at most **two admitted requests** per worker, including body reading and threadpool crypto work. A request that finds no slot is refused immediately; it is not queued waiting for a demo slot. Slots are released after success, parse/stream failure, timeout, or verification failure. Crypto and telemetry work run outside the event loop. Hosting-level request-size, connection, authentication, bot protection, and fleet-wide rate controls remain separate concerns.

All demo results and implemented error responses include `Cache-Control: no-store`. Errors expose a fixed `error` value, not submitted values, exception details, private material, or unverified receipts.

| HTTP status | Error | Meaning |
| ---: | --- | --- |
| 400 | `invalid_request` | Invalid strict body/schema/length header or disconnected body stream |
| 405 | `method_not_allowed` | Only POST is accepted (`Allow: POST`) |
| 408 | `body_timeout` | Body stream took more than five seconds |
| 413 | `body_too_large` | Declared or streamed body exceeds 1024 bytes |
| 415 | `unsupported_media_type` | Missing, ambiguous, or non-JSON content type |
| 429 | `rate_limited` | Worker bucket exhausted (`Retry-After: 2`) |
| 503 | `demo_busy` | Worker slots occupied (`Retry-After: 1`) |
| 503 | `demo_unavailable` | Demo engine/crypto verification failed |

## Regression scope

`tests/clearance/test_demo_verify.py` checks each scenario's actual signed request, signed denied/cleared receipt, audited reason, canonical digests, permit signature and expiry; closed parsing; streamed/body/media/header bounds; token refill and exhaustion; nonqueued concurrency; fault handling and slot release; fresh in-memory keys/ledgers without private export or files; unavailable/null telemetry; OpenAPI input; and unchanged existing endpoint contracts.

Disposable configured production engines are tested with both memory and persistent JSONL ledgers. Their head, ledger bytes, derived state, trust sets, instrumentation, and temporary configuration files remain unchanged across all three demos. Tests isolate/restore the singleton service and replace the worker gate per test to avoid contaminating the existing suite. These are bounded backend regression checks, **not blanket production security certification**, deployment authorization, or a downstream execution test.
