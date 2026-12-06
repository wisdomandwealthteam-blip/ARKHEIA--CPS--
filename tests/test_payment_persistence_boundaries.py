"""Durability/corruption tests. Fault injection is local and keeps real predicates."""
from __future__ import annotations

import copy
import errno
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

import pytest
import stripe
from fastapi.testclient import TestClient

from cps_backend.config import settings
from cps_backend.main import app
from cps_backend.services import billing_store as billing, clearcheck_store as store, durable_json
from tests.payment_helpers import new_owner, fake_checkout, bind_purchase, paid_session, paid_trial

SECRET = "whsec_local_fault_only"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    values = dict(clearcheck_store_path=str(tmp_path / "checks.json"), billing_store_path=str(tmp_path / "billing.json"),
        stripe_secret_key="sk_test_local_fault_only", stripe_webhook_secret=SECRET,
        public_base_url="https://ericscott.ai", environment="development", clearcheck_price_cents=999)
    old = {k: getattr(settings, k) for k in values}
    for k, v in values.items():
        object.__setattr__(settings, k, v)
    monkeypatch.setattr(stripe.checkout.Session, "create", fake_checkout)
    yield
    for k, v in old.items():
        object.__setattr__(settings, k, v)


def subscription():
    return billing.SubscriptionRecord(tenant_id="tenant", stripe_customer_id="cus_local", stripe_subscription_id="sub_local",
        tier="pro", status="active", current_period_end=None, updated_at="")


def setup_purchase(trial=False):
    token, owner = new_owner()
    check = store.save_owned_check(dict(findings=[], findings_count=0), owner, "a" * 64)["check_id"]
    p = bind_purchase(owner, None if trial else check, trial=trial)
    return token, owner, check, p


def signed_webhook(p):
    event = dict(id="evt_fault_local", object="event", type="checkout.session.completed", livemode=False,
        created=int(time.time()), data={"object": paid_session(p)})
    payload = json.dumps(event).encode()
    stamp = int(time.time())
    mac = hmac.new(SECRET.encode(), str(stamp).encode() + b"." + payload, hashlib.sha256).hexdigest()
    with TestClient(app, raise_server_exceptions=False) as client:
        return client.post("/api/stripe/webhook", content=payload, headers={"Stripe-Signature": f"t={stamp},v1={mac}"})


@pytest.mark.parametrize("contents", [
    b'{secret-corrupt', b'\xffsecret', b'[]', b'null', b'{"tenant": null}', b'{"tenant": {}}',
    b'{"tenant": {}, "tenant": {}}', b'{"tenant": NaN}', b'{"tenant": Infinity}',
    json.dumps({"tenant": {"tenant_id": "different", "stripe_customer_id": None, "stripe_subscription_id": None,
        "tier": "pro", "status": "active", "current_period_end": None, "updated_at": ""}}).encode(),
    json.dumps({"tenant": {"tenant_id": "tenant", "stripe_customer_id": ["secret"], "stripe_subscription_id": None,
        "tier": "pro", "status": "active", "current_period_end": None, "updated_at": ""}}).encode(),
])
def test_legacy_billing_corruption_is_never_empty_or_overwritten(contents, caplog):
    path = Path(settings.billing_store_path)
    path.write_bytes(contents)
    for operation in (lambda: billing.get_subscription("tenant"), lambda: billing.upsert_subscription(subscription()),
        lambda: billing.delete_subscription("tenant"), billing.all_subscriptions, lambda: billing.effective_tier("tenant")):
        with pytest.raises(billing.BillingStoreError) as error:
            operation()
        assert error.value.__context__ is None
        assert "secret" not in "".join(traceback.format_exception(error.value))
        assert path.read_bytes() == contents
    assert "secret" not in caplog.text


def test_legacy_billing_valid_record_survives_restart():
    billing.upsert_subscription(subscription())
    before = Path(settings.billing_store_path).read_bytes()
    env = {**os.environ, "CPS_BILLING_STORE_PATH": settings.billing_store_path}
    result = subprocess.run([sys.executable, "-c", "from cps_backend.services.billing_store import get_subscription; assert get_subscription('tenant').is_active()"], env=env, capture_output=True)
    assert result.returncode == 0
    assert Path(settings.billing_store_path).read_bytes() == before
    assert (Path(settings.billing_store_path).stat().st_mode & 0o777) == 0o600


def test_durable_json_fsyncs_file_then_replace_then_directory(monkeypatch):
    events = []
    fsync, replace = os.fsync, os.replace
    def sync(fd):
        events.append("fsync")
        return fsync(fd)
    def swap(a, b):
        events.append("replace")
        return replace(a, b)
    monkeypatch.setattr(durable_json.os, "fsync", sync)
    monkeypatch.setattr(durable_json.os, "replace", swap)
    new_owner()
    assert events == ["fsync", "replace", "fsync", "fsync", "replace", "fsync"]


@pytest.mark.parametrize("trial", [False, True])
@pytest.mark.parametrize("stage", ["dump", "file_fsync", "replace", "directory_fsync"])
def test_paid_event_order_and_entitlement_commit_all_or_none_before_ack(trial, stage, monkeypatch, caplog):
    token, owner, check, p = setup_purchase(trial)
    original = Path(settings.clearcheck_store_path).read_bytes()
    calls = 0
    fsync = durable_json.os.fsync
    def diskfull(*a, **k):
        raise OSError(errno.ENOSPC, "secret-disk-detail")
    def fault_sync(fd):
        nonlocal calls
        calls += 1
        if calls == (1 if stage == "file_fsync" else 2):
            diskfull()
        return fsync(fd)
    with monkeypatch.context() as m:
        if stage == "dump":
            m.setattr(durable_json.json, "dump", diskfull)
        elif stage == "replace":
            m.setattr(durable_json.os, "replace", diskfull)
        else:
            m.setattr(durable_json.os, "fsync", fault_sync)
        response = signed_webhook(p)
        assert response.status_code == 503
        assert "secret-disk-detail" not in response.text + caplog.text
    data = json.loads(Path(settings.clearcheck_store_path).read_text())
    if stage == "directory_fsync":
        # replace succeeded but durability confirmation failed. 503 is correct;
        # retry sees the complete transaction and cannot double-fulfill it.
        assert data["orders"][p["order_id"]]["status"] == "paid"
        assert "evt_fault_local" in data["processed_events"]
        if trial:
            assert p["session_id"] in data["trials"]
        else:
            assert data["checks"][check]["unlocked"]
    else:
        assert Path(settings.clearcheck_store_path).read_bytes() == original
        assert data["orders"][p["order_id"]]["status"] == "pending"
        assert "evt_fault_local" not in data["processed_events"]
        assert p["session_id"] not in data["trials"]
        assert not data["checks"][check]["unlocked"]
    assert signed_webhook(p).status_code == 200
    assert store.was_event_processed("evt_fault_local")
    assert store.list_orders(owner)[0]["status"] == "paid"
    if trial:
        assert store.get_owned_trial(p["session_id"], owner)["status"] == "trial_active"
    else:
        assert store.get_check(check, owner)["unlocked"]
    assert list(Path(settings.clearcheck_store_path).parent.glob(".payment-store-*")) == []


@pytest.mark.parametrize("stage", ["file_fsync", "replace", "directory_fsync"])
def test_checkout_never_returns_provider_url_before_durable_order(stage, monkeypatch):
    token, owner = new_owner()
    check = store.save_owned_check(dict(findings=[], findings_count=0), owner, "b" * 64)["check_id"]
    calls = 0
    fsync = durable_json.os.fsync
    def fail(*a, **k):
        raise OSError("secret-pending-store")
    def fault_sync(fd):
        nonlocal calls
        calls += 1
        if calls == (1 if stage == "file_fsync" else 2):
            fail()
        return fsync(fd)
    with monkeypatch.context() as m:
        if stage == "replace":
            m.setattr(durable_json.os, "replace", fail)
        else:
            m.setattr(durable_json.os, "fsync", fault_sync)
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post("/api/clearcheck/checkout", json={"check_id": check}, headers={"Authorization": "Bearer " + token})
    assert response.status_code == 503
    assert "checkout_url" not in response.text
    assert "secret-pending-store" not in response.text
    data = json.loads(Path(settings.clearcheck_store_path).read_text())
    assert len(data["purchases"]) == len(data["orders"])
    assert not store.get_check(check, owner)["unlocked"]


@pytest.mark.parametrize("mutation", [
    "owners_list", "owner_id_list", "purchase_owner_list", "purchase_metadata_owner", "purchase_amount_bool",
    "purchase_environment", "order_amount", "order_missing", "trials_bad_value", "missing_section", "version",
])
def test_security_critical_corruption_never_rewritten_or_exposed(mutation, caplog):
    token, owner, check, p = setup_purchase()
    path = Path(settings.clearcheck_store_path)
    data = json.loads(path.read_text())
    if mutation == "owners_list":
        data["owners"] = []
    elif mutation == "owner_id_list":
        next(iter(data["owners"].values()))["owner_id"] = ["secret"]
    elif mutation == "purchase_owner_list":
        data["purchases"][p["session_id"]]["owner_id"] = ["secret"]
    elif mutation == "purchase_metadata_owner":
        data["purchases"][p["session_id"]]["metadata"]["owner_ref"] = "wrong-owner"
    elif mutation == "purchase_amount_bool":
        data["purchases"][p["session_id"]]["amount_cents"] = True
    elif mutation == "purchase_environment":
        data["purchases"][p["session_id"]]["livemode"] = True
    elif mutation == "order_amount":
        data["orders"][p["order_id"]]["amount_cents"] = 1
    elif mutation == "order_missing":
        data["orders"].clear()
    elif mutation == "trials_bad_value":
        data["trials"][p["session_id"]] = "secret"
    elif mutation == "missing_section":
        del data["orders"]
    elif mutation == "version":
        data["schema_version"] = 999
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    for operation in (lambda: store.resolve_owner(token), lambda: store.get_check(check),
        lambda: store.fulfill_purchase(paid_session(p), "evt_corrupt", int(time.time()), False), store.create_owner):
        with pytest.raises(store.ClearCheckStoreCorruptError) as error:
            operation()
        assert error.value.__context__ is None
        assert "secret" not in "".join(traceback.format_exception(error.value))
        assert path.read_bytes() == before
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/clearcheck/orders", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 503
    assert "secret" not in response.text + caplog.text
    assert path.read_bytes() == before


@pytest.mark.parametrize("after_replace", [False, True])
def test_process_interruption_at_replace_keeps_one_complete_version(after_replace):
    token, owner, check, p = setup_purchase()
    before = Path(settings.clearcheck_store_path).read_bytes()
    env = {**os.environ, "CPS_CLEARCHECK_STORE_PATH": settings.clearcheck_store_path}
    code = f"""import json,sys,os,time
from cps_backend.services import clearcheck_store as s, durable_json as d
original = d.os.replace
def interrupted(a,b):
    if {after_replace!r}:
        original(a,b)
    os._exit(77)
d.os.replace = interrupted
s.fulfill_purchase(json.load(sys.stdin),'evt_interrupted',int(time.time()),False)
"""
    result = subprocess.run([sys.executable, "-c", code], input=json.dumps(paid_session(p)), text=True, capture_output=True, env=env)
    assert result.returncode == 77
    if not after_replace:
        assert Path(settings.clearcheck_store_path).read_bytes() == before
        assert not store.was_event_processed("evt_interrupted")
        assert not store.get_check(check, owner)["unlocked"]
    else:
        assert store.was_event_processed("evt_interrupted")
        assert store.get_check(check, owner)["unlocked"]
        assert store.list_orders(owner)[0]["status"] == "paid"
    assert store.fulfill_purchase(paid_session(p), "evt_interrupted", int(time.time()), False) in (store.UNLOCKED, store.DUPLICATE_EVENT)
    assert store.get_check(check, owner)["unlocked"]


def test_offline_reviewed_legacy_recovery_preserves_original_and_is_once_only():
    legacy = {"check_id": "chk_legacy", "unlocked": True, "findings": [], "unlock_event_id": "evt_old", "unlocked_at": "2025-01-01"}
    Path(settings.clearcheck_store_path).write_text(json.dumps({"checks": {"chk_legacy": legacy}, "processed_events": {"evt_old": "2025-01-01"}}))
    token, owner = new_owner()
    _, other = new_owner()
    digest = "a" * 64
    new_id = store.recover_reviewed_legacy_check("chk_legacy", owner, digest)
    assert new_id != "chk_legacy" and len(new_id) == 36
    assert store.get_check("chk_legacy") == legacy
    assert store.get_check("chk_legacy", owner) is None
    assert store.get_check(new_id, owner)["unlocked"]
    assert store.recover_reviewed_legacy_check("chk_legacy", owner, digest) == new_id
    with pytest.raises(ValueError):
        store.recover_reviewed_legacy_check("chk_legacy", other, digest)
    with pytest.raises(ValueError):
        store.recover_reviewed_legacy_check("chk_legacy", owner, "b" * 64)
    with pytest.raises(ValueError):
        store.recover_reviewed_legacy_check(new_id, other, digest)
    with pytest.raises(ValueError):
        store.recover_reviewed_legacy_check("chk_legacy", owner, "invalid")
    assert len(json.loads(Path(settings.clearcheck_store_path).read_text())["legacy_recoveries"]) == 1
    assert not any("recovery" in path or "recover" in path for path in app.openapi()["paths"])


def test_unpaid_legacy_or_unknown_owner_is_not_recoverable():
    token, owner = new_owner()
    store.save_check({"check_id": "chk_unpaid", "findings": []})
    with pytest.raises(ValueError):
        store.recover_reviewed_legacy_check("chk_unpaid", owner, "a" * 64)
    store.mark_unlocked("chk_unpaid", "evt_internal_fixture")
    with pytest.raises(ValueError):
        store.recover_reviewed_legacy_check("chk_unpaid", "own_unknown", "a" * 64)


def test_cross_process_lock_timeout_is_bounded_and_safe(monkeypatch):
    new_owner()
    moments = iter([0.0, 10.0])
    def blocked(*a, **k):
        raise BlockingIOError("private-lock-path")
    monkeypatch.setattr(durable_json.fcntl, "flock", blocked)
    monkeypatch.setattr(durable_json.time, "monotonic", lambda: next(moments))
    with pytest.raises(store.ClearCheckStoreUnavailableError) as error:
        store.owner_exists("unknown")
    assert error.value.__context__ is None
    assert "private-lock-path" not in "".join(traceback.format_exception(error.value))
