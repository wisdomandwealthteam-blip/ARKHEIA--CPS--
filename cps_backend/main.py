"""# telemetry test: creating a PR event for Scott's Law pipeline# telemetry test 2: closing without merge# telemetry test 3: absorbing state B (closed without merge)
cps_backend.main
===================
Application entry point. Run locally with:
    uvicorn cps_backend.main:app --reload

Or in production (see render.yaml):
    uvicorn cps_backend.main:app --host 0.0.0.0 --port $PORT
"""
from __future__ import annotations

import asyncio
import uuid
from typing import get_args

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from arkheia_clearance.ingress import Admission
from cps_backend.config import settings
from cps_backend.product_metadata import (
    PRODUCT_LICENSE,
    PRODUCT_PUBLISHER,
    PRODUCT_VERSION,
    PRODUCT_WEBSITE,
    commercial_metadata,
)
from cps_backend.routers import billing, clearcheck, governance, harmony, health, receipts, risk
from cps_backend.routers import clearance, pilot, platform_checks
from cps_backend.schemas.common import ErrorResponse
from cps_backend.schemas.pilot import INQUIRY_PATH, MAX_BODY_BYTES as PILOT_MAX_BODY_BYTES
from cps_backend.services import billing_store, clearcheck_store
from cps_backend.utils.logging_setup import logger
from cps_backend.utils.redaction import safe_validation_errors

fastapi_app = FastAPI(
    title=settings.app_name,
    description=(
        "ARKHEIA 7™ is a deterministic pre-execution agent gate with Mandate "
        "verification and Aegis-Swarm evaluation. Also preserves the existing "
        "deterministic risk evaluation API for Auto and Housing contracts. "
        "Engine: ARKHEIA DVE™ | Architecture: PLATFORM-ARCHITECTURE-2026-V1 | "
        "Active modules: dve-clearcheck, dve-riskcheck."
    ),
    version=PRODUCT_VERSION,
    contact={"name": PRODUCT_PUBLISHER, "url": PRODUCT_WEBSITE},
    license_info={"name": PRODUCT_LICENSE},
)

# API-only origin. The public static storefront is deployed separately on
# Render, with https://ericscott.ai as its sole production canonical origin.
fastapi_app.include_router(health.router)
fastapi_app.include_router(risk.router)
fastapi_app.include_router(billing.router)
# All webhook URLs share signature verification, dispatch, and disk persistence.
# Keep /billing/webhook for existing Stripe endpoint configurations.
for webhook_path in ("/api/stripe/webhook", "/api/clearcheck/webhook"):
    fastapi_app.add_api_route(
        webhook_path, billing.stripe_webhook, methods=["POST"], include_in_schema=False
    )
fastapi_app.include_router(clearcheck.router)
fastapi_app.include_router(governance.router)
fastapi_app.include_router(harmony.router)
# ARKHEIA DVE verify-only receipt gateway (additive): /v1/verify-receipt,
# /v1/public-keys. The DVE gateway holds no DVE private signing key;
# clearance below uses a separate, domain-separated signing key.
fastapi_app.include_router(receipts.router)
fastapi_app.include_router(platform_checks.router)
fastapi_app.include_router(pilot.router)
# ARKHEIA Mandate / Aegis-Swarm pre-execution verification (additive):
# /api/mandate/verify, /api/aegis/evaluate, /api/clearance/head. 503 unless configured.
fastapi_app.include_router(clearance.router)

_readiness_admission = Admission(capacity=12, refill_per_second=1, concurrency=1)


def _check_readiness() -> None:
    # Local durable dependencies only. No Stripe/network call and no capability
    # creation. Missing optional enterprise keys/clearance never gate consumers.
    billing_store.get_subscription("__readiness_probe__")
    clearcheck_store.owner_exists("__readiness_probe__")


@fastapi_app.get("/ready", tags=["system"])
async def readiness():
    rejected = _readiness_admission.acquire()
    if rejected is not None:
        return JSONResponse({"status": "unavailable"}, status_code=503,
                            headers={"Cache-Control": "no-store", "Retry-After": "1"})
    try:
        await run_in_threadpool(_check_readiness)
        return JSONResponse({"status": "ready"}, headers={"Cache-Control": "no-store"})
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503,
                            headers={"Cache-Control": "no-store", "Retry-After": "1"})
    finally:
        _readiness_admission.release()


# Extend FastAPI's normal, cached schema rather than rebuilding route metadata.
# This retains schema visibility, security definitions, and operation IDs.
_default_openapi = fastapi_app.openapi


def product_openapi() -> dict:
    schema = _default_openapi()
    schema["info"]["x-commercial"] = commercial_metadata()
    return schema


fastapi_app.openapi = product_openapi


@fastapi_app.middleware("http")
async def add_request_id(request: Request, call_next):
    request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    try:
        response = await call_next(request)
    except Exception as exc:
        # Catch before Starlette's outer ServerErrorMiddleware: it otherwise
        # sends a 500 and re-raises, causing the ASGI server to log a raw
        # traceback and potentially sensitive exception message.
        response = await unhandled_exception_handler(request, exc)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _validation_location_names(request: Request) -> set[str]:
    """Return schema-declared names; arbitrary input keys are never trusted."""
    names = {"body", "query", "path", "header", "cookie"}
    seen_types: set[object] = set()

    def add_type(annotation: object) -> None:
        # Annotations can contain unhashable metadata, such as FieldInfo.
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if annotation in seen_types:
                return
            seen_types.add(annotation)
            names.add(annotation.__name__)
            for name, field in annotation.model_fields.items():
                names.add(name)
                if isinstance(field.alias, str):
                    names.add(field.alias)
                if isinstance(field.validation_alias, str):
                    names.add(field.validation_alias)
                add_type(field.annotation)
        for argument in get_args(annotation):
            add_type(argument)

    def add_dependant(dependant: object) -> None:
        for kind in ("body_params", "query_params", "path_params", "header_params", "cookie_params"):
            for field in getattr(dependant, kind, ()):
                names.add(field.name)
                if isinstance(field.alias, str):
                    names.add(field.alias)
                add_type(field.field_info.annotation)
        for dependency in getattr(dependant, "dependencies", ()):
            add_dependant(dependency)

    route = request.scope.get("route")
    add_dependant(getattr(route, "dependant", None))
    return names


@fastapi_app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    request_id = getattr(request.state, "request_id", None)
    # Inputs, context, messages and arbitrary location keys can all carry
    # submitted values. Build a schema-based allowlisted representation.
    errors = safe_validation_errors(exc.errors(), _validation_location_names(request))
    logger.warning("validation error request_id=%s detail=%s", request_id, errors)
    is_checkout = (
        request.method == "POST" and request.url.path == "/api/clearcheck/checkout"
    )
    return JSONResponse(
        status_code=(status.HTTP_400_BAD_REQUEST if is_checkout else status.HTTP_422_UNPROCESSABLE_ENTITY),
        content=ErrorResponse(
            error="invalid_checkout_request" if is_checkout else "validation_error",
            detail=str(errors),
            request_id=request_id,
        ).model_dump(),
    )


@fastapi_app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())
    if isinstance(exc, billing_store.BillingStoreError):
        return JSONResponse(status_code=503, content={"error": "billing_unavailable",
            "detail": "Billing is temporarily unavailable.", "request_id": request_id},
            headers={"X-Request-ID": request_id, "Retry-After": "1"})
    # Exception text and traceback may contain provider responses or PII.
    logger.error("unhandled exception request_id=%s exception_class=%s", request_id, type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=ErrorResponse(
            error="internal_error",
            detail="An unexpected error occurred.",
            request_id=request_id,
        ).model_dump(),
        headers={"X-Request-ID": request_id},
    )


class _BoundedBodies:
    """Bound non-clearance bodies before Pydantic/Stripe/owner buffering.

    Clearance/demo own tighter pre-buffer gates. Consumer/webhook bodies have
    a 1 MiB limit, five-second total stream timeout and 16 nonqueued slots.
    Pilot intake has a separate 16 KiB gate, 12-request burst, 1/sec refill and
    two nonqueued slots, enforced in every environment. No forwarded-IP trust.
    No per-client quota map or raw body/target logging.
    """
    MAX_BYTES = 1_048_576
    TIMEOUT_SECONDS = 5

    def __init__(self, app):
        self.app = app
        self.admission = Admission(capacity=128, refill_per_second=32, concurrency=16)
        self.pilot_admission = Admission(capacity=12, refill_per_second=1, concurrency=2)

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}
                or scope.get("path") in {"/api/mandate/verify", "/api/aegis/evaluate", "/api/clearance/demo-verify"}):
            return await self.app(scope, receive, send)
        # Production consumer throughput policy is not the offline/local
        # deterministic test contract. Slots, byte caps and timeout always apply.
        is_pilot = scope.get("path", "").rstrip("/") == INQUIRY_PATH
        admission = self.pilot_admission if is_pilot else self.admission
        max_bytes = PILOT_MAX_BODY_BYTES if is_pilot else self.MAX_BYTES
        rejected = admission.acquire(rate_limit=is_pilot or settings.is_production)
        if rejected is not None:
            return await self._error(scope, receive, send, 429 if rejected == "rate_limited" else 503)
        try:
            lengths = Headers(scope=scope).getlist("content-length")
            if lengths:
                if len(lengths) != 1 or not lengths[0] or any(c not in "0123456789" for c in lengths[0]):
                    return await self._error(scope, receive, send, 400)
                normalized = lengths[0].lstrip("0") or "0"
                if len(normalized) > 7 or int(normalized) > max_bytes:
                    return await self._error(scope, receive, send, 413)
            body = bytearray()
            try:
                async with asyncio.timeout(self.TIMEOUT_SECONDS):
                    more = True
                    while more:
                        message = await receive()
                        if message["type"] != "http.request":
                            return await self._error(scope, receive, send, 400)
                        chunk = message.get("body", b"")
                        if len(body) + len(chunk) > max_bytes:
                            return await self._error(scope, receive, send, 413)
                        body.extend(chunk)
                        more = message.get("more_body", False)
            except TimeoutError:
                return await self._error(scope, receive, send, 408)
            except Exception:
                # This runs outside the route/request-id exception boundary.
                # Transport exceptions can retain request data; never rethrow
                # their raw text/traceback to Uvicorn's error logger.
                return await self._error(scope, receive, send, 400)
            sent = False

            async def buffered_receive():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            return await self.app(scope, buffered_receive, send)
        finally:
            admission.release()

    async def _error(self, scope, receive, send, code):
        request_id = str(uuid.uuid4())
        retry_headers = {"Retry-After": "1"} if (
            scope.get("path", "").rstrip("/") == INQUIRY_PATH and code in {429, 503}
        ) else {}
        response = JSONResponse({"error": "request_rejected", "detail": "Request could not be accepted.",
                                 "request_id": request_id}, status_code=code,
                                headers={"X-Request-ID": request_id, "Cache-Control": "no-store",
                                         "X-Robots-Tag": "noindex, nofollow", **retry_headers})
        await response(scope, receive, send)


fastapi_app.add_middleware(_BoundedBodies)


class _BoundedConsumerReads:
    """Bound public receipt and owner-record reads before worker dispatch."""

    def __init__(self, app):
        self.app = app
        self.admission = Admission(capacity=128, refill_per_second=32, concurrency=16)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope["method"] != "GET"
                or not (path.startswith("/api/clearcheck/report/")
                        or path in {"/api/clearcheck/trial/status", "/api/clearcheck/orders",
                                    "/v1/public-keys"})):
            return await self.app(scope, receive, send)
        rejected = self.admission.acquire(rate_limit=settings.is_production)
        if rejected is not None:
            request_id = str(uuid.uuid4())
            response = JSONResponse(
                {"error": "request_rejected", "detail": "Request could not be accepted.",
                 "request_id": request_id},
                status_code=429 if rejected == "rate_limited" else 503,
                headers={"X-Request-ID": request_id, "Cache-Control": "no-store",
                         "X-Robots-Tag": "noindex, nofollow", "Retry-After": "1"},
            )
            return await response(scope, receive, send)
        try:
            return await self.app(scope, receive, send)
        finally:
            self.admission.release()


fastapi_app.add_middleware(_BoundedConsumerReads)


class _CORSApplication(CORSMiddleware):
    """Outermost ASGI CORS wrapper with access to FastAPI's usual API."""

    def __getattr__(self, name: str):
        return getattr(self.app, name)

    def __init__(self, app, **kwargs):
        if kwargs.get("allow_credentials") and "*" in kwargs.get("allow_origins", ()):
            raise ValueError("Wildcard credential-bearing CORS is forbidden")
        super().__init__(app, **kwargs)

    @property
    def dependency_overrides(self):
        return self.app.dependency_overrides

    @dependency_overrides.setter
    def dependency_overrides(self, value):
        self.app.dependency_overrides = value


# CORS must be outside the whole FastAPI/Starlette stack, including the
# server-error handler. Uvicorn and TestClient continue to use `app`.
app = _CORSApplication(
    fastapi_app,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)
