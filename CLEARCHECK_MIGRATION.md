# ClearCheck same-origin Render consolidation

## Scope and repository

Render service `ARKHEIA--CPS---10` is backed by `wisdomandwealthteam-blip/ARKHEIA--CPS--`, branch `main`, running `cps_backend.main:app`. Consolidate the approved consumer React source from `wisdomandwealthteam-blip/Arkheia---cps---frontend-` at ca11c8c95faa5c6bd1c34ab437a4becd34a572d5 into this backend repository. Keep the separate ericscott.ai/ClearGate repository, hosting, DNS, and code untouched. Do not delete or disable the existing Netlify site: remove it as a runtime dependency and leave account shutdown to its owner.

## Implementation and structure

- `clearcheck_frontend/`: maintainable React/Vite source, npm lockfile, public assets, and existing browser-free frontend tests. Preserve the historical `frontend/` directory and its tests until separately retired.
- `static/clearcheck/`: committed production bundle generated from the consolidated source. The current Python-only Render build can deploy this output without Node at runtime. Include a reproducible build/check command and build provenance.
- `cps_backend/routers/consumer_site.py`: explicit root and known SPA page routes plus safe static asset serving. Register after existing routers; unknown API, billing, health, documentation, and missing asset paths must never fall back to HTML. Static serving cannot expose data, source code, secrets, or private files.
- `cps_backend/services/stripe_service.py` and callers: consumer checkout/trial/portal return URLs use validated PUBLIC_BASE_URL when supplied; otherwise request base URL with the Render external URL available for non-request calls. Do not use ericscott.ai or legacy Netlify callback configuration for consumer checkout. Preserve existing tenant APIs and signature-verified webhook behavior.
- Frontend clients use same-origin relative API paths for all calls, including trial/status/portal requests; Vite's local dev server proxies these paths to the local Python backend. Keep request payloads, SHA-256 backend Check ID generation, account-number masking, trial entitlements, and report lock enforcement intact.

## Design

Use the user's specified high-trust fintech design: #F8FAFC background, #FFFFFF form/report cards, #0F172A navy header and #1E3A8A blue primary buttons with #1D4ED8 hover. Emerald (#059669/#ECFDF5/#A7F3D0) signifies unlocked/pass, amber (#B45309/#FFFBEB/#FDE68A) hold/medium, red (#B91C1C/#FEF2F2/#FECACA) high findings. Use a clean sans-serif body with tabular financial numbers, subtle elevation, rounded cards, accessible focus indicators, and responsive two-column forms. Show the steps: 1. Enter Report Data → 2. Free Preview → 3. Full Report. Keep all legal/FCRA/CFPB and Aspects Media Group LLC scope disclosures and their placement; do not imply credit repair, legal advice, document uploads, signatures, or unsupported capabilities. No decorative imagery is needed for this data-entry product. Palette reference: https://tailwindcss.com/docs/colors; exact hex values are the user's requirements, not Tailwind v4 defaults.

## Outcomes

- [x] The consumer interface has the requested navy/blue hierarchy, exact semantic pill palettes, off-white canvas, elevated white cards, two-column spacing, and three-step indicators.
- [x] All prior legal disclosures, local account-number masking, deterministic Check ID behavior, locked/report handling, and Stripe checkout behavior are retained.
- [x] ClearCheck source and reproducible static build are in the backend repository, with the frontend served at cps-10 `/` and known SPA URLs.
- [x] Existing API, webhook, billing, docs, and health routes remain intact; missing APIs/assets and unsafe paths remain non-HTML 404s.
- [x] All active frontend API calls use same-origin paths, including trial/report/status/portal branches, without a CORS dependency.
- [x] Consumer success/cancel/portal return URLs use PUBLIC_BASE_URL or the current request/Render origin, independent of ericscott.ai and legacy Netlify configuration.
Release procedure: after the passing backend/frontend regression suites and production build, commit/push to main and verify Render's exact live revision, root assets, health, and invalid-signature webhook rejection without production payment/check writes. Live verification is recorded in the final handoff.

## Verification and handoff notes

Local verification: backend suite 1,537 passed; consolidated frontend suite 168 passed. Build/source comparison is byte-for-byte reproducible. Static integration tests cover explicit SPA routes, unknown API and asset 404s, private store/source denial, symlink traversal denial, media types, caching, and retained signature rejection. Original redaction.js, ClearCheckDisclosures.jsx, and JurisdictionMeta.jsx remain byte-identical to the approved consumer source; SHA-256 Check ID generation in the backend was not changed. Browser automation and screenshots were not used.

Render's PUBLIC_BASE_URL was merged (not replaced) as https://arkheia-cps-10.onrender.com for service srv-d9j4k5kvikkc73dfadjg, leaving all other environment values untouched. This prevents proxy-scheme ambiguity and any dependency on old Netlify or ericscott.ai return configuration. The service's existing Python build/start command and persistent disk are unchanged.

The inherited locked frontend tooling still reports two development dependency findings: one moderate (esbuild) and one high (Vite). They are not Python runtime dependencies; major toolchain upgrades were not folded into this visual/hosting migration. No live Stripe checkout, paid webhook, or production check-record write was performed. Existing Netlify site shutdown remains an owner action after cutover; its account, domain, and deployments have not been deleted.
