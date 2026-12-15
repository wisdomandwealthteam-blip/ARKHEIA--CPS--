"""Private durable inquiry log on the existing single-host POSIX disk.

No public read API. Existing or corrupt records are never silently reset. Both
file and parent-directory fsync must finish before acknowledging a receipt.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone

from cps_backend.config import settings
from cps_backend.schemas.pilot import PilotInquiry
from cps_backend.services.durable_json import atomic_write, invalid_constant, locked_file, unique_object

_lock = threading.Lock()
MAX_STORE_BYTES = 16 * 1024 * 1024
MAX_INQUIRIES = 10_000


class PilotInquiryStoreError(Exception):
    """Storage is unavailable; callers must not claim receipt."""


def _validate(data: object) -> None:
    if not isinstance(data, dict) or set(data) != {"schema_version", "inquiries"}:
        raise ValueError("Invalid inquiry store")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("Invalid inquiry store")
    rows = data["inquiries"]
    if not isinstance(rows, dict) or len(rows) > MAX_INQUIRIES:
        raise ValueError("Invalid inquiry store")
    for inquiry_id, row in rows.items():
        if not isinstance(inquiry_id, str) or not re.fullmatch(r"inq_[0-9a-f]{32}", inquiry_id):
            raise ValueError("Invalid inquiry store")
        if not isinstance(row, dict) or set(row) != {
            "inquiry_id", "received_at", "name", "work_email", "workflow_note"
        } or row["inquiry_id"] != inquiry_id or not isinstance(row["received_at"], str):
            raise ValueError("Invalid inquiry store")
        received_at = datetime.fromisoformat(row["received_at"])
        if received_at.tzinfo is None or received_at.utcoffset() != timezone.utc.utcoffset(received_at):
            raise ValueError("Invalid inquiry store")
        payload = {key: row[key] for key in PilotInquiry.model_fields}
        if PilotInquiry.model_validate(payload).model_dump() != payload:
            raise ValueError("Invalid inquiry store")


def _read(path: str) -> dict:
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_STORE_BYTES + 1)
    except FileNotFoundError:
        return {"schema_version": 1, "inquiries": {}}
    if len(raw) > MAX_STORE_BYTES:
        raise ValueError("Inquiry store capacity exceeded")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
    _validate(data)
    return data


def record_inquiry(inquiry: PilotInquiry) -> str:
    """Return only the opaque ID after a successful, flushed durable commit."""
    path = settings.pilot_inquiry_store_path
    try:
        with locked_file(path, _lock):
            data = _read(path)
            if len(data["inquiries"]) >= MAX_INQUIRIES:
                raise ValueError("Inquiry store capacity exceeded")
            inquiry_id = "inq_" + uuid.uuid4().hex
            if inquiry_id in data["inquiries"]:
                raise ValueError("Duplicate inquiry ID")
            data["inquiries"][inquiry_id] = {
                **inquiry.model_dump(), "inquiry_id": inquiry_id,
                "received_at": datetime.now(timezone.utc).isoformat(),
            }
            # Match atomic_write's encoding/indentation so a full store cannot
            # be acknowledged and then become unreadable on the next request.
            if len(json.dumps(data, indent=2, allow_nan=False).encode("utf-8")) > MAX_STORE_BYTES:
                raise ValueError("Inquiry store capacity exceeded")
            atomic_write(path, data)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
        error = PilotInquiryStoreError("Inquiry storage is temporarily unavailable.")
    else:
        return inquiry_id
    # Do not retain decoder documents or underlying exceptions containing PII.
    raise error
