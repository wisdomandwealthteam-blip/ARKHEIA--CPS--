"""Compatibility entry point for the integrated, protected CPS application.

Both `uvicorn cps_backend.main:app` and `uvicorn emergence.main:app` now
serve the same router-level authorization and rate limits. There is no
separate unauthenticated emergence HTTP app in this integrated distribution.
"""
from cps_backend.main import app

__all__ = ["app"]
