"""Public Stripe webhook aliases exercise real signatures and isolated disk stores."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from cps_backend.config import settings
from cps_backend.main import app
from cps_backend.services import billing_store, clearcheck_store
from tests.payment_helpers import new_owner, bind_purchase, paid_session, purchase_metadata, SESSION_ID


WEBHOOK_PATHS = ("/api/stripe/webhook", "/api/clearcheck/webhook", "/billing/webhook")
WEBHOOK_SECRET = "whsec_local_route_test_only"
CHECK_ID = "chk_webhook_route"
ROUTE_SESSION_ID = "cs_test_route0123456789abcdef012345"
client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path):
    updates = {
        "clearcheck_store_path": str(tmp_path / "persistent-data" / "clearcheck_checks.json"),
        "billing_store_path": str(tmp_path / "persistent-data" / "subscriptions.json"),
        "stripe_webhook_secret": WEBHOOK_SECRET,
        # Receiving a signed webhook must not require the Stripe API key.
        "stripe_secret_key": "",
        "require_auth": True,
    }
    originals = {name: getattr(settings, name) for name in updates}
    for name, value in updates.items():
        object.__setattr__(settings, name, value)
    global OWNER
    token, OWNER = new_owner()
    client.headers["Authorization"] = "Bearer " + token
    yield
    client.headers.pop("Authorization", None)
    for name, value in originals.items():
        object.__setattr__(settings, name, value)


@pytest.fixture(params=WEBHOOK_PATHS)
def webhook_path(request):
    return request.param


def save_check(check_id=CHECK_ID):
    clearcheck_store.save_check({"check_id": check_id, "owner_id": OWNER, "findings": [], "findings_count": 0})
    if check_id == CHECK_ID:
        bind_purchase(OWNER, check_id, session_id=ROUTE_SESSION_ID)


def event_payload(*, metadata=None, event_type="checkout.session.completed", **session_updates):
    if metadata is None:
        metadata = purchase_metadata(OWNER, CHECK_ID)
    session = {
        "id": ROUTE_SESSION_ID,
        "amount_total": 999, "currency": "usd", "livemode": False,
        "client_reference_id": CHECK_ID,
        "object": "checkout.session",
        "mode": "payment",
        "payment_status": "paid",
        "metadata": metadata,
    }
    session.update(session_updates)
    return json.dumps({
        "id": "evt_webhook_route",
        "object": "event",
        "type": event_type,
        "created": int(time.time()), "livemode": False,
        "data": {"object": session},
    }).encode()


def signed_headers(payload, *, secret=WEBHOOK_SECRET, timestamp=None):
    if timestamp is None:
        timestamp = int(time.time())
    mac = hmac.new(secret.encode(), str(timestamp).encode() + b"." + payload, hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "Stripe-Signature": f"t={timestamp},v1={mac}"}


def send(path, payload, **signature_options):
    return client.post(path, content=payload, headers=signed_headers(payload, **signature_options))


def test_signed_completed_unlocks_persistent_report_without_api_key(webhook_path):
    save_check()
    report_path = f"/api/clearcheck/report/{CHECK_ID}"
    assert client.get(report_path).status_code == 402
    response = send(webhook_path, event_payload())
    assert response.status_code == 200
    assert response.json() == {"received": True}
    stored = json.loads(Path(settings.clearcheck_store_path).read_text())
    record = stored["checks"][CHECK_ID]
    assert record["unlocked"] is True
    assert record["unlocked_at"]
    assert record["unlock_event_id"] == "evt_webhook_route"
    assert list(stored["processed_events"]) == ["evt_webhook_route"]
    report = client.get(report_path)
    assert report.status_code == 200
    assert report.json()["unlocked"] is True
    assert report.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("metadata,reference", [
    ({"purpose": "clearcheck_unlock"}, CHECK_ID),
    ({"purpose": "clearcheck_unlock", "check_id": None}, CHECK_ID),
    ({"purpose": "clearcheck_unlock", "check_id": ""}, CHECK_ID),
    ({"check_id": CHECK_ID}, None),
    ({}, CHECK_ID),
])
def test_missing_binding_metadata_is_noop(webhook_path, metadata, reference):
    save_check()
    expected = 400 if metadata.get("check_id") == "" else 200
    assert send(webhook_path, event_payload(metadata=metadata, client_reference_id=reference)).status_code == expected
    assert clearcheck_store.get_check(CHECK_ID)["unlocked"] is False


def test_null_metadata_never_uses_legacy_client_reference(webhook_path):
    save_check()
    payload = json.loads(event_payload())
    payload["data"]["object"]["metadata"] = None
    payload["data"]["object"]["client_reference_id"] = CHECK_ID
    assert send(webhook_path, json.dumps(payload).encode()).status_code == 200
    assert clearcheck_store.get_check(CHECK_ID)["unlocked"] is False


def test_conflicting_metadata_and_reference_never_unlock(webhook_path):
    save_check()
    save_check("chk_other")
    assert send(webhook_path, event_payload(client_reference_id="chk_other")).status_code == 200
    assert clearcheck_store.get_check(CHECK_ID)["unlocked"] is False
    assert clearcheck_store.get_check("chk_other")["unlocked"] is False


def test_unbound_legacy_metadata_identifier_is_never_fulfilled(webhook_path):
    check_id = "legacy check/with spaces"
    save_check(check_id)
    assert send(webhook_path, event_payload(metadata={"check_id": check_id})).status_code == 200
    assert clearcheck_store.get_check(check_id)["unlocked"] is False


@pytest.mark.parametrize("bad_id", [[], {}, 123, True, " \t\n"])
def test_malformed_metadata_identifier_does_not_fall_back(webhook_path, bad_id):
    save_check()
    response = send(webhook_path, event_payload(
        metadata={"purpose": "clearcheck_unlock", "check_id": bad_id}, client_reference_id=CHECK_ID,
    ))
    assert response.status_code == 400
    assert not clearcheck_store.get_check(CHECK_ID)["unlocked"]
    assert not clearcheck_store.was_event_processed("evt_webhook_route")


@pytest.mark.parametrize("metadata", [[], "private@example.com", 123, False])
def test_malformed_metadata_is_sanitized_and_never_unlocks(webhook_path, metadata, caplog):
    save_check()
    response = send(webhook_path, event_payload(metadata=metadata, client_reference_id=CHECK_ID))
    assert response.status_code == 400
    assert "private@example.com" not in response.text + caplog.text
    assert not clearcheck_store.get_check(CHECK_ID)["unlocked"]


@pytest.mark.parametrize("metadata,reference", [
    ({"purpose": "subscription", "check_id": CHECK_ID}, CHECK_ID),
    ({"product": "another_product", "check_id": CHECK_ID}, CHECK_ID),
    ({"plan": "another_plan", "check_id": CHECK_ID}, CHECK_ID),
    ({}, "tenant-reference"),
    ({"purpose": "clearcheck_unlock"}, None),
])
def test_unrelated_or_unattributed_checkout_is_noop(webhook_path, metadata, reference):
    save_check()
    response = send(webhook_path, event_payload(metadata=metadata, client_reference_id=reference))
    assert response.status_code == 200
    assert not clearcheck_store.get_check(CHECK_ID)["unlocked"]
    assert not clearcheck_store.was_event_processed("evt_webhook_route")


@pytest.mark.parametrize("case", ["missing", "wrong", "expired", "tampered"])
def test_invalid_signature_never_mutates_store(webhook_path, case):
    save_check()
    before = Path(settings.clearcheck_store_path).read_bytes()
    payload = event_payload()
    headers = signed_headers(payload)
    if case == "missing":
        headers = {}
    elif case == "wrong":
        headers = signed_headers(payload, secret="whsec_wrong_local_test")
    elif case == "expired":
        headers = signed_headers(payload, timestamp=int(time.time()) - 600)
    else:
        payload += b" "
    response = client.post(webhook_path, content=payload, headers=headers)
    assert response.status_code == 400
    assert Path(settings.clearcheck_store_path).read_bytes() == before


@pytest.mark.parametrize("secret", ["", " \t\n"])
def test_missing_signing_secret_fails_closed(webhook_path, secret):
    save_check()
    object.__setattr__(settings, "stripe_webhook_secret", secret)
    response = send(webhook_path, event_payload())
    assert response.status_code == 503
    assert not clearcheck_store.get_check(CHECK_ID)["unlocked"]


@pytest.mark.parametrize("updates", [
    {"payment_status": "unpaid"}, {"payment_status": "no_payment_required"},
    {"payment_status": None}, {"mode": "subscription"}, {"mode": "setup"},
    {"event_type": "checkout.session.async_payment_failed"}, {"event_type": "unhandled.event"},
])
def test_unpaid_wrong_mode_and_non_success_events_do_not_unlock(webhook_path, updates):
    save_check()
    assert send(webhook_path, event_payload(**updates)).status_code == 200
    assert not clearcheck_store.get_check(CHECK_ID)["unlocked"]
    assert not clearcheck_store.was_event_processed("evt_webhook_route")


def test_paid_async_success_is_supported(webhook_path):
    save_check()
    assert send(webhook_path, event_payload(event_type="checkout.session.async_payment_succeeded")).status_code == 200
    assert clearcheck_store.get_check(CHECK_ID)["unlocked"] is True


def test_unknown_check_can_be_retried_without_consuming_event(webhook_path):
    payload = event_payload()
    assert send(webhook_path, payload).status_code == 503
    assert not clearcheck_store.was_event_processed("evt_webhook_route")
    save_check()
    assert send(webhook_path, payload).status_code == 200
    assert clearcheck_store.get_check(CHECK_ID)["unlocked"] is True


@pytest.mark.parametrize("error_type", [
    clearcheck_store.ClearCheckStoreUnavailableError, clearcheck_store.ClearCheckStoreCorruptError,
])
def test_disk_failure_is_retryable_without_claiming_success(webhook_path, error_type, monkeypatch, caplog):
    save_check()
    before = Path(settings.clearcheck_store_path).read_bytes()
    def fail(*args, **kwargs):
        raise error_type("private disk detail")
    monkeypatch.setattr(clearcheck_store, "_write_all", fail)
    response = send(webhook_path, event_payload())
    assert response.status_code == 503
    assert "private disk detail" not in response.text + caplog.text
    assert Path(settings.clearcheck_store_path).read_bytes() == before
    assert not clearcheck_store.was_event_processed("evt_webhook_route")


def test_same_event_across_all_aliases_is_a_persistent_noop():
    save_check()
    payload = event_payload()
    assert send(WEBHOOK_PATHS[0], payload).status_code == 200
    before = Path(settings.clearcheck_store_path).read_bytes()
    for path in WEBHOOK_PATHS:
        assert send(path, payload).status_code == 200
        assert Path(settings.clearcheck_store_path).read_bytes() == before
    env = os.environ.copy()
    env["CPS_CLEARCHECK_STORE_PATH"] = settings.clearcheck_store_path
    result = subprocess.run([
        sys.executable, "-c",
        "from cps_backend.services.clearcheck_store import get_check, was_event_processed; "
        f"assert get_check({CHECK_ID!r})['unlocked']; "
        "assert was_event_processed('evt_webhook_route')",
    ], env=env, capture_output=True, text=True)
    assert result.returncode == 0


def test_paid_trial_still_creates_only_finite_trial_entitlement(webhook_path):
    save_check()
    p = bind_purchase(OWNER, CHECK_ID, session_id=SESSION_ID, trial=True, order_id="ord_trial_route")
    payload = event_payload(**paid_session(p))
    assert send(webhook_path, payload).status_code == 200
    trial = clearcheck_store.get_owned_trial(SESSION_ID, OWNER)
    assert trial["status"] == "trial_active"
    assert trial["trial_expires_at"] > int(time.time())
    assert not clearcheck_store.get_check(CHECK_ID)["unlocked"]
    assert client.get(f"/api/clearcheck/report/{CHECK_ID}").status_code == 200


@pytest.mark.parametrize("payload", [b"{}", b"[]", b"null", b"{", b"\xff"])
def test_signed_invalid_payload_is_rejected(webhook_path, payload):
    save_check()
    assert send(webhook_path, payload).status_code == 400
    assert not clearcheck_store.get_check(CHECK_ID)["unlocked"]


def test_all_webhook_aliases_are_registered_but_hidden_from_schema():
    paths = app.openapi()["paths"]
    for path in WEBHOOK_PATHS:
        assert path not in paths
        # Signature rejection proves routing reached the handler, not a 404.
        assert client.post(path, content=b"{}").status_code == 400
