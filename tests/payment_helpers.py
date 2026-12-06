"""Local fixtures only: no Stripe network or weakening of production predicates."""
from __future__ import annotations

import hashlib
import time

from cps_backend.services import clearcheck_store as store

SESSION_ID = "cs_test_0123456789abcdef0123456789abcdef"


def reset_http_admission():
    """Independent tests get fresh quotas; predicates and ingress stay enabled."""
    from cps_backend.main import fastapi_app
    stack = fastapi_app.middleware_stack
    while stack is not None:
        if type(stack).__name__ == "_BoundedBodies":
            admission = stack.admission
            with admission.lock:
                admission.tokens = admission.capacity * 1_000_000_000
                admission.updated = admission.clock()
        stack = getattr(stack, "app", None)


def new_owner():
    reset_http_admission()
    token = store.create_owner()
    owner = store.resolve_owner(token)
    return token, owner


def purchase_metadata(owner, check_id=None, *, trial=False, order_id="ord_local_test"):
    meta = ({"plan": "trial_7d", "product": "clearcheck_gate"} if trial else
            {"purpose": "clearcheck_unlock", "plan": "single_report"})
    meta.update(order_id=order_id, owner_ref=owner)
    if check_id is not None:
        meta["check_id"] = check_id
    return meta


def bind_purchase(owner, check_id=None, *, session_id=SESSION_ID, trial=False, mode="payment",
                  amount=None, order_id="ord_local_test", metadata=None):
    if store.get_purchase(session_id, owner):
        return store.get_purchase(session_id, owner)
    meta = metadata or purchase_metadata(owner, check_id, trial=trial, order_id=order_id)
    store.record_purchase(session_id, owner_id=owner, order_id=order_id,
        plan="trial_7d" if trial else "single_report", check_id=check_id,
        amount_cents=amount if amount is not None else (100 if trial else 999), currency="usd",
        mode=mode, livemode=False, metadata=meta,
        client_reference_id=order_id if trial else check_id)
    return store.get_purchase(session_id, owner)


def paid_session(purchase):
    return dict(id=purchase["session_id"], object="checkout.session", mode=purchase["mode"],
        payment_status="paid", amount_total=purchase["amount_cents"], currency=purchase["currency"],
        livemode=purchase["livemode"], metadata=purchase["metadata"], client_reference_id=purchase["client_reference_id"],
        customer="cus_localTest", subscription="sub_localTest" if purchase["mode"] == "subscription" else None)


def fake_checkout(**params):
    meta = params.get("metadata", {})
    amount = 100 if meta.get("plan") == "trial_7d" else 999
    if "price_data" in params["line_items"][0]:
        amount = params["line_items"][0]["price_data"]["unit_amount"]
    unique = hashlib.sha256(repr(params).encode()).hexdigest()[:24]
    return dict(id="cs_test_" + unique, url="https://checkout.stripe.com/c/pay", mode=params["mode"],
        amount_total=amount, currency="usd", livemode=False, metadata=meta,
        client_reference_id=params.get("client_reference_id"))


def paid_trial(owner, *, session_id=SESSION_ID, recurring=True, check_id=None):
    identity = hashlib.sha256(session_id.encode()).hexdigest()[:24]
    p = bind_purchase(owner, check_id, session_id=session_id, trial=True,
                      mode="subscription" if recurring else "payment", order_id="ord_" + identity)
    assert store.fulfill_purchase(paid_session(p), "evt_" + identity, int(time.time()), False) == store.UNLOCKED
    return p
