"""Expose the emergence engine through CPS API-key and tier authorization."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from cps_backend.services.auth import ApiKeyContext, get_api_key_context
from cps_backend.services.rate_limit import check_rate_limit
from cps_backend.services.tiers import module_allowed
from emergence.api.routes import router as engine_router


def require_emergence_access(
    ctx: ApiKeyContext = Depends(get_api_key_context),
) -> ApiKeyContext:
    """Reject authenticated callers whose effective tier lacks emergence."""
    if not module_allowed(ctx.tier, "emergence"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your subscription tier does not allow access to the emergence module.",
        )
    check_rate_limit(ctx.tenant_id, ctx.tier)
    return ctx


router = APIRouter(dependencies=[Depends(require_emergence_access)])
router.include_router(engine_router)
