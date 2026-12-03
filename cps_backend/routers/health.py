"""Dependency-free liveness and crawler policy for the API-only origin."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from cps_backend.schemas.common import HealthResponse

router = APIRouter(tags=["system"])


@router.head("/health", response_model=HealthResponse)
@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Liveness only: no database, filesystem, network, or thread-pool work."""
    return HealthResponse(status="ok")


@router.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
async def robots() -> PlainTextResponse:
    return PlainTextResponse("User-agent: *\nDisallow: /\n")
