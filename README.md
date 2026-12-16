# CPS backend with emergence — hardened integration

This project packages the supplied CPS backend and emergence engine as one standard Python distribution, `cps-backend-with-emergence` version `0.2.0`. Both `cps_backend/` and `emergence/` are installed by setuptools. There are no Python import-path hacks.

## Install, test, and run

From the extracted project root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -v --junitxml=test-results.xml
uvicorn cps_backend.main:app --host 0.0.0.0 --port 8000
```

For production without test dependencies, use `python -m pip install .`. The root `requirements.txt` and `cps_backend/requirements.txt` contain identical merged requirements; the engine adds NumPy, while its FastAPI, Pydantic, and Uvicorn requirements match the backend. `setup.py` reads the root manifest, and `pyproject.toml` uses the standard setuptools build backend. The development manifest installs the project as a real distribution before testing. An isolated Python subprocess verifies both packages import from site-packages outside the source directory.

`requirements-tested.txt` records exact verification dependencies, excluding any local project URL. To reproduce those versions, install that file, then `python -m pip install --no-deps .`, then run pytest.

The original `render.yaml` is retained. Its `pip install -r requirements.txt` build command works because both packages are in the deployment root; standard package installation is also supported. Both `uvicorn cps_backend.main:app` and the compatibility entry point `uvicorn emergence.main:app` serve the same protected CPS app, eliminating an unprotected duplicate engine app.

## Authorization and quota

`cps_backend/routers/emergence.py` includes the engine router through `APIRouter(dependencies=[Depends(require_emergence_access)])`. Every included emergence endpoint inherits authentication, tier authorization, and rate limiting.

The dependency resolves the existing `get_api_key_context`, rejects a tier without `emergence` with 403, then calls the existing shared `check_rate_limit`. Free remains restricted to `auto`; Pro allows exactly `auto`, `housing`, `aggregate`, and `emergence`; Enterprise retains its wildcard. Pro receives **300 requests per sliding 60-second window per tenant**, shared across risk and emergence, not 300 per endpoint. Request 301 returns 429 with `Retry-After`. Failed authentication and tier denial do not consume quota. Authorized requests with invalid payloads can consume quota.

The limiter now locks pruning, checking, and recording atomically so concurrent threads cannot overshoot. It remains in-memory and **single-process only**. Use one worker, or replace its public implementation with an atomic shared store such as Redis before scaling to multiple workers/instances. These tests do not certify distributed enforcement.

Production must set `CPS_REQUIRE_AUTH=true` and configure `CPS_API_KEYS` and the existing billing settings. The included Render configuration already enables auth. The backend's original explicit development mode still permits a no-key Enterprise context when authentication is disabled; tests enable auth. Do not run that mode on a public production service.

## Strict requests and bounded computation

Every incoming request model inherits `ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)`, including nested telemetry, state specifications, and custom regime references. Unexpected fields and invalid structure return structured 422 errors. Pydantic exception contexts and raw input objects are not sent in error responses.

Telemetry requires unique nonempty bounded names, a transient start state, at least one transient and one absorbing state, known source/target names, and nonnegative strict integer transition counts. Counts are bounded to `10**15` per entry and the request to 128 states. Positive outgoing observations from declared absorbing states are rejected instead of silently overwritten. Custom references are finite and bounded, and their names must be unique.

Unobserved/zero-count transient rows are rejected rather than invented as self-loops. Unobserved absorbing rows remain valid and become pure self-loops. Sparse unobserved edges still mean zero estimated probability; results describe the estimated chain, not guarantees about unobserved real-world behavior.

## Guarded absorbing-chain mathematics

The domain layer requires finite nonnegative float64 stochastic matrices, unique states, and exact absorbing self-loops. Row sums must match one within absolute `1e-12`, with no relative tolerance or silent matrix normalization. Every transient state, including unreachable closed classes, must have a positive-probability path to an absorbing state.

For `A = I - Q`, the solver requires the smallest singular value to be **greater than `1e-12`** and the 2-norm condition number to be **less than `1e12`**. The absolute singular-value bound detects near-zero scalar systems even though their condition number is one. These conservative limits deliberately reject numerically unsafe chains even if mathematically absorbing.

One `numpy.linalg.solve` computes absorption probabilities and expected times from `[R, ones]`; matrix inversion is not used. SVD/solve failures become typed domain errors. Every solution row is checked for finite, nonnegative probabilities, sum-one within absolute `1e-10`, and finite nonnegative expected times. Only tiny boundary roundoff is clipped; materially invalid results are rejected.

Numerical and model failures return 400 with `detail: {"code": "...", "message": "..."}`. Schema violations return 422 with error code, message, and structured locations. They do not return successful assessments or receipts.

## Deterministic audit receipts

Every 200 assessment contains a `receipt` with:

- `algorithm`: `sha256`
- `canonicalization`: `emergence-json-v1`
- `assessment_version`: `0.2.0`
- `input_sha256`: hash of the normalized validated request, including defaults
- `output_sha256`: hash of the returned assessment body **excluding `receipt`**
- `assessment_id`: SHA-256 of UTF-8 `emergence:0.2.0:<input_sha256>:<output_sha256>`

Canonical JSON is UTF-8 `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`. JSON object key order is ignored; array order is preserved. This is a documented application protocol, not a claim of RFC 8785 compliance. Custom regime numeric values are normalized by the request schema.

Distances are rounded to four decimals and expected steps to three using decimal half-even rounding. Negative zero is canonicalized to positive zero. Absorption probabilities use four-decimal largest-remainder rounding with state-name tie breaks; the returned distribution has exactly 10,000 integer probability units and does not lose mass through independent rounding. The digest covers these returned rounded values. Request IDs are nondeterministic HTTP headers and are intentionally outside the receipt.

Repeated equivalent requests produce identical assessment bodies and receipts for this engine version. Input changes alter the input digest even when the estimated prediction is unchanged. Digests provide recomputable input/output consistency, **not digital signatures, trusted timestamps, caller identity, or tamper-proof storage**. A signer or append-only audit store is needed if those stronger guarantees are required.

Use the shipped verifier:

```bash
python scripts/verify_assessment.py examples/request.json examples/response.json
```

It exits zero on verified input/output and nonzero on mismatches. The tests independently recompute hashes and also run the verifier against valid and tampered files.

## Verification artifacts

`pytest-results.txt` contains the full, untruncated verbose pytest output; `test-results.xml` is its JUnit report. The suite covers real missing/invalid API-key 401, Free 403 before engine execution, Pro 200, Enterprise access, subscription downgrades, exact 300/301 limits and window expiry, quota sharing, concurrency, nested extra-field 422, malformed telemetry, singular/closed/non-absorbing chains, ill-conditioning, injected linear-algebra failures, deterministic receipts, rounding, tamper detection, and installed-package imports.

Final verification on Python 3.12.3 and pytest 9.2.0: **182 passed, 0 failed**, with one third-party Starlette deprecation warning about its HTTPX test-client adapter. The warning was not suppressed. `pip check` reports no broken requirements.

The valid three-state example has transition counts `active -> active: 5`, `active -> success: 3`, `active -> failure: 2`. It returns `success: 0.6`, `failure: 0.4`, and `expected_steps_to_absorption: 2.0`. The current reference library labels it `collapse_risk` with moderate confidence; that label is not a replacement for the absorption probabilities.

## Remaining scope boundaries

This hardening closes the tested integration and numerical failure paths; it is not a formal proof that all production/security edge cases are eliminated. The original billing store is also single-instance JSON persistence, and authentication is the existing configured-key scaffold, not an identity provider.

Bootstrap samples are still not used to produce confidence intervals (`confidence_interval` remains null). Generic HTTP governance intervention computation is still not implemented; target requests yield explanatory notes, not interventions. No unsupported capability is represented as a computed result. The original engine scope document is preserved in `docs/EMERGENCE_SCOPE_AND_LIMITATIONS.md`; the hardening above supersedes its older implementation details where applicable.
