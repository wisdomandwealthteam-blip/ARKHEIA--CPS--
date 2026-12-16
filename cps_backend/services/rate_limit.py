"""Atomic per-tenant sliding-window limits for a single application process.

Risk and emergence share this counter and read limits from services.tiers.
Multiple workers/instances require a shared atomic store (for example Redis);
this in-memory implementation intentionally does not claim distributed limits.
"""
from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, status

from cps_backend.config import settings
from cps_backend.services.tiers import Tier, rate_limit_for

_request_log: dict[str, deque[float]] = defaultdict(deque)
_lock = threading.Lock()
WINDOW_SECONDS = 60.0


def check_rate_limit(tenant_id: str, tier: Tier) -> None:
    """Atomically record a request, or raise 429 with a Retry-After header."""
    if not settings.rate_limit_enabled:
        return
    limit = rate_limit_for(tier)
    with _lock:
        now = time.monotonic()
        log = _request_log[tenant_id]
        while log and now - log[0] >= WINDOW_SECONDS:
            log.popleft()
        if len(log) >= limit:
            retry_after = max(1, math.ceil(WINDOW_SECONDS - (now - log[0])))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded ({limit} requests/minute for the "
                f"{tier.value} tier). Upgrade your plan for a higher limit.",
                headers={"Retry-After": str(retry_after)},
            )
        log.append(now)
