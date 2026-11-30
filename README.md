# ARKHEIA 7™ — Deterministic Agent Gate

**Version 1.0.1 · Brand 7™ · Publisher ARKHEIA GROUP**

Website: [ericscott.ai](https://ericscott.ai).

A deterministic pre-execution agent gate providing Mandate verification and
Aegis-Swarm evaluation, exposed through the existing CPS FastAPI backend.
The backend also retains deterministic auto and housing risk evaluation,
subscription billing via Stripe, and the ClearCheck consumer frontend.

This is a public product-branding update, not a package or API migration.
Internal imports remain `cps_backend` and `arkheia_clearance`; existing
routes, CORS configuration, error handling, and Stripe/ClearCheck flows remain
compatible.

## Public API metadata

`GET /openapi.json` advertises the exact title
`ARKHEIA 7™ — Deterministic Agent Gate` and product version `1.0.1`.
Its `info.x-commercial` extension identifies the product, brand, version,
publisher, website, and proprietary license. The OpenAPI contact uses
ARKHEIA GROUP and the website above; no contact email or legal-document URL
is declared. Interactive API documentation remains at `GET /docs`.

### Existing endpoints

- Clearance: `POST /api/mandate/verify`, `POST /api/aegis/evaluate`,
  `GET /api/clearance/head`.
- Health and risk: `GET /health`, `POST /risk/auto`, `POST /risk/housing`,
  `POST /risk/aggregate`.
- Billing: `POST /billing/create-checkout-session`,
  `POST /billing/create-portal-session`, `GET /billing/status`,
  `POST /api/stripe/webhook` (compatibility aliases: `/billing/webhook`,
  `/api/clearcheck/webhook`; all intentionally omitted from the public schema).
- ClearCheck: `POST /api/clearcheck/preview`, `POST /api/clearcheck/checkout`,
  `GET /api/clearcheck/report/{check_id}`, `GET /api/clearcheck/trial/status`,
  `POST /api/clearcheck/trial/portal`.
- Governance: `POST /api/governance/check`,
  `GET /api/governance/checks/{receipt_id}`.
- Receipt gateway: `POST /v1/verify-receipt`, `GET /v1/public-keys`.
- Platform checks: `POST /api/settlement/check`, `POST /api/provenance/check`,
  `POST /api/custody/check`, `POST /api/edge/check`.

## License

Proprietary commercial software. Copyright (c) Eric A. Scott / ARKHEIA GROUP.
All rights reserved. The public metadata does not grant an open-source license.

## Structure

Backend code lives at the repository root in `cps_backend/`:

- `main.py` — FastAPI app assembly
- `config.py` — environment-driven settings
- `product_metadata.py` — public title, brand, version, publisher, website, and license
- `routers/` — `/health`, `/risk/auto`, `/risk/housing`, `/risk/aggregate`, `/billing/*` endpoints
- `services/` — risk evaluation logic, auth, rate limiting, billing, tier logic
- `schemas/` — Pydantic request/response models
- `models/` — data models
- `utils/` — logging, redaction, and shared utilities

Tests live in `tests/` and run with `pytest`.

## ClearCheck frontend on Render

ClearCheck™ is served at **https://arkheia-cps-10.onrender.com/** by the same
`cps_backend.main:app` process as its API. `/clearcheck` opens account entry
directly; existing `/?tab=clearcheck` and Stripe return queries also work.
The separate ericscott.ai/ClearGate deployment is not involved.

Maintainable React source, public assets, the npm lockfile, and frontend tests
live in `clearcheck_frontend/`. The committed production bundle lives in
`static/clearcheck/`. The existing Render build command remains
`pip install -r requirements.txt`; it does not need Node at runtime or during
deployment. Rebuild and commit the static output whenever frontend source changes:

```bash
npm ci --ignore-scripts --prefix clearcheck_frontend
npm test --prefix clearcheck_frontend
npm run build --prefix clearcheck_frontend
npm run check:build --prefix clearcheck_frontend
python -m pytest -q
```

`check:build` rebuilds into a temporary directory and compares all output bytes
against the committed files. `build-info.json` records a SHA-256 commitment to
the frontend source/configuration; it is build provenance, not a report signature.
The frontend CI workflow rejects stale bundles. The historical `frontend/`
directory remains only for compatibility/reference and its regression tests;
it is not served by the Render root. No Netlify runtime or deployment is required.

### Same-origin behavior and local development

All active frontend API requests are relative: `/api/clearcheck/*`, other
`/api/*` gates, `/billing/*`, `/risk/*`, and `/health`. There is no browser API
origin override. Account numbers retain the original browser-side masking
algorithm before submission; deterministic backend Check IDs and disclosures
are unchanged. Report access remains server-enforced, never granted by a return
query. The service worker never intercepts APIs, billing, docs, or credential
query traffic.

```bash
uvicorn cps_backend.main:app --reload  # API plus committed frontend on :8000
npm run dev --prefix clearcheck_frontend  # optional hot reload on :5173
```

Vite proxies the relative backend paths to `http://127.0.0.1:8000` in local
development. In production they remain on the current Render origin, without
a CORS dependency. Existing CORS settings are retained for older external clients.
Only known SPA pages and public assets are served: unknown APIs, missing assets,
private files, and arbitrary paths remain 404s, not the HTML shell.

### Stripe and persistent disk configuration

Consumer Stripe success/cancel/portal returns use validated `PUBLIC_BASE_URL`
when configured; otherwise they use the current request base URL. Non-request
service calls can use `RENDER_EXTERNAL_URL` (then localhost for local work).
For a pinned production origin, set `PUBLIC_BASE_URL` to
`https://arkheia-cps-10.onrender.com`. Do not set it to ericscott.ai or the old
Netlify URL. Invalid configured values fail closed rather than creating a
checkout with an unsafe redirect. The legacy `CPS_FRONTEND_BASE_URL` is not a
consumer redirect source.

Keep `STRIPE_WEBHOOK_SECRET` set to the signing secret for
`https://arkheia-cps-10.onrender.com/api/stripe/webhook`. Both
`/api/clearcheck/webhook` and `/billing/webhook` remain compatibility aliases,
sharing the same raw-body signature verification. Never paste secrets into source.

`CPS_CLEARCHECK_STORE_PATH` remains configurable, defaulting to
`data/clearcheck_checks.json`. With the existing Render repository directory and
persistent disk mount, this resolves to
`/opt/render/project/src/data/clearcheck_checks.json`. Keep the store on that
disk and use one process/instance for this JSON-backed store. Frontend static
files are outside the data directory and cannot expose records through static
serving. No disk contents are migrated or reset by this frontend consolidation.

Signed, paid one-time `checkout.session.completed` events (and delayed
`checkout.session.async_payment_succeeded` events) unlock an existing check
using `metadata.check_id`, falling back to `client_reference_id`. Current
checkouts carry `purpose=clearcheck_unlock`. Historical marker-free checkouts
must carry an explicit metadata check ID or a `chk_` client reference and no
other product/plan marker. Metadata takes precedence; unrelated subscriptions
and trials do not permanently unlock reports. Duplicate event IDs are no-ops;
unknown checks or disk failures return 503 so Stripe can retry. This does not
replay previously failed production events automatically.

## Security notes

- Tenant identifiers are opaque SHA-256 digests of API keys — raw keys are
  never stored in tenant IDs, log lines, or Stripe metadata.
- When `CPS_REQUIRE_AUTH` is false (dev mode), unauthenticated requests
  fall back to the FREE (most restricted) tier — never a privileged one.
- Sensitive request fields (`vin`, `customer_email`, API keys) are masked
  before appearing in logs or validation-error responses
  (see `cps_backend/utils/redaction.py`).

## Setup

See `requirements.txt` for dependencies and `02_render-1.yaml` for the
Render deployment configuration (service start command:
`uvicorn cps_backend.main:app --host 0.0.0.0 --port $PORT`).
