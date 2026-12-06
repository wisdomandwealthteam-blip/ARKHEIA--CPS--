"""Anonymous server-issued ownership; no client-supplied identity or API key.

Admission has fixed memory bounds, global quota and per-peer quota. Never trust
X-Forwarded-For from application headers. Production proxy/body admission belongs
to the shared ingress middleware as well.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

from fastapi import Header, HTTPException, Request
from cps_backend.services import clearcheck_store

_LOCK = threading.Lock()
_PEERS: OrderedDict[str, tuple[float, int]] = OrderedDict()
_WINDOW = [0.0, 0]
_MAX_PEERS = 1024
_MAX_GLOBAL = 120
_MAX_PEER = 10
_GATE = threading.BoundedSemaphore(8)


def admit_bootstrap(request: Request) -> None:
    now = time.monotonic()
    peer = request.client.host if request.client else "unknown"
    with _LOCK:
        if now - _WINDOW[0] >= 60:
            _WINDOW[:] = [now, 0]
        # Ordered by last admission, expire bounded slots without an unbounded
        # new identity map. Full maps reject new peers rather than evict quotas.
        for key, (started, _) in list(_PEERS.items()):
            if now - started >= 60:
                del _PEERS[key]
        started, count = _PEERS.get(peer, (now, 0))
        if (_WINDOW[1] >= _MAX_GLOBAL or count >= _MAX_PEER
            or (peer not in _PEERS and len(_PEERS) >= _MAX_PEERS)):
            raise HTTPException(429, "Session admission limit reached.", headers={"Retry-After": "60", "Cache-Control": "no-store"})
        _WINDOW[1] += 1
        _PEERS[peer] = (started, count + 1)


def issue_owner(request: Request) -> str:
    admit_bootstrap(request)
    if not _GATE.acquire(blocking=False):
        raise HTTPException(503, "Session service is busy.", headers={"Cache-Control": "no-store"})
    try:
        return clearcheck_store.create_owner()
    finally:
        _GATE.release()


def require_owner(authorization: str | None = Header(default=None)) -> str:
    # Avoid returning request credentials or exceptions containing them.
    if authorization is None or len(authorization) > 128 or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Owner authorization required.", headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
    try:
        owner_id = clearcheck_store.resolve_owner(authorization[7:])
    except clearcheck_store.ClearCheckStoreError:
        raise HTTPException(503, "Owner records are temporarily unavailable.", headers={"Cache-Control": "no-store"}) from None
    if owner_id is None:
        raise HTTPException(401, "Owner authorization required.", headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
    return owner_id
