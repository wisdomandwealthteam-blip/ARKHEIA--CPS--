# ARKHEIA 7™ — Deterministic Agent Gate

**Version 1.0.1 · Brand 7™ · Publisher ARKHEIA GROUP**

Website: [ericscott.ai](https://ericscott.ai).

A deterministic pre-execution agent gate providing Mandate verification and Aegis-Swarm evaluation through the CPS FastAPI backend. The backend also retains deterministic auto and housing risk evaluation, subscription billing via Stripe, and ClearCheck verification APIs.

## Production architecture

The public ARKHEIA storefront is a separate Render frontend deployment mapped to `https://ericscott.ai` and `https://www.ericscott.ai`. Its sole canonical production origin is `https://ericscott.ai`. Public SEO metadata, readable initial HTML, `robots.txt`, and `sitemap.xml` belong in that frontend deployment.

`https://arkheia-cps-10.onrender.com` is the API-only Render service. Its start command remains:

```sh
uvicorn cps_backend.main:app --host 0.0.0.0 --port $PORT --no-access-log
```

It does not mount the historical consumer frontend, serve marketing HTML, or run an SSR frontend. Requests for the old frontend paths and assets return JSON 404 responses. FastAPI's interactive `/docs` and `/redoc` remain developer API documentation, not public marketing pages.

`GET /robots.txt` returns HTTP 200 `text/plain`:

```text
User-agent: *
Disallow: /
```

Backend responses also carry `X-Robots-Tag: noindex, nofollow`. Robots directives are crawler instructions, not authentication, and do not guarantee immediate removal of previously indexed URLs.

`GET /health` returns exactly `{"status":"ok"}`. The async handler has no dependencies and performs no database, filesystem, network, or thread-pool work. `HEAD /health` also returns 200. This is process liveness, not a database or third-party readiness check. An external monitor can use it; the endpoint alone does not configure UptimeRobot or guarantee avoidance of restart/cold-start latency.

Production CORS always permits `https://ericscott.ai`, `https://www.ericscott.ai`, the default Render frontend `https://arkheia-cps-web.onrender.com`, and the existing historical `https://fairnes.netlify.app` origin, plus exact HTTPS origins listed in the comma-separated `CPS_ALLOWED_ORIGINS` environment variable. For additional deployments, set:

```text
CPS_ALLOWED_ORIGINS=https://additional-approved-frontend.example
```

Omitting the variable retains the four built-in origins. Review optional stale entries: each configured origin is allowed to make credentialed browser requests. Wildcards, HTTP origins in production, and URLs with paths are rejected. CORS is a browser policy, not API authentication; it does not change the approved payment return origins. This inquiry addition does not alter the existing CORS allowlist.

## Public API metadata and endpoints

`GET /openapi.json` advertises `ARKHEIA 7™ — Deterministic Agent Gate` and product version `1.0.1`. Its `info.x-commercial` extension identifies the brand, publisher, website, and proprietary license. Internal imports remain `cps_backend` and `arkheia_clearance`.

- Clearance: `POST /api/mandate/verify`, `POST /api/aegis/evaluate`, `GET /api/clearance/head`.
- Health and risk: `GET /health`, `POST /risk/auto`, `POST /risk/housing`, `POST /risk/aggregate`.
- Billing: `POST /billing/create-checkout-session`, `POST /billing/create-portal-session`, `GET /billing/status`.
- Signed Stripe webhooks: `/api/stripe/webhook`, `/billing/webhook`, `/api/clearcheck/webhook`.
- ClearCheck: `POST /api/clearcheck/preview`, `POST /api/clearcheck/checkout`, `GET /api/clearcheck/report/{check_id}`, `GET /api/clearcheck/trial/status`, `POST /api/clearcheck/trial/portal`.
- Governance: `POST /api/governance/check`, `GET /api/governance/checks/{receipt_id}`.
- Receipt gateway: `POST /v1/verify-receipt`, `GET /v1/public-keys`.
- Platform checks: `POST /api/settlement/check`, `POST /api/provenance/check`, `POST /api/custody/check`, `POST /api/edge/check`.
- Anonymous pilot intake: `POST /api/pilot/inquiries`; exactly `name`, `work_email`, and `workflow_note` strings. HTTP 201 means durably recorded, not emailed. No public retrieval endpoint. See [the contract, deployment, and private retention guide](docs/pilot-inquiries.md).

## Billing and persistent data

For the separated production storefront, set `PUBLIC_BASE_URL=https://ericscott.ai` in Render so Stripe success, cancel, and portal callbacks return to the public frontend rather than the API-only domain. The existing URL validator and fail-closed behavior remain unchanged. Missing `PUBLIC_BASE_URL` retains the historical request-origin fallback; production must configure the public storefront explicitly. Local development may use a local frontend URL override.

Keep `STRIPE_WEBHOOK_SECRET` configured for the existing Render webhook endpoint. All aliases share raw-body signature verification and disk persistence. No checkout, webhook replay, payment, or production data migration is needed for this architecture change.

`CPS_CLEARCHECK_STORE_PATH` defaults to `data/clearcheck_checks.json`. Keep it on the existing persistent disk at `/opt/render/project/src/data` and use one instance/process for this JSON-backed store. Store contents must never be publicly served. This change does not migrate, reset, or alter existing disk records.

`CPS_PILOT_INQUIRY_STORE_PATH` defaults to `data/pilot_inquiries.json`; the Render Blueprint points it at `/opt/render/project/src/data/pilot_inquiries.json` on the same disk. It contains private contact/workflow data with receipt IDs and UTC timestamps. Only a successful fsynced commit yields a receipt; storage failures return retryable 503. No email provider or automatic retention job is configured. Authorized operators must privately retrieve, review, back up, and retain/delete records as described in [the inquiry guide](docs/pilot-inquiries.md).

## Development and regression tests

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
uvicorn cps_backend.main:app --reload
```

The historical `frontend/`, `clearcheck_frontend/`, `static/clearcheck/`, and unmounted `consumer_site` module are retained for source/build reference only. They are not part of the API's public routing and must not be remounted to solve storefront SEO. The historical ClearCheck frontend does not implement the current owner-capability contract and must not be deployed for payments. Update and deploy the standalone frontend repository on Render instead.

Before deploying the session-free trial return, coordinate the standalone storefront: it must retain the browser owner capability, query owner-authenticated trial status without a session ID, and treat the return as pending until the server confirms payment. Review its SPA rewrites separately: API and webhook paths must not fall through to the SPA, and direct application paths must resolve on both approved storefront domains. This repository does not contain that deployment's rewrite configuration.

## Security and license

Tenant identifiers are opaque SHA-256 digests of API keys. Raw keys are never stored in tenant IDs, log lines, or Stripe metadata. Unauthenticated requests in development fall back to the FREE tier, not a privileged tier. Validation diagnostics redact submitted sensitive values.

Proprietary commercial software. Copyright (c) Eric A. Scott / ARKHEIA GROUP. All rights reserved. Public metadata does not grant an open-source license.
