"""
cps_backend.utils.logging_setup
=================================
Structured, deterministic logging configuration. No log line ever affects
control flow — logging is purely observational.
"""
from __future__ import annotations

import logging
import sys

from cps_backend.config import settings


class _NoAccessRecords(logging.Filter):
    """Do not format raw ASGI request targets (query credentials or PII)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return False


def disable_asgi_access_logs() -> None:
    # Uvicorn config is installed before app import. Disable at the logger and
    # filter levels, including embedding/reload and pre-existing handlers.
    access = logging.getLogger("uvicorn.access")
    access.disabled = True
    if not any(isinstance(f, _NoAccessRecords) for f in access.filters):
        access.addFilter(_NoAccessRecords())


def configure_logging() -> logging.Logger:
    disable_asgi_access_logs()
    logger = logging.getLogger("cps_backend")
    if logger.handlers:
        return logger  # already configured (avoids duplicate handlers on reload)

    logger.setLevel(settings.log_level)
    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    return logger


logger = configure_logging()
