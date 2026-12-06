"""Same-origin Stripe returns; all Stripe calls and persistent stores are isolated."""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import stripe
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from cps_backend.config import Settings, settings
from cps_backend.main import app
from cps_backend.services import billing_store, clearcheck_store, stripe_service
from tests.payment_helpers import new_owner, fake_checkout, paid_trial
from cps_backend.services.auth import ApiKeyContext, get_api_key_context
from cps_backend.services.tiers import Tier


RENDER_ORIGIN = "https://cps-10.onrender.com"
CHECK_ID = "chk_public_origin"
SESSION_ID = "cs_test_0123456789abcdef0123456789abcdef"
HELPERS = ("report", "trial", "tenant", "portal", "trial_portal")
ROUTES = (
    ("/api/clearcheck/checkout", {"check_id": CHECK_ID}),
    ("/api/clearcheck/checkout", {"plan": "trial_7d"}),
    ("/api/clearcheck/trial/portal", {}),
    ("/billing/create-checkout-session", {"tier": "pro"}),
    ("/billing/create-portal-session", {}),
)


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    overrides = {
        "public_base_url": None,
        "render_external_url": None,
        # A legacy origin must never affect any of these helpers/routes.
        "frontend_base_url": "https://legacy-frontend.netlify.app",
        "stripe_secret_key": "sk_test_local_only",
        "stripe_price_id_pro": "price_test_pro",
        "stripe_price_id_enterprise": "price_test_enterprise",
        "clearcheck_price_cents": 999,
        "clearcheck_store_path": str(tmp_path / "checks.json"),
        "billing_store_path": str(tmp_path / "billing.json"),
        "rate_limit_enabled": False,
    }
    originals = {name: getattr(settings, name) for name in overrides}
    for name, value in overrides.items():
        object.__setattr__(settings, name, value)
    monkeypatch.delenv("STRIPE_TRIAL_SETUP_PRICE_ID", raising=False)
    monkeypatch.delenv("STRIPE_MONTHLY_PRICE_ID", raising=False)
    monkeypatch.setitem(
        app.dependency_overrides, get_api_key_context,
        lambda: ApiKeyContext(key="local-only", tier=Tier.PRO, tenant_id="tenant-local"),
    )
    try:
        global OWNER, OWNER_TOKEN
        OWNER_TOKEN, OWNER = new_owner()
        clearcheck_store.save_check({"check_id": CHECK_ID, "owner_id": OWNER, "findings": []})
        paid_trial(OWNER)
        billing_store.upsert_subscription(billing_store.SubscriptionRecord(
            tenant_id="tenant-local", stripe_customer_id="cus_tenant_local",
            stripe_subscription_id="sub_tenant_local", tier="pro", status="active",
            current_period_end=None, updated_at="",
        ))
        yield
    finally:
        for name, value in originals.items():
            object.__setattr__(settings, name, value)


@pytest.fixture(autouse=True)
def stripe_calls(monkeypatch):
    checkout = Mock(side_effect=fake_checkout)
    monkeypatch.setattr(stripe.Price, "retrieve", lambda price_id: dict(active=True,
        currency="usd", livemode=False, unit_amount=100 if "setup" in price_id else 1000,
        recurring=None if "setup" in price_id else {"interval": "month", "interval_count": 1}))
    portal = Mock(return_value=SimpleNamespace(url="https://billing.stripe.com/p/session"))
    monkeypatch.setattr(stripe.checkout.Session, "create", checkout)
    monkeypatch.setattr(stripe.billing_portal.Session, "create", portal)
    return checkout, portal


def invoke(helper, **kwargs):
    if helper == "report":
        return stripe_service.create_clearcheck_checkout_session(CHECK_ID, owner_id=OWNER, **kwargs)
    if helper == "trial":
        return stripe_service.create_clearcheck_trial_checkout_session(owner_id=OWNER, **kwargs)
    if helper == "tenant":
        return stripe_service.create_checkout_session("tenant-local", Tier.PRO, **kwargs)
    if helper == "portal":
        return stripe_service.create_portal_session("cus_tenant_local", **kwargs)
    return stripe_service.create_clearcheck_trial_portal_session(OWNER, **kwargs)


def return_urls(stripe_calls):
    checkout, portal = stripe_calls
    urls = []
    for call in checkout.call_args_list:
        urls.extend([call.kwargs["success_url"], call.kwargs["cancel_url"]])
    urls.extend(call.kwargs["return_url"] for call in portal.call_args_list)
    return urls


@pytest.mark.parametrize("helper", HELPERS)
def test_public_config_precedes_request_and_render(helper, stripe_calls):
    object.__setattr__(settings, "public_base_url", "https://clearcheck.example/app///")
    object.__setattr__(settings, "render_external_url", RENDER_ORIGIN)
    invoke(helper, request_base_url="https://user:private@invalid.example/?redirect=evil")
    urls = return_urls(stripe_calls)
    assert urls and all(url.startswith("https://clearcheck.example/app/?") for url in urls)


@pytest.mark.parametrize("helper", HELPERS)
def test_request_origin_precedes_render_without_legacy_frontend_dependency(helper, stripe_calls):
    object.__setattr__(settings, "render_external_url", "https://other-render.example")
    object.__setattr__(settings, "frontend_base_url", "not a valid URL")
    invoke(helper, request_base_url=RENDER_ORIGIN + "/")
    assert all(url.startswith(RENDER_ORIGIN + "/?") for url in return_urls(stripe_calls))


@pytest.mark.parametrize("helper", HELPERS)
@pytest.mark.parametrize("render_url,expected", [
    (RENDER_ORIGIN, RENDER_ORIGIN),
    (None, "http://localhost:8000"),
])
def test_nonrequest_calls_use_render_or_local_backend(helper, render_url, expected, stripe_calls):
    object.__setattr__(settings, "render_external_url", render_url)
    invoke(helper)
    assert all(url.startswith(expected + "/?") for url in return_urls(stripe_calls))


@pytest.mark.parametrize("helper", HELPERS)
@pytest.mark.parametrize("invalid", [
    "", " ", "https://example.com\n", "example.com", "//evil.example",
    "javascript:alert(1)", "ftp://example.com", "https:///missing-host",
    "https://user:private-secret@example.com", "https://@example.com",
    "https://example.com/?next=https://evil.example", "https://example.com/?",
    "https://example.com/#private-fragment", "https://example.com/#",
    "https://example.com\\@evil.example", "https://example.com/has space",
    "https://bad%2fhost.example", "https://bad_host.example", "https://-bad.example",
    "https://example.com:99999", "https://example.com:bad", "https://example.com:",
    "https://[::1", "https://[::1]evil.example", "https://[::1]:443:80",
])
def test_invalid_explicit_config_fails_closed_without_fallback_or_value_leak(
    helper, invalid, stripe_calls, caplog,
):
    object.__setattr__(settings, "public_base_url", invalid)
    object.__setattr__(settings, "render_external_url", RENDER_ORIGIN)
    with pytest.raises(stripe_service.StripeCheckoutConfigurationError) as error:
        invoke(helper, request_base_url=RENDER_ORIGIN + "/")
    assert str(error.value) == "Billing return URL is not configured correctly."
    assert "private-secret" not in str(error.value) + caplog.text
    for call in stripe_calls:
        call.assert_not_called()


@pytest.mark.parametrize("helper", HELPERS)
@pytest.mark.parametrize("source", ["request", "render"])
def test_invalid_fallback_origins_are_also_rejected(helper, source, stripe_calls):
    invalid = "https://user:private-secret@invalid.example/?next=evil"
    kwargs = {}
    if source == "request":
        kwargs["request_base_url"] = invalid
        object.__setattr__(settings, "render_external_url", RENDER_ORIGIN)
    else:
        object.__setattr__(settings, "render_external_url", invalid)
    with pytest.raises(stripe_service.StripeCheckoutConfigurationError):
        invoke(helper, **kwargs)
    for call in stripe_calls:
        call.assert_not_called()


@pytest.mark.parametrize("name,attribute", [
    ("PUBLIC_BASE_URL", "public_base_url"),
    ("RENDER_EXTERNAL_URL", "render_external_url"),
])
@pytest.mark.parametrize("value", [None, "", " ", RENDER_ORIGIN])
def test_environment_settings_preserve_missing_vs_invalid(monkeypatch, name, attribute, value):
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)
    assert getattr(Settings(), attribute) == value


@pytest.mark.parametrize("path,body", ROUTES)
def test_routes_use_request_origin_and_never_user_redirect_queries(path, body, stripe_calls):
    object.__setattr__(settings, "frontend_base_url", "invalid legacy configuration")
    with TestClient(app, base_url=RENDER_ORIGIN) as client:
        response = client.post(
            path + "?return_url=https://evil.example&success_url=https://evil.example",
            json=body,
            headers={
                "Authorization": "Bearer " + OWNER_TOKEN,
                "X-Forwarded-Host": "evil.example",
                "Forwarded": "host=evil.example;proto=http",
                "Origin": "https://evil.example",
            },
        )
    assert response.status_code == 200, response.text
    urls = return_urls(stripe_calls)
    assert urls and all(url.startswith(RENDER_ORIGIN + "/?") for url in urls)
    assert all("evil.example" not in url and "netlify" not in url for url in urls)


@pytest.mark.parametrize("trusted", [True, False])
def test_uvicorn_proxy_scheme_supported_but_forwarded_host_is_ignored(trusted, stripe_calls):
    proxy_app = ProxyHeadersMiddleware(app, trusted_hosts=["127.0.0.1"])
    with TestClient(
        proxy_app, base_url="http://cps-10.onrender.com",
        client=("127.0.0.1" if trusted else "192.0.2.10", 50000),
    ) as client:
        response = client.post(
            "/api/clearcheck/checkout", json={"plan": "trial_7d"},
            headers={"Authorization": "Bearer " + OWNER_TOKEN, "X-Forwarded-Proto": "https", "X-Forwarded-Host": "evil.example"},
        )
    assert response.status_code == 200, response.text
    scheme = "https" if trusted else "http"
    assert all(url.startswith(f"{scheme}://cps-10.onrender.com/?") for url in return_urls(stripe_calls))


@pytest.mark.parametrize("path,body", ROUTES)
def test_invalid_public_config_routes_return_sanitized_503(path, body, stripe_calls, caplog):
    object.__setattr__(settings, "public_base_url", "https://user:private-secret@example.com/?q=private")
    with TestClient(app, base_url=RENDER_ORIGIN, raise_server_exceptions=False) as client:
        response = client.post(path, json=body, headers={"Authorization": "Bearer " + OWNER_TOKEN})
    assert response.status_code == 503, response.text
    assert "private-secret" not in response.text + caplog.text
    assert "user:" not in response.text + caplog.text
    assert "example.com" not in response.text + caplog.text
    if path == "/api/clearcheck/trial/portal":
        assert response.headers["cache-control"] == "no-store"
    for call in stripe_calls:
        call.assert_not_called()


@pytest.mark.parametrize("subscription", [False, True])
def test_trial_callbacks_preserve_placeholder_amount_and_metadata(subscription, monkeypatch, stripe_calls):
    if subscription:
        monkeypatch.setenv("STRIPE_TRIAL_SETUP_PRICE_ID", "price_trial_setup")
        monkeypatch.setenv("STRIPE_MONTHLY_PRICE_ID", "price_trial_monthly")
    stripe_service.create_clearcheck_trial_checkout_session(
        "customer@example.invalid", owner_id=OWNER, request_base_url=RENDER_ORIGIN + "/",
    )
    params = stripe_calls[0].call_args.kwargs
    assert params["success_url"] == RENDER_ORIGIN + "/?trial=active&session_id={CHECKOUT_SESSION_ID}"
    assert params["cancel_url"] == RENDER_ORIGIN + "/?trial=canceled"
    assert "ericscott.ai" not in repr(params)
    assert params["metadata"]["plan"] == "trial_7d"
    assert params["metadata"]["product"] == "clearcheck_gate"
    assert params["metadata"]["owner_ref"] == OWNER
    assert params["metadata"]["order_id"] == params["client_reference_id"]
    assert params["customer_email"] == "customer@example.invalid"
    if subscription:
        assert params["mode"] == "subscription"
        assert params["line_items"] == [
            {"price": "price_trial_setup", "quantity": 1},
            {"price": "price_trial_monthly", "quantity": 1},
        ]
        assert params["subscription_data"] == {
            "trial_period_days": 7, "metadata": params["metadata"],
        }
    else:
        assert params["mode"] == "payment"
        assert params["customer_creation"] == "always"
        assert params["line_items"][0]["price_data"]["unit_amount"] == 100
        assert params["line_items"][0]["price_data"]["currency"] == "usd"


@pytest.mark.parametrize("tier,price", [(Tier.PRO, "price_test_pro"), (Tier.ENTERPRISE, "price_test_enterprise")])
def test_tenant_checkout_contract_preserved(tier, price, stripe_calls):
    stripe_service.create_checkout_session(
        "tenant-local", tier, "customer@example.invalid", request_base_url=RENDER_ORIGIN,
    )
    params = stripe_calls[0].call_args.kwargs
    assert params["mode"] == "subscription"
    assert params["line_items"] == [{"price": price, "quantity": 1}]
    assert params["client_reference_id"] == "tenant-local"
    assert params["subscription_data"] == {"metadata": {"tenant_id": "tenant-local"}}
    assert params["customer_email"] == "customer@example.invalid"
    assert parse_qs(urlsplit(params["success_url"]).query) == {"checkout": ["success"]}
    assert parse_qs(urlsplit(params["cancel_url"]).query) == {"checkout": ["cancelled"]}


def test_trial_portal_uses_only_stored_customer_and_preserves_billing_return(stripe_calls):
    result = stripe_service.create_clearcheck_trial_portal_session(
        OWNER, request_base_url=RENDER_ORIGIN,
    )
    assert result == "https://billing.stripe.com/p/session"
    stripe_calls[1].assert_called_once_with(
        customer="cus_localTest", return_url=RENDER_ORIGIN + "/?tab=billing",
    )


def test_trial_portal_unknown_and_one_time_payment_behavior_preserved(stripe_calls):
    assert stripe_service.create_clearcheck_trial_portal_session("cs_test_unknown") is None
    payment_session = "cs_test_abcdef0123456789abcdef0123456789"
    _, another_owner = new_owner()
    paid_trial(another_owner, session_id=payment_session, recurring=False)
    with pytest.raises(stripe_service.ClearCheckNoRecurringSubscriptionError):
        stripe_service.create_clearcheck_trial_portal_session(another_owner)
    stripe_calls[1].assert_not_called()
