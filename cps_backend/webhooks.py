"""
ARKHEIA CPS — outbound notifications.

Two fire-and-forget async helpers, designed to run inside FastAPI
BackgroundTasks *after* a record has been durably committed:

    emit_event(event_type, receipt_id, data)       -> bool
        Signed JSON webhook (schema "arkheia.event.v1") to ARKHEIA_WEBHOOK_URL.

    send_gmail_alert(event_type, receipt_id, data) -> bool
        Plain-text alert email via the Resend API (https://api.resend.com/emails).

Guarantees
----------
* Neither helper ever raises. Every failure path logs and returns False.
* Missing/empty required env vars -> clean no-op, returns False, no network I/O.
* Env vars are read at call time (not import time), so Render env changes and
  pytest monkeypatching take effect without re-import.
* Stdlib only (urllib + hmac). Blocking HTTP runs in a worker thread via
  asyncio.to_thread, so the event loop is never blocked.
* Secrets and API keys are never logged.

Signature contract (for receivers)
----------------------------------
    X-Arkheia-Signature: sha256=<hex(HMAC_SHA256(ARKHEIA_WEBHOOK_SECRET, raw_body))>

`raw_body` is the exact bytes of the HTTP request body. The body is canonical
JSON (sorted keys, compact separators, UTF-8), so a receiver that re-serializes
the parsed envelope the same way gets identical bytes. Receivers should verify
against the raw body and compare with a constant-time function.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Mapping

__all__ = [
    "SCHEMA",
    "build_envelope",
    "canonical_json",
    "compute_signature",
    "emit_event",
    "send_gmail_alert",
    "notify_all",
]

logger = logging.getLogger("cps_backend.webhooks")

SCHEMA = "arkheia.event.v1"
RESEND_ENDPOINT = "https://api.resend.com/emails"
DEFAULT_FROM_EMAIL = "ARKHEIA Intake <onboarding@resend.dev>"
USER_AGENT = "arkheia-cps-webhooks/1.0"
DEFAULT_TIMEOUT_SECONDS = 10.0


# --------------------------------------------------------------------------- #
# Pure helpers (deterministic, unit-testable)
# --------------------------------------------------------------------------- #
def _env(name: str, default: str = "") -> str:
    """Read an env var at call time; whitespace-only counts as empty."""
    return (os.environ.get(name) or default).strip()


def _timeout() -> float:
    raw = _env("ARKHEIA_HTTP_TIMEOUT_SECONDS")
    try:
        value = float(raw) if raw else DEFAULT_TIMEOUT_SECONDS
        return value if value > 0 else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS


def utc_timestamp() -> str:
    """RFC 3339 UTC timestamp with millisecond precision, e.g. 2026-12-15T16:44:00.123Z."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def canonical_json(obj: Any) -> bytes:
    """Canonical JSON bytes: sorted keys, no whitespace, UTF-8. Non-JSON values -> str()."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode("utf-8")


def compute_signature(secret: str, body: bytes) -> str:
    """Return the X-Arkheia-Signature header value: 'sha256=<hex>'."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def build_envelope(
    event_type: str, receipt_id: str, data: Mapping[str, Any], timestamp: str
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "event_type": event_type,
        "receipt_id": receipt_id,
        "timestamp": timestamp,
        "data": dict(data or {}),
    }


# --------------------------------------------------------------------------- #
# Transport (single seam — tests monkeypatch `_post_json`)
# --------------------------------------------------------------------------- #
def _post_json_sync(
    url: str, body: bytes, headers: Mapping[str, str], timeout: float
) -> int:
    """Blocking POST. Returns the HTTP status code (HTTP errors return their code)."""
    req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (https URLs from env)
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


async def _post_json(
    url: str, body: bytes, headers: Mapping[str, str], timeout: float
) -> int:
    return await asyncio.to_thread(_post_json_sync, url, body, headers, timeout)


# --------------------------------------------------------------------------- #
# Public helpers
# --------------------------------------------------------------------------- #
async def emit_event(event_type: str, receipt_id: str, data: dict) -> bool:
    """POST a signed arkheia.event.v1 envelope to ARKHEIA_WEBHOOK_URL. Never raises."""
    try:
        url = _env("ARKHEIA_WEBHOOK_URL")
        secret = _env("ARKHEIA_WEBHOOK_SECRET")
        if not url or not secret:
            logger.info("webhook skipped (not configured) event=%s receipt=%s", event_type, receipt_id)
            return False

        timestamp = utc_timestamp()
        body = canonical_json(build_envelope(event_type, receipt_id, data, timestamp))
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT,
            "X-Arkheia-Event": event_type,
            "X-Arkheia-Receipt": receipt_id,
            "X-Arkheia-Timestamp": timestamp,
            "X-Arkheia-Signature": compute_signature(secret, body),
        }

        status = await _post_json(url, body, headers, _timeout())
        ok = 200 <= status < 300
        if ok:
            logger.info("webhook delivered event=%s receipt=%s status=%s", event_type, receipt_id, status)
        else:
            logger.warning("webhook rejected event=%s receipt=%s status=%s", event_type, receipt_id, status)
        return ok
    except Exception as exc:  # never propagate into the background task runner
        logger.warning(
            "webhook failed event=%s receipt=%s error=%s", event_type, receipt_id, type(exc).__name__
        )
        return False


def _format_alert_text(event_type: str, receipt_id: str, data: Mapping[str, Any], timestamp: str) -> str:
    lines = [
        "ARKHEIA CPS — new event",
        "",
        f"Event:     {event_type}",
        f"Receipt:   {receipt_id}",
        f"Timestamp: {timestamp}",
        "",
    ]
    for key, value in (data or {}).items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        if "\n" in text:
            lines.append(f"{key}:")
            lines.extend(f"    {line}" for line in text.splitlines())
        else:
            lines.append(f"{key}: {text}")
    lines += ["", f"— {SCHEMA}"]
    return "\n".join(lines)


async def send_gmail_alert(event_type: str, receipt_id: str, data: dict) -> bool:
    """Send a plain-text alert email via Resend. Never raises."""
    try:
        api_key = _env("RESEND_API_KEY")
        to_raw = _env("ARKHEIA_ALERT_TO_EMAIL")
        from_email = _env("ARKHEIA_ALERT_FROM_EMAIL", DEFAULT_FROM_EMAIL) or DEFAULT_FROM_EMAIL
        recipients = [addr.strip() for addr in to_raw.split(",") if addr.strip()]
        if not api_key or not recipients:
            logger.info("email alert skipped (not configured) event=%s receipt=%s", event_type, receipt_id)
            return False

        timestamp = utc_timestamp()
        payload: dict[str, Any] = {
            "from": from_email,
            "to": recipients,
            "subject": f"[ARKHEIA] {event_type} — {receipt_id}",
            "text": _format_alert_text(event_type, receipt_id, data, timestamp),
        }
        work_email = (data or {}).get("work_email")
        if isinstance(work_email, str) and "@" in work_email and "\n" not in work_email:
            payload["reply_to"] = work_email.strip()

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            # Resend dedupes retries with the same key for 24h.
            "Idempotency-Key": f"{event_type}:{receipt_id}"[:256],
        }

        status = await _post_json(
            RESEND_ENDPOINT, json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers, _timeout()
        )
        ok = 200 <= status < 300
        if ok:
            logger.info("email alert sent event=%s receipt=%s status=%s", event_type, receipt_id, status)
        else:
            logger.warning("email alert rejected event=%s receipt=%s status=%s", event_type, receipt_id, status)
        return ok
    except Exception as exc:
        logger.warning(
            "email alert failed event=%s receipt=%s error=%s", event_type, receipt_id, type(exc).__name__
        )
        return False


async def notify_all(event_type: str, receipt_id: str, data: dict) -> dict[str, bool]:
    """Run both channels concurrently. Never raises. Intended for BackgroundTasks.add_task."""
    try:
        webhook_ok, email_ok = await asyncio.gather(
            emit_event(event_type, receipt_id, data),
            send_gmail_alert(event_type, receipt_id, data),
        )
        return {"webhook": bool(webhook_ok), "email": bool(email_ok)}
    except Exception as exc:  # defensive; children already swallow
        logger.warning("notify_all failed receipt=%s error=%s", receipt_id, type(exc).__name__)
        return {"webhook": False, "email": False}
          
