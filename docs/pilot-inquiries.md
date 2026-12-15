# Public pilot inquiries

`POST /api/pilot/inquiries` is an anonymous intake endpoint on the API-only ARKHEIA CPS backend. It is intended for the separately deployed Render storefront at `https://ericscott.ai`. It does not require an API key, browser owner capability, cookie, Stripe account, or email provider. Existing enterprise, owner-capability, payment, and webhook authentication remains unchanged.

## Request and receipt

Send `Content-Type: application/json` with exactly these three required string fields:

```json
{
  "name": "Pilot contact",
  "work_email": "contact@example.com",
  "workflow_note": "Describe the workflow you want to evaluate."
}
```

Strings are trimmed before their length is checked. `name` must contain 1–100 characters, `work_email` 1–254, and `workflow_note` 1–1000. Numeric values, booleans, nulls, arrays, objects, missing fields, and additional fields are rejected. Duplicate JSON keys, malformed UTF-8/JSON, and nonstandard numeric constants are rejected. The request body must not exceed 16 KiB, including JSON escaping and whitespace.

The email validator accepts ordinary unquoted ASCII mailbox syntax with a dotted domain, a local part of at most 64 characters, and valid domain labels. It rejects spaces, malformed addresses, and internationalized/unquoted Unicode mailboxes; an internationalized domain can be supplied in ASCII punycode. It does not perform DNS checks, verify mailbox ownership, or prohibit personal email providers.

Do not submit account numbers, card numbers, financial records, credentials, or other sensitive workflow details. Runs containing at least 12 digits separated by spaces, hyphens, common punctuation, or line breaks are rejected in every field. This is a conservative pattern check, not comprehensive sensitive-data detection. Unsafe control/format characters are rejected, including tabs, NUL, escape sequences, and Unicode bidirectional controls. Normal LF and CRLF line breaks are allowed only in `workflow_note`; bare carriage returns are rejected.

Only a completed durable commit returns HTTP **201**:

```json
{"status":"received","inquiry_id":"inq_0123456789abcdef0123456789abcdef"}
```

The identifier is `inq_` followed by the 32 lowercase hexadecimal characters of a random UUID. The response contains no submitted fields or timestamps and carries `Cache-Control: no-store`. **“Received” means recorded in the private durable inquiry log. It does not mean an email was sent, a person reviewed it, or a pilot was approved. No email delivery is configured or guaranteed.**

## Failure and admission behavior

| HTTP status | Meaning |
| --- | --- |
| 400 | Malformed JSON or invalid/interrupted transport framing |
| 408 | Body stream did not complete within five seconds |
| 413 | Body exceeded the pre-buffer 16 KiB cap |
| 415 | A single `application/json` Content-Type is required |
| 422 | Request does not satisfy the three-field contract |
| 429 | Public intake rate quota exhausted; `Retry-After: 1` |
| 503 | Intake slots busy, or persistence unavailable/corrupt/full; `Retry-After: 1` |

Error bodies are generic and contain no submitted values, file paths, or underlying exception text. POST success/error responses carry `Cache-Control: no-store`. Existing outer CORS permits `https://ericscott.ai`, `https://www.ericscott.ai`, and `https://arkheia-cps-web.onrender.com`, among the existing approved exact origins. Preflight needs only the `content-type` header; do not add browser API keys. CORS is a browser restriction, not authentication: nonbrowser clients can submit anonymously.

A dedicated process-level token bucket allows a burst of 12 requests and refills one token per second. Two nonqueued slots cover streaming, validation, and recording. These limits apply in development and production; invalid requests consume quota. No client/IP map is allocated, and `X-Forwarded-For`/`X-Real-IP` cannot bypass the global quota. The intake bucket is separate from the existing consumer/webhook bucket. This is a bounded public-pilot safeguard, not a full anti-spam or distributed denial-of-service service. All users share the quota; a determined caller can temporarily exhaust it. Before higher-volume rollout, add provider-edge abuse protection and migrate to a transactional database rather than increasing JSON writer counts.

Clients should use bounded retry with backoff for 429/503, honor `Retry-After`, and retain form input until a 201 receipt arrives. There is no idempotency key in this contract. A retry after a lost response or a directory-fsync failure may produce a second record. A 503 never claims success, even if atomic replacement occurred before durability confirmation failed. Operators should reconcile duplicate contacts during review.

## Deployment and storage

`CPS_PILOT_INQUIRY_STORE_PATH` defaults to `data/pilot_inquiries.json`. `02_render-1.yaml` explicitly sets it to:

```text
/opt/render/project/src/data/pilot_inquiries.json
```

This is inside the existing `arkheia-cps-data` persistent disk mount. Apply that environment setting to an existing Render service if its environment is maintained manually; a checked-in Blueprint alone does not change a live service. Keep the existing disk, single instance/process, and Uvicorn `--no-access-log` start command. The endpoint needs no new provider secrets. No production inquiry, payment, or subscription records are migrated or reset by this change.

The file is created on the first valid successful inquiry. Its structure is:

```json
{
  "schema_version": 1,
  "inquiries": {
    "inq_0123456789abcdef0123456789abcdef": {
      "name": "Pilot contact",
      "work_email": "contact@example.com",
      "workflow_note": "Describe the workflow you want to evaluate.",
      "inquiry_id": "inq_0123456789abcdef0123456789abcdef",
      "received_at": "2026-12-14T12:00:00+00:00"
    }
  }
}
```

Recording holds a process lock and POSIX `flock` over the read/modify/write operation. Replacement uses an owner-only temporary file, file flush/fsync, atomic rename, and parent-directory fsync. New store and lock files have permissions `0600`; newly created directories use `0700`. The existing disk directory may already have different permissions: restrict access at the service/operator level. This is durable plaintext containing personal contact data, not encrypted or authenticated tamper-proof storage, and the disk is not a backup.

Existing data is validated before every write. A corrupt, inaccessible, oversized, or full store returns 503 without silently resetting or overwriting it. The store caps are 10,000 inquiries and 16 MiB of encoded JSON, whichever is reached first. These caps bound read memory and growth; operators must archive/delete reviewed records before capacity is reached. An unavailable inquiry store does not change `/health` liveness or unrelated enterprise/payment services. `/ready` continues to check its existing billing and ClearCheck dependencies; it is not a probe of pilot storage.

## Private retrieval and retention

There is **no public GET/list/export endpoint**, and receipt IDs grant no read access. The data directory is not served as static content. Normal backend logs contain only `status=received inquiry_id=...`, or `status=unavailable`; they do not contain contact details, request bodies, headers, IPs, or persistence exceptions.

An authorized operator can inspect or securely export the JSON file through a private Render shell or an approved disk backup workflow. For a consistent snapshot, hold the same lock while reading. In a private shell, this example exports to an owner-only file without printing inquiry data into application logs:

```sh
umask 077
python - <<'PY' > /tmp/pilot-inquiries-private.json
import json
from cps_backend.config import settings
from cps_backend.services import pilot_inquiry_store as store
from cps_backend.services.durable_json import locked_file
with locked_file(settings.pilot_inquiry_store_path, store._lock):
    snapshot = store._read(settings.pilot_inquiry_store_path)
print(json.dumps(snapshot, indent=2))
PY
```

Transfer that snapshot only through an approved private channel; `/tmp` is ephemeral, not the durable log. Delete the export after review. Do not paste the file into public issues, browser consoles, shared terminal transcripts, or monitoring logs. Restrict disk and backup access to the people handling inquiries.

There is no automatic TTL or retention job. Recommended operating policy: review incoming inquiries regularly, set a documented retention period for contact/workflow data (for example, delete declined/inactive inquiries within 90 days), and process deletion requests through the authorized operator workflow. This recommendation is not an implemented scheduled deletion or a legal retention requirement. The operator owns the actual policy and backup retention. Before offline archival/deletion, take a private backup and stop intake or hold `locked_file` for the entire read/modify/write operation; preserve the versioned structure and use `atomic_write` for the updated file. Never edit the live JSON with an unlocked editor or replace it with an empty file to fix corruption. Validate and restore a known-good backup under the same lock.

## Local verification

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest tests/test_pilot_inquiries.py -q
python -m pytest -q
python -m compileall -q cps_backend arkheia_clearance vendor/arkheia-receipts/python
python -m pip check
```

Tests use in-process clients and temporary files, fault-inject file/directory-fsync and replacement failures, and exercise real validation, CORS, production auth boundaries, quotas, concurrent slots, restart persistence, and private errors. No live backend, email provider, or payment service is called by the pilot tests.
