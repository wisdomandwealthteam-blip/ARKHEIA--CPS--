"""Owner-scoped reports and payments on a single persistent host.

The legacy checks/events JSON remains intact. Version 2 adds owner hashes,
immutable purchases, orders and finite trials in the SAME atomic commit. Every
operation takes an OS flock, including reads; writes fsync file and directory.
Unowned legacy rows are retained for operator review, never claimed by a caller.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from cps_backend.config import settings
from cps_backend.services.durable_json import atomic_write, locked_file

_lock = threading.Lock()
UNLOCKED = "unlocked"
DUPLICATE_EVENT = "duplicate_event"
UNKNOWN_CHECK = "unknown_check"
INVALID_PURCHASE = "invalid_purchase"
_EMPTY = {"checks": {}, "processed_events": {}}
_EXTENSIONS = ("owners", "purchases", "orders", "trials", "revoked_subscriptions")
TOKEN_PATTERN = re.compile(r"oc_[A-Za-z0-9_-]{43}\Z")
SESSION_PATTERN = re.compile(r"cs_(?:test|live)_[A-Za-z0-9]{16,255}\Z")


class ClearCheckStoreError(Exception):
    """Persistence failure; callers must respond retryable/unavailable."""


class ClearCheckStoreUnavailableError(ClearCheckStoreError):
    pass


class ClearCheckStoreCorruptError(ClearCheckStoreError):
    pass


def _path() -> str:
    return settings.clearcheck_store_path


@contextmanager
def _locked():
    try:
        with locked_file(_path(), _lock):
            yield
    except OSError:
        error = ClearCheckStoreUnavailableError("ClearCheck store is unavailable")
    else:
        return
    raise error


def _ensure_store_file() -> None:
    # Called under the cross-process lock: an existing file is never truncated.
    if not os.path.exists(_path()):
        _write_all(copy.deepcopy(_EMPTY))


def _validate_store(data: object) -> None:
    try:
        _validate_store_structure(data)
    except (KeyError, TypeError, ValueError, OverflowError):
        error = ClearCheckStoreCorruptError("ClearCheck store has an invalid structure")
    else:
        return
    raise error


def _validate_store_structure(data: object) -> None:
    def corrupt():
        raise ClearCheckStoreCorruptError("ClearCheck store has an invalid structure")
    if not isinstance(data, dict):
        corrupt()
    if not isinstance(data.get("checks"), dict) or not isinstance(data.get("processed_events"), dict):
        corrupt()
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in data["processed_events"].items()):
        corrupt()
    for check_id, record in data["checks"].items():
        if not isinstance(check_id, str) or not isinstance(record, dict) or not record:
            corrupt()
        if "check_id" in record and record["check_id"] != check_id:
            corrupt()
        for field in ("check_id", "created_at", "jurisdiction", "owner_id", "content_digest"):
            if field in record and not isinstance(record[field], str):
                corrupt()
        for field in ("unlocked_at", "unlock_event_id"):
            if field in record and record[field] is not None and not isinstance(record[field], str):
                corrupt()
        if "unlocked" in record and type(record["unlocked"]) is not bool:
            corrupt()
        if "findings_count" in record and (type(record["findings_count"]) is not int or record["findings_count"] < 0):
            corrupt()
        if "redacted_summary" in record and (not isinstance(record["redacted_summary"], list) or any(not isinstance(x, str) for x in record["redacted_summary"])):
            corrupt()
        if "findings" in record:
            if not isinstance(record["findings"], list):
                corrupt()
            for finding in record["findings"]:
                if not isinstance(finding, dict) or any(not isinstance(finding.get(f), str) for f in ("code", "severity", "account_ref", "field", "description")):
                    corrupt()
    if "schema_version" in data and data["schema_version"] != 2:
        corrupt()
    for section in _EXTENSIONS:
        if section in data and not isinstance(data[section], dict):
            corrupt()
        if data.get("schema_version") == 2 and section not in data:
            corrupt()
    owners = data.get("owners", {})
    owner_ids = set()
    for digest, record in owners.items():
        if not re.fullmatch(r"[a-f0-9]{64}", digest) or not isinstance(record, dict):
            corrupt()
        if not isinstance(record.get("owner_id"), str) or not re.fullmatch(r"own_[a-f0-9]{32}", record["owner_id"]) or not isinstance(record.get("created_at"), str):
            corrupt()
        if record["owner_id"] in owner_ids:
            corrupt()
        owner_ids.add(record["owner_id"])
    for record in data["checks"].values():
        if "owner_id" in record and record["owner_id"] not in owner_ids:
            corrupt()
        if "content_digest" in record and not re.fullmatch(r"[a-f0-9]{64}", record["content_digest"]):
            corrupt()
    purchases = data.get("purchases", {})
    orders = data.get("orders", {})
    for session_id, p in purchases.items():
        if not isinstance(session_id, str) or not SESSION_PATTERN.fullmatch(session_id) or len(session_id) > 255 or not isinstance(p, dict):
            corrupt()
        if p.get("session_id") != session_id or p.get("owner_id") not in owner_ids:
            corrupt()
        if p.get("plan") not in {"single_report", "trial_7d"} or p.get("mode") not in {"payment", "subscription"}:
            corrupt()
        if type(p.get("amount_cents")) is not int or not 0 < p["amount_cents"] <= 99999999 or p.get("currency") != "usd" or type(p.get("livemode")) is not bool:
            corrupt()
        if not isinstance(p.get("metadata"), dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in p["metadata"].items()):
            corrupt()
        if not isinstance(p.get("client_reference_id"), str) or not isinstance(p.get("created_at"), str) or p.get("order_id") not in orders:
            corrupt()
        if p["plan"] == "single_report" and not isinstance(p.get("check_id"), str):
            corrupt()
        expected_metadata = {"plan": p["plan"], "order_id": p["order_id"], "owner_ref": p["owner_id"]}
        if p["plan"] == "single_report":
            expected_metadata.update(purpose="clearcheck_unlock", check_id=p["check_id"])
            if p["mode"] != "payment" or p["client_reference_id"] != p["check_id"]:
                corrupt()
        else:
            expected_metadata["product"] = "clearcheck_gate"
            if p.get("check_id") is not None:
                if not isinstance(p["check_id"], str):
                    corrupt()
                expected_metadata["check_id"] = p["check_id"]
            if p["amount_cents"] != 100 or p["client_reference_id"] != p["order_id"]:
                corrupt()
        if p["metadata"] != expected_metadata or not session_id.startswith("cs_live_" if p["livemode"] else "cs_test_"):
            corrupt()
    for order_id, order in orders.items():
        if not isinstance(order, dict) or order.get("order_id") != order_id or order.get("owner_id") not in owner_ids:
            corrupt()
        if order.get("session_id") not in purchases or purchases[order["session_id"]]["order_id"] != order_id:
            corrupt()
        p = purchases[order["session_id"]]
        if any(order.get(k) != p.get(k) for k in ("owner_id", "plan", "check_id", "amount_cents", "currency", "created_at")) or order.get("status") not in {"pending", "paid", "canceled"}:
            corrupt()
    for session_id, trial in data.get("trials", {}).items():
        if not isinstance(trial, dict) or session_id not in purchases or trial.get("owner_id") != purchases[session_id]["owner_id"]:
            corrupt()
        if purchases[session_id]["plan"] != "trial_7d" or orders[purchases[session_id]["order_id"]]["status"] != "paid":
            corrupt()
        if trial.get("status") not in {"trial_active", "canceled"} or type(trial.get("trial_expires_at")) is not int or trial["trial_expires_at"] <= 0 or not isinstance(trial.get("stripe_customer_id"), str) or not re.fullmatch(r"cus_[A-Za-z0-9]{1,251}", trial["stripe_customer_id"]):
            corrupt()
        if trial.get("stripe_subscription_id") is not None and (not isinstance(trial["stripe_subscription_id"], str) or not re.fullmatch(r"sub_[A-Za-z0-9]{1,251}", trial["stripe_subscription_id"])):
            corrupt()
    if any(not isinstance(k, str) or v is not True for k, v in data.get("revoked_subscriptions", {}).items()):
        corrupt()
    recoveries = data.get("legacy_recoveries", {})
    if not isinstance(recoveries, dict):
        corrupt()
    for legacy_id, recovery in recoveries.items():
        original = data["checks"].get(legacy_id)
        if not original or original.get("owner_id") or not isinstance(recovery, dict):
            corrupt()
        row = data["checks"].get(recovery.get("new_check_id"))
        if not row or row.get("owner_id") != recovery.get("owner_id") or recovery.get("owner_id") not in owner_ids:
            corrupt()
        if not isinstance(recovery.get("review_digest"), str) or not re.fullmatch(r"[a-f0-9]{64}", recovery["review_digest"]) or not isinstance(recovery.get("recovered_at"), str):
            corrupt()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ClearCheckStoreCorruptError("ClearCheck store has duplicate keys")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ClearCheckStoreCorruptError("ClearCheck store has an invalid JSON value")


def _read_all() -> dict:
    _ensure_store_file()
    try:
        with open(_path(), encoding="utf-8") as stream:
            data = json.load(stream, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (UnicodeDecodeError, json.JSONDecodeError):
        error = ClearCheckStoreCorruptError("ClearCheck store cannot be decoded")
    except OSError:
        error = ClearCheckStoreUnavailableError("ClearCheck store is unavailable")
    else:
        _validate_store(data)
        # In-memory additive migration; original records, unlocks and event IDs
        # are preserved verbatim. Commit occurs only on the next actual write.
        data.setdefault("schema_version", 2)
        for section in _EXTENSIONS:
            data.setdefault(section, {})
        return data
    raise error


def _write_all(data: dict) -> None:
    _validate_store(data)
    try:
        atomic_write(_path(), data)
    except OSError:
        error = ClearCheckStoreUnavailableError("ClearCheck store is unavailable")
    else:
        return
    raise error


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_owner() -> str:
    token = "oc_" + secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    with _locked():
        data = _read_all()
        data["owners"][digest] = {"owner_id": "own_" + secrets.token_hex(16), "created_at": _now()}
        _write_all(data)
    return token


def resolve_owner(token: str) -> str | None:
    if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
        return None
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    with _locked():
        row = _read_all()["owners"].get(digest)
        return row["owner_id"] if row else None


def _has_owner(data: dict, owner_id: str) -> bool:
    return any(o["owner_id"] == owner_id for o in data["owners"].values())


def owner_exists(owner_id: str) -> bool:
    with _locked():
        return _has_owner(_read_all(), owner_id)


def get_check(check_id: str, owner_id: str | None = None) -> dict | None:
    """owner_id is required by HTTP callers. None is internal legacy inspection."""
    with _locked():
        data = _read_all()
        row = data["checks"].get(check_id)
        if row and (owner_id is None or row.get("owner_id") == owner_id):
            result = copy.deepcopy(row)
            if owner_id is not None:
                result["unlocked"] = _has_paid_report(data, check_id, owner_id)
            return result
        return None


def _has_paid_report(data: dict, check_id: str, owner_id: str) -> bool:
    row = data["checks"][check_id]
    if row.get("unlocked") is not True:
        return False
    for order in data["orders"].values():
        event_id = order.get("paid_event_id")
        if (order["owner_id"] == owner_id and order["plan"] == "single_report"
                and order["check_id"] == check_id and order["status"] == "paid"
                and isinstance(event_id, str) and event_id
                and event_id == row.get("unlock_event_id")
                and event_id in data["processed_events"]):
            return True
    for legacy_id, recovery in data.get("legacy_recoveries", {}).items():
        if (recovery["new_check_id"] == check_id and recovery["owner_id"] == owner_id
                and data["checks"][legacy_id].get("unlocked") is True):
            return True
    return False


def save_owned_check(record: dict, owner_id: str, content_digest: str) -> dict:
    with _locked():
        data = _read_all()
        if not _has_owner(data, owner_id):
            raise ValueError("Unknown owner")
        for row in data["checks"].values():
            if row.get("owner_id") == owner_id and row.get("content_digest") == content_digest:
                result = copy.deepcopy(row)
                result["unlocked"] = _has_paid_report(data, row["check_id"], owner_id)
                return result
        row = {**copy.deepcopy(record), "check_id": "chk_" + secrets.token_hex(16), "owner_id": owner_id, "content_digest": content_digest, "created_at": _now(), "unlocked": False}
        data["checks"][row["check_id"]] = row
        _write_all(data)
        return copy.deepcopy(row)


def save_check(record: dict) -> None:
    """Legacy/internal fixture maintenance; not exposed to consumers."""
    with _locked():
        data = _read_all()
        row = copy.deepcopy(record)
        existing = data["checks"].get(row["check_id"], {})
        # Never erase existing ownership, digest or paid linkage during refresh.
        for key in ("owner_id", "content_digest", "created_at", "unlocked", "unlocked_at", "unlock_event_id"):
            if key in existing:
                row[key] = existing[key]
        row.setdefault("created_at", _now())
        row.setdefault("unlocked", False)
        data["checks"][row["check_id"]] = row
        _write_all(data)


def mark_unlocked(check_id: str, event_id: str) -> str:
    """Internal legacy maintenance only. Webhooks MUST use fulfill_purchase."""
    with _locked():
        data = _read_all()
        if event_id in data["processed_events"]:
            return DUPLICATE_EVENT
        row = data["checks"].get(check_id)
        if row is None:
            return UNKNOWN_CHECK
        row.update(unlocked=True, unlocked_at=_now(), unlock_event_id=event_id)
        data["processed_events"][event_id] = _now()
        _write_all(data)
        return UNLOCKED


def record_purchase(session_id: str, *, owner_id: str, order_id: str, plan: str,
                    check_id: str | None, amount_cents: int, currency: str,
                    mode: str, livemode: bool, metadata: dict, client_reference_id: str) -> None:
    with _locked():
        data = _read_all()
        if not _has_owner(data, owner_id) or session_id in data["purchases"] or order_id in data["orders"]:
            raise ValueError("Invalid or duplicate purchase")
        if check_id is not None:
            row = data["checks"].get(check_id)
            if not row or row.get("owner_id") != owner_id:
                raise ValueError("Invalid purchase owner")
        p = dict(session_id=session_id, owner_id=owner_id, order_id=order_id, plan=plan,
                 check_id=check_id, amount_cents=amount_cents, currency=currency, mode=mode,
                 livemode=livemode, metadata=copy.deepcopy(metadata), client_reference_id=client_reference_id,
                 created_at=_now())
        data["purchases"][session_id] = p
        data["orders"][order_id] = {**p, "status": "pending"}
        _write_all(data)


def get_purchase(session_id: str, owner_id: str) -> dict | None:
    with _locked():
        row = _read_all()["purchases"].get(session_id)
        return copy.deepcopy(row) if row and row["owner_id"] == owner_id else None


def fulfill_purchase(session: dict, event_id: str, completed_at: int | None, event_livemode: bool | None) -> str:
    """Validate immutable expectations and commit payment+event+entitlement once."""
    with _locked():
        data = _read_all()
        session_id = session.get("id")
        if not isinstance(session_id, str):
            return INVALID_PURCHASE
        p = data["purchases"].get(session_id)
        if p is None:
            return UNKNOWN_CHECK
        if not isinstance(event_id, str) or not event_id or len(event_id) > 255:
            return INVALID_PURCHASE
        if (session.get("payment_status") != "paid"
            or session.get("mode") != p["mode"]
            or type(session.get("amount_total")) is not int or session["amount_total"] != p["amount_cents"]
            or session.get("currency") != p["currency"]
            or type(session.get("livemode")) is not bool or session["livemode"] != p["livemode"]
            or type(event_livemode) is not bool or event_livemode != p["livemode"]
            or session.get("metadata") != p["metadata"]
            or session.get("client_reference_id") != p["client_reference_id"]):
            return INVALID_PURCHASE
        if p["plan"] == "single_report":
            row = data["checks"].get(p["check_id"])
            if row is None:
                return UNKNOWN_CHECK
            if row.get("owner_id") != p["owner_id"]:
                return INVALID_PURCHASE
        else:
            customer = session.get("customer")
            subscription = session.get("subscription")
            now = int(datetime.now(timezone.utc).timestamp())
            if (not isinstance(customer, str) or not re.fullmatch(r"cus_[A-Za-z0-9]{1,251}", customer)
                or (p["mode"] == "subscription" and (not isinstance(subscription, str) or not re.fullmatch(r"sub_[A-Za-z0-9]{1,251}", subscription)))
                or (p["mode"] == "payment" and subscription is not None)
                or type(completed_at) is not int or not 0 < completed_at <= now + 300):
                return INVALID_PURCHASE
        # Validate even duplicates. Different paid event IDs for one session do
        # not create a second entitlement or move the original expiry/paid time.
        if event_id in data["processed_events"]:
            return DUPLICATE_EVENT
        order = data["orders"][p["order_id"]]
        if order["status"] == "paid":
            data["processed_events"][event_id] = _now()
            _write_all(data)
            return DUPLICATE_EVENT
        order.update(status="paid", paid_at=_now(), paid_event_id=event_id)
        if p["plan"] == "single_report":
            if not _has_paid_report(data, p["check_id"], p["owner_id"]):
                row.update(unlocked=True, unlocked_at=_now(), unlock_event_id=event_id)
        else:
            data["trials"][session_id] = dict(owner_id=p["owner_id"], stripe_customer_id=customer,
                stripe_subscription_id=subscription if p["mode"] == "subscription" else None,
                status="canceled" if subscription in data["revoked_subscriptions"] else "trial_active",
                trial_expires_at=min(completed_at, now) + 7 * 24 * 60 * 60)
        data["processed_events"][event_id] = _now()
        _write_all(data)
        return UNLOCKED


def _has_paid_trial(data: dict, session_id: str, trial: dict) -> bool:
    purchase = data["purchases"][session_id]
    order = data["orders"][purchase["order_id"]]
    event_id = order.get("paid_event_id")
    try:
        paid_at = datetime.fromisoformat(order["paid_at"])
        if paid_at.tzinfo is None:
            return False
        latest_expiry = paid_at.timestamp() + 7 * 24 * 60 * 60
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False
    return (order["status"] == "paid" and isinstance(event_id, str) and bool(event_id)
            and ((purchase["mode"] == "subscription") == bool(trial["stripe_subscription_id"]))
            and event_id in data["processed_events"] and trial["trial_expires_at"] <= latest_expiry)


def _effective_trial(data: dict, trial: dict) -> dict:
    result = copy.deepcopy(trial)
    if result["stripe_subscription_id"] in data["revoked_subscriptions"]:
        result["status"] = "canceled"
    return result


def get_owned_trial(session_id: str, owner_id: str) -> dict | None:
    with _locked():
        data = _read_all()
        row = data["trials"].get(session_id)
        return _effective_trial(data, row) if row and row["owner_id"] == owner_id and _has_paid_trial(data, session_id, row) else None


def owner_trial(owner_id: str) -> dict | None:
    with _locked():
        data = _read_all()
        trials = [_effective_trial(data, t) for session_id, t in data["trials"].items()
                  if t["owner_id"] == owner_id and _has_paid_trial(data, session_id, t)]
    # Prefer usable/most recent entitlement, but preserve portal availability
    # after expiry or cancellation of a recurring subscription.
    now = datetime.now(timezone.utc).timestamp()
    return max(trials, key=lambda t: (t["status"] == "trial_active" and t["trial_expires_at"] > now, t["trial_expires_at"])) if trials else None


def owner_portal_trial(owner_id: str) -> dict | None:
    with _locked():
        data = _read_all()
        trials = [_effective_trial(data, t) for session_id, t in data["trials"].items()
                  if t["owner_id"] == owner_id and _has_paid_trial(data, session_id, t)]
    recurring = [t for t in trials if t["stripe_subscription_id"]]
    rows = recurring or trials
    return max(rows, key=lambda t: t["trial_expires_at"]) if rows else None


def revoke_trial_subscription(subscription_id: str) -> None:
    with _locked():
        data = _read_all()
        data["revoked_subscriptions"][subscription_id] = True
        for row in data["trials"].values():
            if row["stripe_subscription_id"] == subscription_id:
                row["status"] = "canceled"
        _write_all(data)


def list_orders(owner_id: str) -> list[dict]:
    fields = ("order_id", "check_id", "plan", "status", "amount_cents", "currency", "created_at")
    with _locked():
        rows = [o for o in _read_all()["orders"].values() if o["owner_id"] == owner_id]
        return [{key: row.get(key) for key in fields} for row in sorted(rows, key=lambda o: o["created_at"], reverse=True)]


def was_event_processed(event_id: str) -> bool:
    with _locked():
        return event_id in _read_all()["processed_events"]


def recover_reviewed_legacy_check(check_id: str, owner_id: str, review_digest: str) -> str:
    """OFFLINE OPERATOR ONLY; must never be wired to a consumer API.

    Independent payment/identity review is required before invoking. The digest
    identifies the private evidence bundle; it is an audit reference, NOT proof
    or consumer authorization. Original legacy records remain byte-for-byte in
    the checks section. Recovery is once-only to a fresh owner-bound random ID.
    See docs/consumer-ownership-payments.md for the operator approval process.
    """
    if not isinstance(review_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", review_digest):
        raise ValueError("An approved review digest is required")
    with _locked():
        data = _read_all()
        if not _has_owner(data, owner_id):
            raise ValueError("Unknown recovery owner")
        original = data["checks"].get(check_id)
        if not original or original.get("owner_id") or not original.get("unlocked"):
            raise ValueError("No unowned paid legacy report is eligible")
        recoveries = data.setdefault("legacy_recoveries", {})
        prior = recoveries.get(check_id)
        if prior:
            if prior["owner_id"] != owner_id or prior["review_digest"] != review_digest:
                raise ValueError("Legacy recovery already assigned")
            return prior["new_check_id"]
        new_id = "chk_" + secrets.token_hex(16)
        row = {**copy.deepcopy(original), "check_id": new_id, "owner_id": owner_id}
        row.pop("content_digest", None)
        data["checks"][new_id] = row
        recoveries[check_id] = dict(owner_id=owner_id, new_check_id=new_id,
            review_digest=review_digest, recovered_at=_now())
        _write_all(data)
        return new_id
