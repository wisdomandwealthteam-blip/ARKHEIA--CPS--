"""Production consumer boundaries with real local signatures, zero live calls."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import stripe
from fastapi.testclient import TestClient

from cps_backend.config import settings
from cps_backend.main import app
from cps_backend.schemas.clearcheck import ClearCheckPreviewRequest
from cps_backend.services import billing_store, clearcheck_store as store, consumer_owner, durable_json, stripe_service
from tests.payment_helpers import new_owner, fake_checkout, bind_purchase, paid_session, paid_trial, reset_http_admission

SECRET = "whsec_local_owned_boundary_only"
BASE = "/api/clearcheck"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    values = dict(clearcheck_store_path=str(tmp_path / "checks.json"),
        billing_store_path=str(tmp_path / "subscriptions.json"), stripe_secret_key="sk_test_local_owned_only",
        stripe_webhook_secret=SECRET, public_base_url="https://ericscott.ai", environment="development",
        clearcheck_price_cents=999, rate_limit_enabled=False, allow_stripe_test_mode=False)
    old = {k: getattr(settings, k) for k in values}
    for k, v in values.items():
        object.__setattr__(settings, k, v)
    consumer_owner._PEERS.clear()
    consumer_owner._WINDOW[:] = [0.0, 0]
    reset_http_admission()
    monkeypatch.delenv("STRIPE_TRIAL_SETUP_PRICE_ID", raising=False)
    monkeypatch.delenv("STRIPE_MONTHLY_PRICE_ID", raising=False)
    monkeypatch.delenv("STRIPE_PRICE_ID", raising=False)
    # Every provider API is replaced with a local fixture; any missing mock
    # fails the test instead of making a payment or retrieving live records.
    monkeypatch.setattr(stripe.checkout.Session, "create", fake_checkout)
    monkeypatch.setattr(stripe.billing_portal.Session, "create", lambda **kw: type("Portal", (), {"url": "https://billing.stripe.com/p/local"})())
    monkeypatch.setattr(stripe.Price, "retrieve", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Unexpected price call")))
    yield
    consumer_owner._PEERS.clear()
    consumer_owner._WINDOW[:] = [0.0, 0]
    for k, v in old.items():
        object.__setattr__(settings, k, v)


@pytest.fixture
def client():
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def owner_headers(client):
    response = client.post(BASE + "/session", json={})
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["owner_token"]}


def owner_from(headers):
    return store.resolve_owner(headers["Authorization"][7:])


def preview_payload():
    return dict(consumer_name="Private Consumer", consumer_email="private@example.invalid", jurisdiction="US-CA",
        report_date="2025-06-01", ssn_last4="1234", accounts=[dict(account_number="SECRET-ACCOUNT-6789",
        creditor_name="Private Creditor", status="closed", date_opened="2020-01-01", reported_balance=50)])


def preview(client, headers):
    response = client.post(BASE + "/preview", headers=headers, json=preview_payload())
    assert response.status_code == 200, response.text
    return response.json()["check_id"]


def checkout(client, headers, check_id=None, plan="single_report"):
    body = {"plan": plan}
    if check_id is not None:
        body["check_id"] = check_id
    response = client.post(BASE + "/checkout", headers=headers, json=body)
    assert response.status_code == 200, response.text
    data = json.loads(Path(settings.clearcheck_store_path).read_text())
    return max(data["purchases"].values(), key=lambda p: p["created_at"])


def webhook(client, purchase, *, session_updates=None, event_type="checkout.session.completed", event_id="evt_owned_local", event_live=False, created=None):
    session = paid_session(purchase)
    session.update(session_updates or {})
    event = dict(id=event_id, object="event", type=event_type, livemode=event_live,
        created=int(time.time()) if created is None else created, data={"object": session})
    payload = json.dumps(event).encode()
    stamp = int(time.time())
    signature = hmac.new(SECRET.encode(), str(stamp).encode() + b"." + payload, hashlib.sha256).hexdigest()
    return client.post("/api/stripe/webhook", content=payload,
        headers={"Stripe-Signature": f"t={stamp},v1={signature}"})


def test_bootstrap_high_entropy_hash_only_and_restart(client):
    h1, h2 = owner_headers(client), owner_headers(client)
    token1, token2 = h1["Authorization"][7:], h2["Authorization"][7:]
    assert token1 != token2 and len(token1) == 46
    assert store.TOKEN_PATTERN.fullmatch(token1)
    text = Path(settings.clearcheck_store_path).read_text()
    assert token1 not in text and token2 not in text
    data = json.loads(text)
    assert hashlib.sha256(token1.encode()).hexdigest() in data["owners"]
    assert (Path(settings.clearcheck_store_path).stat().st_mode & 0o777) == 0o600
    owner = owner_from(h1)
    env = {**os.environ, "CPS_CLEARCHECK_STORE_PATH": settings.clearcheck_store_path}
    result = subprocess.run([sys.executable, "-c", "import json,sys; from cps_backend.services import clearcheck_store as s; a=json.load(sys.stdin); assert s.resolve_owner(a['token']) == a['owner']"],
        input=json.dumps({"token": token1, "owner": owner}), text=True, capture_output=True, env=env)
    assert result.returncode == 0


@pytest.mark.parametrize("method,path,body", [
    ("post", "/preview", preview_payload()), ("get", "/report/chk_known", None),
    ("post", "/checkout", {"check_id": "chk_known"}), ("get", "/trial/status", None),
    ("post", "/trial/exchange", {"session_id": "cs_test_0123456789abcdef0123456789"}),
    ("post", "/trial/portal", {}), ("get", "/orders", None),
])
@pytest.mark.parametrize("authorization", [None, "Bearer oc_" + "A" * 43, "Bearer cs_test_0123456789abcdef0123456789", "Basic private-marker", "Bearer " + "x" * 200])
def test_every_consumer_route_requires_valid_server_owner(client, method, path, body, authorization, caplog):
    headers = {"Authorization": authorization} if authorization else {}
    response = getattr(client, method)(BASE + path, json=body, headers=headers) if method == "post" else client.get(BASE + path, headers=headers)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    assert "private-marker" not in response.text + caplog.text


def test_same_content_dedupe_is_owner_scoped_and_random(client):
    a, b = owner_headers(client), owner_headers(client)
    ca = preview(client, a)
    assert preview(client, a) == ca
    cb = preview(client, b)
    assert cb != ca
    assert len(ca) == 36 and ca.startswith("chk_")
    data = json.loads(Path(settings.clearcheck_store_path).read_text())
    assert data["checks"][ca]["content_digest"] == data["checks"][cb]["content_digest"]
    assert data["checks"][ca]["owner_id"] != data["checks"][cb]["owner_id"]
    assert "SECRET-ACCOUNT-6789" not in json.dumps(data)
    assert client.get(BASE + "/report/" + ca, headers=b).status_code == 404
    assert client.post(BASE + "/checkout", headers=b, json={"check_id": ca}).status_code == 404
    assert client.post(BASE + "/checkout", headers=b, json={"plan": "trial_7d", "check_id": ca}).status_code == 404
    assert client.get(BASE + "/report/" + ca, headers=a).status_code == 402


def test_paid_purchase_orders_and_restart_are_owner_bound(client):
    a, b = owner_headers(client), owner_headers(client)
    check = preview(client, a)
    p = checkout(client, a, check)
    pending = client.get(BASE + "/orders", headers=a).json()["orders"]
    assert pending[0]["status"] == "pending"
    assert client.get(BASE + "/orders", headers=b).json() == {"orders": []}
    assert webhook(client, p).status_code == 200
    assert client.get(BASE + "/report/" + check, headers=a).status_code == 200
    assert client.get(BASE + "/report/" + check, headers=b).status_code == 404
    orders = client.get(BASE + "/orders", headers=a)
    assert orders.headers["cache-control"] == "no-store"
    assert set(orders.json()["orders"][0]) == {"order_id", "check_id", "plan", "status", "amount_cents", "currency", "created_at"}
    assert orders.json()["orders"][0]["status"] == "paid"
    assert p["session_id"] not in orders.text and "cus_" not in orders.text and "owner_ref" not in orders.text
    env = {**os.environ, "CPS_CLEARCHECK_STORE_PATH": settings.clearcheck_store_path}
    script = "import json,sys; from cps_backend.services import clearcheck_store as s; a=json.load(sys.stdin); o=s.resolve_owner(a['token']); assert s.get_check(a['check'],o)['unlocked']; assert s.list_orders(o)[0]['status']=='paid'; assert s.was_event_processed('evt_owned_local')"
    result = subprocess.run([sys.executable, "-c", script], input=json.dumps({"token": a["Authorization"][7:], "check": check}), text=True, capture_output=True, env=env)
    assert result.returncode == 0
    before = Path(settings.clearcheck_store_path).read_bytes()
    assert webhook(client, p).status_code == 200
    assert Path(settings.clearcheck_store_path).read_bytes() == before


def test_stale_owned_unlock_cannot_grant_access_and_real_payment_repairs_it(client):
    headers = owner_headers(client)
    check = preview(client, headers)
    path = Path(settings.clearcheck_store_path)
    data = json.loads(path.read_text())
    data["checks"][check].update(unlocked=True, unlock_event_id="evt_stale")
    path.write_text(json.dumps(data))

    assert client.get(BASE + "/report/" + check, headers=headers).status_code == 402
    response = client.post(BASE + "/preview", headers=headers, json=preview_payload())
    assert response.json()["unlock_required"] is True
    purchase = checkout(client, headers, check)
    assert webhook(client, purchase).status_code == 200
    assert client.get(BASE + "/report/" + check, headers=headers).status_code == 200


def test_paid_order_without_matching_processed_event_cannot_unlock(client):
    headers = owner_headers(client)
    check = preview(client, headers)
    purchase = checkout(client, headers, check)
    assert webhook(client, purchase).status_code == 200
    path = Path(settings.clearcheck_store_path)
    data = json.loads(path.read_text())
    del data["processed_events"]["evt_owned_local"]
    path.write_text(json.dumps(data))
    assert client.get(BASE + "/report/" + check, headers=headers).status_code == 402


@pytest.mark.parametrize("damage", ["event", "expiry"])
def test_stale_trial_cannot_grant_report_access(client, damage):
    headers = owner_headers(client)
    check = preview(client, headers)
    purchase = checkout(client, headers, plan="trial_7d")
    assert webhook(client, purchase).status_code == 200
    assert client.get(BASE + "/report/" + check, headers=headers).status_code == 200
    path = Path(settings.clearcheck_store_path)
    data = json.loads(path.read_text())
    if damage == "event":
        del data["processed_events"]["evt_owned_local"]
    else:
        data["trials"][purchase["session_id"]]["trial_expires_at"] += 86400
    path.write_text(json.dumps(data))
    assert client.get(BASE + "/report/" + check, headers=headers).status_code == 402
    assert client.get(BASE + "/trial/status", headers=headers).json()["trial_active"] is False


def test_revocation_overrides_stale_active_trial_without_hiding_portal(client):
    headers = owner_headers(client)
    owner = owner_from(headers)
    check = preview(client, headers)
    purchase = paid_trial(owner)
    path = Path(settings.clearcheck_store_path)
    data = json.loads(path.read_text())
    data["revoked_subscriptions"]["sub_localTest"] = True
    path.write_text(json.dumps(data))
    assert client.get(BASE + "/report/" + check, headers=headers).status_code == 402
    assert client.get(BASE + "/trial/status", headers=headers).json()["trial_active"] is False
    assert client.post(BASE + "/trial/portal", headers=headers, json={}).status_code == 200
    assert store.get_owned_trial(purchase["session_id"], owner)["status"] == "canceled"


@pytest.mark.parametrize("updates", [
    {"amount_total": 1}, {"amount_total": True}, {"amount_total": 999.0}, {"amount_total": None},
    {"currency": "eur"}, {"currency": "USD"}, {"currency": None},
    {"mode": "subscription"}, {"mode": "setup"}, {"livemode": True}, {"livemode": 0}, {"livemode": None},
    {"payment_status": "unpaid"}, {"payment_status": "no_payment_required"},
    {"client_reference_id": "chk_other"}, {"client_reference_id": None},
    {"metadata": {}}, {"metadata": {"purpose": "clearcheck_unlock", "check_id": "chk_other"}},
])
def test_signed_wrong_purchase_fields_never_grant_or_consume_event(client, updates):
    a = owner_headers(client)
    check = preview(client, a)
    p = checkout(client, a, check)
    before = Path(settings.clearcheck_store_path).read_bytes()
    assert webhook(client, p, session_updates=updates).status_code == 200
    assert Path(settings.clearcheck_store_path).read_bytes() == before
    assert not store.was_event_processed("evt_owned_local")
    assert client.get(BASE + "/report/" + check, headers=a).status_code == 402


@pytest.mark.parametrize("field", ["owner_ref", "order_id", "check_id", "plan", "purpose"])
def test_exact_metadata_owner_order_plan_and_reference_agreement(client, field):
    a, b = owner_headers(client), owner_headers(client)
    check = preview(client, a)
    p = checkout(client, a, check)
    metadata = dict(p["metadata"])
    metadata[field] = owner_from(b) if field == "owner_ref" else "wrong"
    assert webhook(client, p, session_updates={"metadata": metadata}).status_code == 200
    assert not store.get_check(check, owner_from(a))["unlocked"]
    assert not store.was_event_processed("evt_owned_local")


@pytest.mark.parametrize("event_live", [True, None, 0, "false"])
def test_signed_event_environment_must_match_purchase(client, event_live):
    h = owner_headers(client)
    check = preview(client, h)
    p = checkout(client, h, check)
    assert webhook(client, p, event_live=event_live).status_code == 200
    assert not store.get_check(check, owner_from(h))["unlocked"]


def test_unknown_actual_session_is_retryable_never_legacy_fulfilled(client):
    h = owner_headers(client)
    check = preview(client, h)
    p = checkout(client, h, check)
    assert webhook(client, p, session_updates={"id": "cs_test_unknown0123456789abcdef012345"}).status_code == 503
    assert not store.was_event_processed("evt_owned_local")
    assert not store.get_check(check, owner_from(h))["unlocked"]


def test_expected_price_is_frozen_not_current_configuration(client):
    h = owner_headers(client)
    check = preview(client, h)
    p = checkout(client, h, check)
    object.__setattr__(settings, "clearcheck_price_cents", 1234)
    assert webhook(client, p, session_updates={"amount_total": 1234}).status_code == 200
    assert client.get(BASE + "/report/" + check, headers=h).status_code == 402
    assert webhook(client, p).status_code == 200
    assert client.get(BASE + "/report/" + check, headers=h).status_code == 200


def test_unpaid_then_async_paid_and_multiple_events_fulfill_once(client):
    h = owner_headers(client)
    check = preview(client, h)
    p = checkout(client, h, check)
    assert webhook(client, p, session_updates={"payment_status": "unpaid"}).status_code == 200
    assert not store.was_event_processed("evt_owned_local")
    assert webhook(client, p, event_type="checkout.session.async_payment_succeeded", event_id="evt_async_local").status_code == 200
    first = store.get_check(check)
    assert webhook(client, p).status_code == 200
    assert store.get_check(check) == first
    assert len(store.list_orders(owner_from(h))) == 1
    assert store.was_event_processed("evt_async_local") and store.was_event_processed("evt_owned_local")


def test_trial_requires_own_created_session_exchange_and_owned_portal(client):
    a, b = owner_headers(client), owner_headers(client)
    check = preview(client, a)
    p = checkout(client, a, plan="trial_7d")
    exchange = {"session_id": p["session_id"]}
    assert client.post(BASE + "/trial/exchange", json=exchange, headers=a).json()["trial_active"] is False
    assert client.post(BASE + "/trial/exchange", json=exchange, headers=b).status_code == 404
    assert webhook(client, p).status_code == 200
    assert client.post(BASE + "/trial/exchange", json=exchange, headers=a).json()["trial_active"] is True
    assert client.get(BASE + "/trial/status", headers=a).json()["trial_active"] is True
    assert client.get(BASE + "/trial/status", headers=b).json()["trial_active"] is False
    assert client.get(BASE + "/trial/status", params=exchange).status_code == 401
    assert client.get(BASE + "/report/" + check, headers=a).status_code == 200
    assert client.get(BASE + "/report/" + check, params=exchange, headers=b).status_code == 404
    assert client.post(BASE + "/trial/portal", json={}, headers=a).status_code == 409
    assert client.post(BASE + "/trial/portal", json={}, headers=b).status_code == 404
    assert client.post(BASE + "/trial/portal", json=exchange, headers=a).status_code == 422
    assert not store.get_check(check)["unlocked"]


@pytest.mark.parametrize("updates", [{"amount_total": 1}, {"currency": "eur"}, {"customer": None}, {"subscription": "sub_arbitrary"}, {"livemode": True}])
def test_trial_strict_paid_boundary(client, updates):
    h = owner_headers(client)
    p = checkout(client, h, plan="trial_7d")
    assert webhook(client, p, session_updates=updates).status_code == 200
    assert client.get(BASE + "/trial/status", headers=h).json()["trial_active"] is False
    assert not store.was_event_processed("evt_owned_local")


@pytest.mark.parametrize("created", [0, -1, "123", True, 999999999999])
def test_trial_requires_bounded_signed_completion_time(client, created):
    h = owner_headers(client)
    p = checkout(client, h, plan="trial_7d")
    assert webhook(client, p, created=created).status_code == 200
    assert client.get(BASE + "/trial/status", headers=h).json()["trial_active"] is False


def test_trial_replay_cannot_extend_or_revive_cancellation(client):
    h = owner_headers(client)
    owner = owner_from(h)
    p = bind_purchase(owner, trial=True, mode="subscription")
    store.revoke_trial_subscription("sub_localTest")
    old = int(time.time()) - 3600
    assert webhook(client, p, created=old).status_code == 200
    row = store.get_owned_trial(p["session_id"], owner)
    assert row["status"] == "canceled" and row["trial_expires_at"] == old + 604800
    assert webhook(client, p, event_id="evt_replay_later", created=int(time.time())).status_code == 200
    assert store.get_owned_trial(p["session_id"], owner) == row
    assert client.get(BASE + "/trial/status", headers=h).json()["trial_active"] is False


def test_recurring_portal_selects_only_signed_owned_customer(client, monkeypatch):
    a, b = owner_headers(client), owner_headers(client)
    paid_trial(owner_from(a))
    captured = []
    monkeypatch.setattr(stripe.billing_portal.Session, "create", lambda **kw: captured.append(kw) or type("Portal", (), {"url": "https://billing.stripe.com/p/local"})())
    assert client.post(BASE + "/trial/portal", json={}, headers=b).status_code == 404
    assert captured == []
    response = client.post(BASE + "/trial/portal", json={}, headers=a)
    assert response.status_code == 200
    assert response.json()["portal_url"] == response.json()["url"]
    assert captured[0]["customer"] == "cus_localTest"
    assert "cus_localTest" not in response.text


def test_legacy_migration_preserves_paid_rows_and_trials_but_cannot_claim(client):
    legacy = {"checks": {"chk_legacy": {"check_id": "chk_legacy", "unlocked": True, "findings": []}},
        "processed_events": {"evt_legacy": "2025-01-01"}, "unknown_metadata": {"retain": True}}
    Path(settings.clearcheck_store_path).write_text(json.dumps(legacy))
    billing_store.record_paid_trial("cs_test_legacy0123456789abcdef012345", "cus_legacy", "sub_legacy", int(time.time()) + 604800)
    h = owner_headers(client)
    assert client.get(BASE + "/report/chk_legacy", headers=h).status_code == 404
    assert client.post(BASE + "/checkout", json={"check_id": "chk_legacy"}, headers=h).status_code == 404
    assert client.post(BASE + "/trial/exchange", json={"session_id": "cs_test_legacy0123456789abcdef012345"}, headers=h).status_code == 404
    assert client.get(BASE + "/trial/status", headers=h).json()["trial_active"] is False
    data = json.loads(Path(settings.clearcheck_store_path).read_text())
    assert data["checks"]["chk_legacy"] == legacy["checks"]["chk_legacy"]
    assert data["processed_events"] == legacy["processed_events"]
    assert data["unknown_metadata"] == legacy["unknown_metadata"]
    assert billing_store.get_trial("cs_test_legacy0123456789abcdef012345").is_active()


@pytest.mark.parametrize("field", ["reported_balance", "reported_past_due", "credit_limit"])
@pytest.mark.parametrize("amount", [float("nan"), float("inf"), float("-inf"), 1_000_000_001, -1])
def test_monetary_values_are_finite_bounded(field, amount):
    payload = preview_payload()
    payload["accounts"][0][field] = amount
    with pytest.raises(ValueError):
        ClearCheckPreviewRequest.model_validate(payload)


@pytest.mark.parametrize("jurisdiction", ["US\nprivate", "US\x00", " us", "US/private", "<script>", "A" * 100, "US-TOOLONG", "US-CA\r\n"])
def test_jurisdiction_grammar_rejects_untrusted_text(client, jurisdiction, caplog):
    h = owner_headers(client)
    payload = preview_payload()
    payload["jurisdiction"] = jurisdiction
    response = client.post(BASE + "/preview", headers=h, json=payload)
    assert response.status_code == 422
    assert "private" not in response.text + caplog.text


@pytest.mark.parametrize("field,value", [("consumer_email", "x" * 255), ("consumer_email", "not-an-email"), ("consumer_name", "x\nprivate-marker"), ("ssn_last4", "abcd")])
def test_bounded_identity_validation_is_redacted(client, field, value, caplog):
    h = owner_headers(client)
    payload = preview_payload()
    payload[field] = value
    response = client.post(BASE + "/preview", headers=h, json=payload)
    assert response.status_code == 422
    assert "private-marker" not in response.text + caplog.text


def test_unknown_jurisdiction_logs_only_unknown(client, caplog):
    h = owner_headers(client)
    payload = preview_payload()
    payload["jurisdiction"] = "zz-123"
    assert client.post(BASE + "/preview", headers=h, json=payload).status_code == 200
    assert "jurisdiction=UNKNOWN" in caplog.text
    assert "ZZ-123" not in caplog.text


def test_trial_schema_is_optional_check_and_no_query_capability():
    schema = app.openapi()
    request = schema["components"]["schemas"]["ClearCheckCheckoutRequest"]
    assert "check_id" not in request.get("required", [])
    assert "single_report" in request["description"] and "trial_7d" in request["description"]
    for path in ("/trial/status", "/report/{check_id}"):
        operation = schema["paths"][BASE + path]["get"]
        assert not any(p["name"] == "session_id" for p in operation.get("parameters", []))
    assert BASE + "/trial/exchange" in schema["paths"]


def test_bootstrap_peer_quota_and_no_token_on_error(client):
    for _ in range(consumer_owner._MAX_PEER):
        assert client.post(BASE + "/session", json={}).status_code == 201
    before = Path(settings.clearcheck_store_path).read_bytes()
    response = client.post(BASE + "/session", json={})
    assert response.status_code == 429
    assert "owner_token" not in response.text
    assert Path(settings.clearcheck_store_path).read_bytes() == before


def test_bootstrap_map_bound_global_quota_and_nonqueued_slots(client, monkeypatch):
    monkeypatch.setattr(consumer_owner, "_MAX_PEERS", 2)
    for host in ("192.0.2.1", "192.0.2.2"):
        with TestClient(app, client=(host, 1)) as c:
            assert c.post(BASE + "/session", json={}).status_code == 201
    with TestClient(app, client=("192.0.2.3", 1)) as c:
        assert c.post(BASE + "/session", json={}).status_code == 429
    assert len(consumer_owner._PEERS) == 2
    consumer_owner._PEERS.clear()
    consumer_owner._WINDOW[:] = [time.monotonic(), consumer_owner._MAX_GLOBAL]
    assert client.post(BASE + "/session", json={}).status_code == 429
    consumer_owner._WINDOW[:] = [0.0, 0]
    acquired = [consumer_owner._GATE.acquire(blocking=False) for _ in range(8)]
    assert all(acquired)
    try:
        assert client.post(BASE + "/session", json={}).status_code == 503
    finally:
        for _ in acquired:
            consumer_owner._GATE.release()


def test_concurrent_event_and_owner_scoped_dedupe_are_atomic():
    _, owner = new_owner()
    record = dict(jurisdiction="US", findings=[], findings_count=0, redacted_summary=[])
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(lambda _: store.save_owned_check(record, owner, "a" * 64), range(16)))
    assert len({r["check_id"] for r in rows}) == 1
    p = bind_purchase(owner, rows[0]["check_id"])
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _: store.fulfill_purchase(paid_session(p), "evt_concurrent", int(time.time()), False), range(16)))
    assert outcomes.count(store.UNLOCKED) == 1 and outcomes.count(store.DUPLICATE_EVENT) == 15
    assert store.list_orders(owner)[0]["status"] == "paid"
    assert store.get_check(rows[0]["check_id"], owner)["unlocked"]


def test_cross_process_dedupe_and_paid_commit_survive_restart():
    _, owner = new_owner()
    env = {**os.environ, "CPS_CLEARCHECK_STORE_PATH": settings.clearcheck_store_path}
    script = "import sys,json; from cps_backend.services import clearcheck_store as s; o=json.load(sys.stdin)['owner']; s.save_owned_check({'findings':[], 'findings_count':0},o,'b'*64)"
    def worker(_):
        return subprocess.run([sys.executable, "-c", script], input=json.dumps({"owner": owner}), capture_output=True, text=True, env=env).returncode
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(worker, range(12))) == [0] * 12
    data = json.loads(Path(settings.clearcheck_store_path).read_text())
    assert len(data["checks"]) == 1
    check = next(iter(data["checks"]))
    p = bind_purchase(owner, check)
    paidscript = "import sys,json,time; from cps_backend.services import clearcheck_store as s; a=json.load(sys.stdin); assert s.fulfill_purchase(a,'evt_process',int(time.time()),False) in (s.UNLOCKED,s.DUPLICATE_EVENT)"
    def paid_worker(_):
        return subprocess.run([sys.executable, "-c", paidscript], input=json.dumps(paid_session(p)), capture_output=True, text=True, env=env).returncode
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(paid_worker, range(12))) == [0] * 12
    assert store.was_event_processed("evt_process") and store.get_check(check, owner)["unlocked"]
    assert len(store.list_orders(owner)) == 1


@pytest.mark.parametrize("updates", [
    {"id": None}, {"id": "cs_test_short"}, {"id": "cs_live_0123456789abcdef0123456789"},
    {"livemode": True}, {"livemode": None}, {"livemode": 0}, {"amount_total": 1},
    {"currency": "eur"}, {"mode": "setup"}, {"metadata": {}}, {"client_reference_id": "chk_other"},
])
def test_created_checkout_must_be_actual_expected_session_before_url_return(client, monkeypatch, updates):
    h = owner_headers(client)
    check = preview(client, h)
    monkeypatch.setattr(stripe.checkout.Session, "create", lambda **kw: {**fake_checkout(**kw), **updates})
    response = client.post(BASE + "/checkout", headers=h, json={"check_id": check})
    assert response.status_code == 502
    assert "checkout_url" not in response.text
    assert store.list_orders(owner_from(h)) == []


@pytest.mark.parametrize("key", ["unknown-key", "rk_test_not_enabled", "sk_test_local_only"])
def test_production_checkout_requires_live_classification_and_approved_origin(client, monkeypatch, key):
    h = owner_headers(client)
    check = preview(client, h)
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "stripe_secret_key", key)
    called = []
    monkeypatch.setattr(stripe.checkout.Session, "create", lambda **kw: called.append(kw) or fake_checkout(**kw))
    response = client.post(BASE + "/checkout", headers=h, json={"check_id": check})
    assert response.status_code == 503 and called == []


@pytest.mark.parametrize("prefix", ["sk_test_", "rk_test_"])
@pytest.mark.parametrize("plan", ["single_report", "trial_7d"])
def test_explicit_sandbox_opt_in_creates_and_fulfills_test_purchase_in_production(client, prefix, plan):
    h = owner_headers(client)
    check = preview(client, h)
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "stripe_secret_key", prefix + "local_fixture")
    object.__setattr__(settings, "allow_stripe_test_mode", True)
    p = checkout(client, h, check, plan)
    assert p["livemode"] is False and p["mode"] == "payment"
    assert webhook(client, p, event_live=True).status_code == 200
    assert not store.was_event_processed("evt_owned_local")
    assert webhook(client, p).status_code == 200
    if plan == "single_report":
        assert store.get_check(check, owner_from(h))["unlocked"]
    else:
        assert client.get(BASE + "/trial/status", headers=h).json()["trial_active"]


def test_sandbox_price_is_used_and_purchase_amount_is_frozen(client, monkeypatch):
    h = owner_headers(client)
    check = preview(client, h)
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "allow_stripe_test_mode", True)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_sandbox_report")
    monkeypatch.setattr(stripe.Price, "retrieve", lambda price_id: {
        "active": True, "currency": "usd", "livemode": False,
        "unit_amount": 1250, "recurring": None,
    } if price_id == "price_sandbox_report" else pytest.fail("unexpected price"))
    calls = []
    def create(**kw):
        calls.append(kw)
        return {**fake_checkout(**kw), "amount_total": 1250}
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    p = checkout(client, h, check)
    assert calls[0]["line_items"] == [{"price": "price_sandbox_report", "quantity": 1}]
    assert p["amount_cents"] == 1250 and p["livemode"] is False
    assert webhook(client, p).status_code == 200
    assert store.get_check(check, owner_from(h))["unlocked"]


def test_trial_does_not_use_single_report_price(client, monkeypatch):
    h = owner_headers(client)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_sandbox_report")
    p = checkout(client, h, plan="trial_7d")
    assert p["amount_cents"] == 100 and p["mode"] == "payment"


def test_invalid_report_price_id_fails_before_provider_call(client, monkeypatch):
    h = owner_headers(client)
    check = preview(client, h)
    monkeypatch.setenv("STRIPE_PRICE_ID", "not_a_price")
    response = client.post(BASE + "/checkout", headers=h, json={"check_id": check})
    assert response.status_code == 503 and response.json()["error"] == "checkout_config_invalid"
    assert store.list_orders(owner_from(h)) == []


def test_report_price_session_total_must_match_retrieved_price(client, monkeypatch):
    h = owner_headers(client)
    check = preview(client, h)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_sandbox_report")
    monkeypatch.setattr(stripe.Price, "retrieve", lambda _: {
        "active": True, "currency": "usd", "livemode": False,
        "unit_amount": 1250, "recurring": None,
    })
    response = client.post(BASE + "/checkout", headers=h, json={"check_id": check})
    assert response.status_code == 502 and response.json()["error"] == "stripe_invalid_session"
    assert store.list_orders(owner_from(h)) == []


@pytest.mark.parametrize("update", [
    {"active": False}, {"currency": "eur"}, {"livemode": True}, {"livemode": None},
    {"unit_amount": 0}, {"unit_amount": True}, {"unit_amount": None},
    {"unit_amount": 100000000}, {"recurring": {"interval": "month"}},
])
def test_invalid_report_price_fails_closed(client, monkeypatch, update):
    h = owner_headers(client)
    check = preview(client, h)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_sandbox_report")
    monkeypatch.setattr(stripe.Price, "retrieve", lambda _: {
        "active": True, "currency": "usd", "livemode": False,
        "unit_amount": 999, "recurring": None, **update,
    })
    called = []
    monkeypatch.setattr(stripe.checkout.Session, "create", lambda **kw: called.append(kw))
    response = client.post(BASE + "/checkout", headers=h, json={"check_id": check})
    assert response.status_code == 503 and response.json()["error"] == "checkout_config_invalid"
    assert called == [] and store.list_orders(owner_from(h)) == []


def test_price_id_cannot_be_used_as_secret_key_even_with_sandbox_opt_in(client, monkeypatch, caplog):
    h = owner_headers(client)
    check = preview(client, h)
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "allow_stripe_test_mode", True)
    object.__setattr__(settings, "stripe_secret_key", "price_not_a_secret")
    response = client.post(BASE + "/checkout", headers=h, json={"check_id": check})
    assert response.status_code == 503 and response.json()["error"] == "checkout_config_invalid"
    assert "consumer billing key classification unrecognized" in caplog.text
    assert "price_not_a_secret" not in caplog.text + response.text


@pytest.mark.parametrize("base", [None, "http://ericscott.ai", "https://evil.example", "https://ericscott.ai:443", "https://ericscott.ai/path"])
def test_production_return_never_falls_back_to_request_host(base):
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "public_base_url", base)
    with pytest.raises(stripe_service.StripeCheckoutConfigurationError):
        stripe_service._public_return_base_url("https://evil.example")


@pytest.mark.parametrize("prefix", ["sk_live_", "rk_live_"])
def test_production_live_fixture_purchase_remains_strictly_live(client, monkeypatch, prefix):
    h = owner_headers(client)
    check = preview(client, h)
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "stripe_secret_key", prefix + "local_fixture_never_network")
    def create(**kw):
        row = fake_checkout(**kw)
        row["id"] = row["id"].replace("cs_test_", "cs_live_")
        row["livemode"] = True
        return row
    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    p = checkout(client, h, check)
    assert p["livemode"] is True
    assert webhook(client, p, event_live=False).status_code == 200
    assert not store.get_check(check)["unlocked"]
    assert webhook(client, p, event_live=True).status_code == 200
    assert store.get_check(check)["unlocked"]


@pytest.mark.parametrize("price_update", [
    {"active": False}, {"currency": "eur"}, {"livemode": True}, {"unit_amount": 1},
    {"unit_amount": True}, {"unit_amount": None}, {"recurring": {"interval": "month"}},
])
def test_recurring_trial_setup_price_contract_is_validated_before_checkout(client, monkeypatch, price_update):
    h = owner_headers(client)
    monkeypatch.setenv("STRIPE_TRIAL_SETUP_PRICE_ID", "price_setup_local")
    monkeypatch.setenv("STRIPE_MONTHLY_PRICE_ID", "price_monthly_local")
    called = []
    def retrieve(price):
        return {"active": True, "currency": "usd", "livemode": False, "unit_amount": 100, "recurring": None, **price_update}
    monkeypatch.setattr(stripe.Price, "retrieve", retrieve)
    monkeypatch.setattr(stripe.checkout.Session, "create", lambda **kw: called.append(kw))
    response = client.post(BASE + "/checkout", headers=h, json={"plan": "trial_7d"})
    assert response.status_code == 503 and called == []
    assert store.list_orders(owner_from(h)) == []


@pytest.mark.parametrize("which", ["STRIPE_TRIAL_SETUP_PRICE_ID", "STRIPE_MONTHLY_PRICE_ID"])
def test_partial_recurring_configuration_fails_closed(client, monkeypatch, which):
    h = owner_headers(client)
    monkeypatch.setenv(which, "price_local")
    response = client.post(BASE + "/checkout", headers=h, json={"plan": "trial_7d"})
    assert response.status_code == 503
    assert store.list_orders(owner_from(h)) == []


def test_expired_trial_does_not_unlock_but_recurring_portal_is_available(client):
    h = owner_headers(client)
    owner = owner_from(h)
    check = preview(client, h)
    p = bind_purchase(owner, trial=True, mode="subscription")
    assert webhook(client, p, created=int(time.time()) - 604801).status_code == 200
    assert client.get(BASE + "/trial/status", headers=h).json()["trial_active"] is False
    assert client.get(BASE + "/report/" + check, headers=h).status_code == 402
    assert client.post(BASE + "/trial/portal", json={}, headers=h).status_code == 200


def test_owner_record_mismatch_never_grants_even_with_exact_payment(client):
    a, b = owner_headers(client), owner_headers(client)
    check = preview(client, a)
    p = checkout(client, a, check)
    path = Path(settings.clearcheck_store_path)
    data = json.loads(path.read_text())
    data["checks"][check]["owner_id"] = owner_from(b)
    path.write_text(json.dumps(data))
    assert webhook(client, p).status_code == 200
    assert not store.get_check(check)["unlocked"]
    assert not store.was_event_processed("evt_owned_local")


def test_capabilities_customer_sessions_and_provider_errors_never_logged(client, monkeypatch, caplog):
    h = owner_headers(client)
    check = preview(client, h)
    p = checkout(client, h, check)
    assert webhook(client, p).status_code == 200
    assert h["Authorization"][7:] not in caplog.text
    assert p["session_id"] not in caplog.text
    assert "cus_localTest" not in caplog.text
    marker = "PRIVATE-PROVIDER-CUSTOMER-SESSION-MARKER"
    monkeypatch.setattr(stripe.billing_portal.Session, "create", lambda **kw: (_ for _ in ()).throw(stripe.APIConnectionError(marker)))
    # A separate paid recurring trial ensures this actually exercises the SDK.
    token, owner = new_owner()
    paid_trial(owner)
    response = client.post(BASE + "/trial/portal", headers={"Authorization": "Bearer " + token}, json={})
    assert response.status_code == 502
    assert marker not in response.text + caplog.text
    assert token not in response.text + caplog.text


@pytest.mark.parametrize("field", ["reported_balance", "reported_past_due", "credit_limit"])
@pytest.mark.parametrize("amount", [True, False, "100", "NaN"])
def test_monetary_booleans_and_strings_are_not_numbers(field, amount):
    payload = preview_payload()
    payload["accounts"][0][field] = amount
    with pytest.raises(ValueError):
        ClearCheckPreviewRequest.model_validate(payload)
