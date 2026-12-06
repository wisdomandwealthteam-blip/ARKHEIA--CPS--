"""Additive raw-byte clearance endpoints with a dedicated signing key.

DVE receipt verification and ClearCheck/Stripe remain independent. Invalid or
missing configuration (including a corrupt ledger) disables only clearance
with a fixed opaque 503. One process/writer per JSONL ledger is required.
"""
from __future__ import annotations

import asyncio
import threading

from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool

from arkheia_clearance import wire
from arkheia_clearance import ingress
from arkheia_clearance.service import ClearanceService, ConfigError, engine_from_env, floor_ns_from_env
from cps_backend.services import clearance_demo
from cps_backend.utils.logging_setup import logger

router = APIRouter(tags=["clearance"])
_service: ClearanceService | None = None
_service_lock = threading.Lock()
admission = ingress.Admission()
head_admission = ingress.Admission(capacity=128, refill_per_second=32, concurrency=4)


def get_service() -> ClearanceService:
    global _service
    with _service_lock:
        if _service is None:
            try:
                _service = ClearanceService(engine_from_env(), floor_ns_from_env())
            except ConfigError as exc:
                logger.error("clearance engine disabled: %s", type(exc).__name__)
                _service = ClearanceService(None, 0)
        return _service


def set_service(service: ClearanceService | None) -> None:
    """Test / embedding hook; configuration changes otherwise require restart."""
    global _service
    with _service_lock:
        _service = service


def _service_dispatch(method: str, path: str, body: bytes, headers: dict[str, str]):
    return get_service().dispatch(method, path, body, headers)


async def _dispatch(request: Request, method: str) -> Response:
    # Public head stays credential-free and read-only. POST admission happens
    # before reading any stream or queueing crypto/threadpool work.
    gate = head_admission if method == "GET" else admission
    rejected = gate.acquire()
    if rejected is not None:
        return _ingress_error(429 if rejected == "rate_limited" else 503, retry=True)
    try:
        body = bytearray()
        if method == "POST":
            content_types = request.headers.getlist("content-type")
            if (len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower()
                    != "application/json"):
                return _ingress_error(415)
            lengths = request.headers.getlist("content-length")
            if lengths:
                if len(lengths) != 1 or not lengths[0] or any(c not in "0123456789" for c in lengths[0]):
                    return _ingress_error(400)
                normalized = lengths[0].lstrip("0") or "0"
                if len(normalized) > 5 or int(normalized) > ingress.MAX_BODY_BYTES:
                    return _ingress_error(413)
            try:
                async with asyncio.timeout(ingress.BODY_TIMEOUT_SECONDS):
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > ingress.MAX_BODY_BYTES:
                            return _ingress_error(413)
                        body.extend(chunk)
            except TimeoutError:
                return _ingress_error(408)
            except Exception:
                return _ingress_error(400)
        headers = {k.lower(): v for k, v in request.headers.items()}
        status, out_headers, payload = await run_in_threadpool(
            _service_dispatch, method, request.url.path, bytes(body), headers)
        return Response(content=payload, status_code=status,
                        headers={k: v for k, v in out_headers if k.lower() != "content-type"},
                        media_type="application/json")
    finally:
        gate.release()


def _ingress_error(status: int, *, retry: bool = False) -> Response:
    from arkheia_clearance.service import UNAVAILABLE
    return Response(content=UNAVAILABLE, status_code=status,
                    headers={"Cache-Control": "no-store", **({"Retry-After": "1"} if retry else {})},
                    media_type="application/json")


@router.post("/api/mandate/verify")
async def mandate_verify(request: Request) -> Response:
    return await _dispatch(request, "POST")


@router.post("/api/aegis/evaluate")
async def aegis_evaluate(request: Request) -> Response:
    return await _dispatch(request, "POST")


@router.get("/api/clearance/head")
async def clearance_head(request: Request) -> Response:
    return await _dispatch(request, "GET")


def _demo_response(payload: dict, status: int = 200, **headers: str) -> Response:
    return Response(content=wire.jcs(payload), status_code=status,
                    headers={"Cache-Control": "no-store", **headers}, media_type="application/json")


def _demo_work(scenario: str) -> dict:
    try:
        telemetry = clearance_demo.read_telemetry(get_service())
    except Exception:
        telemetry = clearance_demo.unavailable_telemetry()
    return clearance_demo.verify_demo(scenario, telemetry)


@router.post(
    "/api/clearance/demo-verify",
    summary="Verify one isolated, non-executable Mandate demo",
    description=("Real v1.0.1 engine and signed receipts, using fresh in-memory keys and ledger. "
                 "Never permits execution or changes production state. JSON body is at most 1024 bytes, "
                 "with only the required scenario string; duplicate keys, floats and unknown fields fail. "
                 "Per worker: 12-token burst, 0.5 tokens/second refill, two nonqueued requests."),
    openapi_extra={"requestBody": {"required": True, "content": {"application/json": {
        "schema": {"type": "object", "additionalProperties": False, "required": ["scenario"],
                   "properties": {"scenario": {"type": "string", "enum": list(clearance_demo.SCENARIOS)}}},
        "example": {"scenario": "compliant"}}}}},
    responses={200: {"description": "Verified demo result (includes CLEARED and REJECTED scenarios)"},
               400: {"description": "Invalid strict JSON/schema or interrupted body"},
               408: {"description": "Body stream exceeded five seconds"},
               413: {"description": "Body exceeds 1024 bytes"},
               415: {"description": "Content-Type must be application/json"},
               429: {"description": "Worker token bucket exhausted"},
               503: {"description": "Worker demo slots busy or demo verification unavailable"}},
)
async def demo_verify(request: Request) -> Response:
    # Admit before reading the stream or scheduling crypto work. Never queue for a slot.
    gate = clearance_demo.admission
    rejected = gate.acquire()
    if rejected is not None:
        return _demo_response({"error": rejected}, 429 if rejected == "rate_limited" else 503,
                              **{"Retry-After": "2" if rejected == "rate_limited" else "1"})
    try:
        content_types = request.headers.getlist("content-type")
        if (len(content_types) != 1
                or content_types[0].partition(";")[0].strip().lower() != "application/json"):
            return _demo_response({"error": "unsupported_media_type"}, 415)
        lengths = request.headers.getlist("content-length")
        if lengths:
            if len(lengths) != 1 or not lengths[0] or any(c not in "0123456789" for c in lengths[0]):
                return _demo_response({"error": "invalid_request"}, 400)
            length = lengths[0].lstrip("0") or "0"
            if len(length) > 4 or int(length) > clearance_demo.MAX_BODY_BYTES:
                return _demo_response({"error": "body_too_large"}, 413)
        body = bytearray()
        try:
            async with asyncio.timeout(clearance_demo.BODY_TIMEOUT_SECONDS):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > clearance_demo.MAX_BODY_BYTES:
                        return _demo_response({"error": "body_too_large"}, 413)
                    body.extend(chunk)
        except TimeoutError:
            return _demo_response({"error": "body_timeout"}, 408)
        except Exception:
            return _demo_response({"error": "invalid_request"}, 400)
        try:
            scenario = clearance_demo.parse_request(bytes(body))
        except wire.Malformed:
            return _demo_response({"error": "invalid_request"}, 400)
        try:
            result = await run_in_threadpool(_demo_work, scenario)
            return _demo_response(result)
        except Exception:
            # No exception detail, private material or fabricated verified verdict.
            return _demo_response({"error": "demo_unavailable"}, 503)
    finally:
        gate.release()


@router.api_route("/api/clearance/demo-verify",
                  methods=["GET", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"],
                  include_in_schema=False)
async def demo_method_not_allowed() -> Response:
    return _demo_response({"error": "method_not_allowed"}, 405, Allow="POST")
