"""Additive, fail-closed Harmony verification endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from arkheia_receipt import StrictJsonError, parse_strict_json
from cps_backend.services import harmony

router = APIRouter(prefix="/api/harmony", tags=["harmony"])


def _response(body: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def _dispatch(request: Request, operation) -> JSONResponse:
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower() != "application/json":
        return _response({"status": "HOLD", "error": "unsupported_media_type"}, 415)
    try:
        doc = parse_strict_json(await request.body())
        if not isinstance(doc, dict):
            raise harmony.InvalidPayload("expected object")
        result = await run_in_threadpool(operation, doc)
    except (StrictJsonError, harmony.InvalidPayload):
        return _response({"status": "HOLD", "error": "invalid_payload"}, 422)
    except harmony.SignerUnavailable:
        return _response({"status": "HOLD", "error": "signer_unavailable"}, 502)
    return _response(result)


@router.post("/verify")
async def verify(request: Request):
    return await _dispatch(request, harmony.verify)


@router.post("/vault/seal")
async def seal(request: Request):
    return await _dispatch(request, harmony.seal)


@router.post("/scratchpad/screen")
async def screen(request: Request):
    return await _dispatch(request, harmony.screen)
