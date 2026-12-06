
"""
cps_backend.services.stripe_service
======================================
All direct interaction with the Stripe API lives here. Routers call these
functions; they never call the `stripe` library directly. This keeps the
Stripe SDK usage in one auditable place.

REQUIRES the `stripe` package (see requirements.txt) and a real
STRIPE_SECRET_KEY set via environment variable before any of these
functions will work against real Stripe — see docs/BILLING.md.
"""
from __future__ import annotations

import ipaddress
import os
import re
import secrets
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import stripe

from cps_backend.config import settings
from cps_backend.services import clearcheck_store
from cps_backend.services.billing_store import (
    SubscriptionRecord,
    revoke_trial_subscription,
    upsert_subscription,
)
from cps_backend.services.tiers import Tier
from cps_backend.utils.logging_setup import logger

stripe.api_key = settings.stripe_secret_key

# Maps Stripe Price IDs back to our internal Tier enum. Built from config
# so this stays correct if price IDs change per environment (test vs live).
_PRICE_ID_TO_TIER: dict[str, Tier] = {
    settings.stripe_price_id_pro: Tier.PRO,
    settings.stripe_price_id_enterprise: Tier.ENTERPRISE,
}


class StripeNotConfiguredError(Exception):
    """Raised when a Stripe operation is attempted without a secret key
    configured — fails loudly rather than silently no-op-ing."""


class StripeCheckoutConfigurationError(Exception):
    """Raised when checkout or portal return configuration is invalid."""


class StripeCheckoutInvalidSessionError(Exception):
    """Raised when Stripe returns an unsafe or missing checkout URL."""


class ClearCheckUnknownCheckError(Exception):
    """A paid webhook refers to a check not currently in the store."""


class ClearCheckNoRecurringSubscriptionError(Exception):
    """The $1 payment fallback has no subscription or renewal to cancel."""


def _require_configured() -> None:
    if (
        not isinstance(settings.stripe_secret_key, str)
        or not settings.stripe_secret_key.strip()
    ):
        raise StripeNotConfiguredError(
            "STRIPE_SECRET_KEY is not set. See docs/BILLING.md before "
            "using billing endpoints."
        )


def _validated_url(value: object, *, schemes: set[str], no_query_fragment: bool = False):
    """Parse an unambiguous absolute web URL; never include its value in errors."""
    if (
        not isinstance(value, str)
        or not value
        or any(c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in value)
        or "\\" in value
        or (no_query_fragment and ("?" in value or "#" in value))
    ):
        raise ValueError("Invalid URL")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        # Accessing port validates both its syntax and numeric range.
        _ = parsed.port
        if (
            parsed.scheme not in schemes
            or not parsed.netloc
            or not host
            or "@" in parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.netloc.endswith(":")
            or "%" in host
            or (("[" in parsed.netloc or "]" in parsed.netloc) and not re.fullmatch(
                r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", parsed.netloc
            ))
        ):
            raise ValueError("Invalid URL")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            ascii_host = host.encode("idna").decode("ascii").rstrip(".")
            if len(ascii_host) > 253 or not ascii_host or any(
                not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in ascii_host.split(".")
            ):
                raise ValueError("Invalid URL")
        return parsed
    except (ValueError, UnicodeError):
        raise ValueError("Invalid URL") from None


def _public_return_base_url(request_base_url: str | None = None) -> str:
    """Resolve a trusted return base without reading redirect/query headers.

    PUBLIC_BASE_URL is the explicit deployment override. Otherwise routers
    supply Starlette's request.base_url; Uvicorn, not application code, handles
    the scheme from trusted proxy headers. Never consume X-Forwarded-Host here.
    Render's external URL and localhost are only for non-request callers.
    """
    if settings.public_base_url is not None:
        value = settings.public_base_url
    elif request_base_url is not None:
        value = request_base_url
    elif settings.render_external_url is not None:
        value = settings.render_external_url
    else:
        value = "http://localhost:8000"
    try:
        parsed = _validated_url(
            value, schemes={"http", "https"}, no_query_fragment=True,
        )
    except ValueError:
        raise StripeCheckoutConfigurationError(
            "Billing return URL is not configured correctly."
        ) from None
    production = getattr(settings, "is_production", settings.environment.strip().lower() == "production")
    if production and (
        settings.public_base_url is None or parsed.scheme != "https"
        or parsed.netloc not in {"ericscott.ai", "www.ericscott.ai"}
        or parsed.path not in {"", "/"}
    ):
        raise StripeCheckoutConfigurationError("Billing return URL is not configured correctly.")
    return urlunsplit((
        parsed.scheme, parsed.netloc, parsed.path.rstrip("/") + "/", "", "",
    ))


def create_checkout_session(
    tenant_id: str,
    tier: Tier,
    customer_email: str | None = None,
    *,
    request_base_url: str | None = None,
) -> str:
    """Creates a Stripe Checkout session for upgrading `tenant_id` to
    `tier`. Returns the URL the frontend should redirect the user to.

    FREE tier cannot be "checked out" into — there's no Stripe price for
    it, since it isn't a paid subscription. Callers must guard against
    tier == Tier.FREE before calling this (the router does).
    """
    _require_configured()

    price_id = {
        Tier.PRO: settings.stripe_price_id_pro,
        Tier.ENTERPRISE: settings.stripe_price_id_enterprise,
    }.get(tier)

    if not price_id:
        raise ValueError(
            f"No Stripe price ID configured for tier={tier.value}. "
            f"Set STRIPE_PRICE_ID_{tier.value.upper()} — see docs/BILLING.md."
        )

    base_url = _public_return_base_url(request_base_url)
    # Retain root-query return compatibility; the storefront also supports
    # a distinct /billing deep link and verifies access through owner APIs.
    session = stripe.checkout.Session.create(
        mode="subscription",
        line_items=[{"price": price_id, "quantity": 1}],
        success_url=f"{base_url}?checkout=success",
        cancel_url=f"{base_url}?checkout=cancelled",
        customer_email=customer_email,
        client_reference_id=tenant_id,
        # This is how the webhook handler knows which tenant a Stripe
        # subscription belongs to — set on the subscription itself, not
        # just the checkout session, so it survives into every later
        # webhook event.
        subscription_data={"metadata": {"tenant_id": tenant_id}},
    )
    logger.info("enterprise checkout session created tier=%s", tier.value)
    return _as_dict(session).get("url")


def _consumer_environment() -> bool:
    key = settings.stripe_secret_key
    # Stripe restricted server keys are drop-in, least-privilege replacements
    # for secret keys. Classification never grants payment or owner authority:
    # actual Checkout and signed fulfillment still match the saved live mode.
    if key.startswith(("sk_live_", "rk_live_")):
        live = True
    elif key.startswith(("sk_test_", "rk_test_")):
        live = False
    else:
        logger.warning("consumer billing key classification unrecognized")
        raise StripeCheckoutConfigurationError("Consumer billing environment is not configured.")
    if (getattr(settings, "is_production", settings.environment.strip().lower() == "production")
            and not live and not settings.allow_stripe_test_mode):
        logger.warning("consumer billing test mode rejected in production")
        raise StripeCheckoutConfigurationError("Consumer billing environment is not configured.")
    stripe.api_key = key
    return live


def _persist_consumer_session(session: Any, *, owner_id: str, order_id: str,
                              plan: str, check_id: str | None, amount: int,
                              livemode: bool, params: dict) -> str:
    try:
        obj = _as_dict(session)
    except (ValueError, TypeError, AttributeError):
        raise StripeCheckoutInvalidSessionError("Stripe returned an invalid checkout session.") from None
    session_id = obj.get("id")
    url = obj.get("url")
    try:
        _validated_url(url, schemes={"https"})
    except ValueError:
        raise StripeCheckoutInvalidSessionError("Stripe returned an invalid checkout session.") from None
    if (not isinstance(session_id, str) or not clearcheck_store.SESSION_PATTERN.fullmatch(session_id)
        or len(session_id) > 255 or not session_id.startswith("cs_live_" if livemode else "cs_test_")
        or type(obj.get("livemode")) is not bool or obj["livemode"] != livemode
        or obj.get("mode") != params["mode"]
        or type(obj.get("amount_total")) is not int or obj["amount_total"] != amount
        or obj.get("currency") != "usd"
        or obj.get("metadata") != params["metadata"]
        or obj.get("client_reference_id") != params["client_reference_id"]):
        raise StripeCheckoutInvalidSessionError("Stripe returned an invalid checkout session.")
    try:
        clearcheck_store.record_purchase(session_id, owner_id=owner_id, order_id=order_id,
            plan=plan, check_id=check_id, amount_cents=amount, currency="usd", mode=params["mode"],
            livemode=livemode, metadata=params["metadata"], client_reference_id=params["client_reference_id"])
    except ValueError:
        raise StripeCheckoutInvalidSessionError("Stripe returned an invalid checkout session.") from None
    return url


def create_clearcheck_checkout_session(
    check_id: str,
    customer_email: str | None = None,
    *,
    owner_id: str,
    request_base_url: str | None = None,
) -> str:
    """Creates a one-time-payment Stripe Checkout session that unlocks
    the full ClearCheck report for `check_id`. The check_id travels in
    the session metadata — that's how the checkout.session.completed
    webhook knows which check to unlock."""
    _require_configured()

    if clearcheck_store.get_check(check_id, owner_id) is None:
        raise ClearCheckUnknownCheckError("Unknown owned report.")
    livemode = _consumer_environment()
    price_id = os.environ.get("STRIPE_PRICE_ID", "").strip()
    if price_id:
        if not price_id.startswith("price_"):
            raise StripeCheckoutConfigurationError("ClearCheck checkout is not configured.")
        price_object = _as_dict(stripe.Price.retrieve(price_id))
        price = price_object.get("unit_amount")
        if (price_object.get("active") is not True or price_object.get("currency") != "usd"
                or type(price_object.get("livemode")) is not bool or price_object["livemode"] != livemode
                or price_object.get("recurring") is not None
                or type(price) is not int or not 0 < price <= 99999999):
            raise StripeCheckoutConfigurationError("ClearCheck checkout is not configured.")
        line_item = {"price": price_id, "quantity": 1}
    else:
        price = settings.clearcheck_price_cents
        if type(price) is not int or not 0 < price <= 99999999:
            raise StripeCheckoutConfigurationError("ClearCheck checkout is not configured.")
        line_item = {
            "price_data": {
                "currency": "usd",
                "unit_amount": price,
                "product_data": {"name": "ClearCheck full report"},
            },
            "quantity": 1,
        }
    base_url = _public_return_base_url(request_base_url)
    order_id = "ord_" + secrets.token_hex(16)

    def callback(result: str) -> str:
        return base_url + "?" + urlencode({
            "clearcheck": result, "checkout": result, "check_id": check_id,
        })

    params = dict(
        mode="payment",
        line_items=[line_item],
        success_url=callback("success"),
        cancel_url=callback("cancelled"),
        customer_email=customer_email,
        client_reference_id=check_id,
        metadata={"purpose": "clearcheck_unlock", "check_id": check_id,
                  "plan": "single_report", "order_id": order_id, "owner_ref": owner_id},
    )
    session = stripe.checkout.Session.create(**params)
    checkout_url = _persist_consumer_session(session, owner_id=owner_id, order_id=order_id,
        plan="single_report", check_id=check_id, amount=price, livemode=livemode, params=params)
    logger.info("clearcheck checkout session created")
    return checkout_url


def create_clearcheck_trial_checkout_session(
    customer_email: str | None = None,
    *,
    owner_id: str,
    check_id: str | None = None,
    request_base_url: str | None = None,
) -> str:
    """Charge $1 now and, when configured, start a seven-day subscription trial.

    Price IDs are runtime environment variables so this addition does not
    require changing the shared application's settings or legacy tier prices.
    The configured setup Price must be a $1 USD one-time Price; the monthly
    Price must be recurring. Both absent means $1 payment-only access;
    configuring only one is a fail-closed configuration error.
    """
    _require_configured()
    if not clearcheck_store.owner_exists(owner_id):
        raise ClearCheckUnknownCheckError("Unknown owner.")
    if check_id is not None and clearcheck_store.get_check(check_id, owner_id) is None:
        raise ClearCheckUnknownCheckError("Unknown owned report.")
    livemode = _consumer_environment()
    base_url = _public_return_base_url(request_base_url)
    setup_price = os.environ.get("STRIPE_TRIAL_SETUP_PRICE_ID", "").strip()
    monthly_price = os.environ.get("STRIPE_MONTHLY_PRICE_ID", "").strip()
    if bool(setup_price) != bool(monthly_price):
        raise StripeCheckoutConfigurationError("Trial prices must be configured together.")
    order_id = "ord_" + secrets.token_hex(16)
    metadata = {"plan": "trial_7d", "product": "clearcheck_gate",
                "order_id": order_id, "owner_ref": owner_id}
    if check_id is not None:
        metadata["check_id"] = check_id
    params: dict[str, Any] = {
        "success_url": f"{base_url}?trial=active",
        "cancel_url": f"{base_url}?trial=canceled",
        "customer_email": customer_email,
        "metadata": metadata,
        "client_reference_id": order_id,
    }
    if setup_price and monthly_price:
        for price_id, recurring in ((setup_price, False), (monthly_price, True)):
            p = _as_dict(stripe.Price.retrieve(price_id))
            if (p.get("active") is not True or p.get("currency") != "usd"
                or type(p.get("livemode")) is not bool or p["livemode"] != livemode
                or type(p.get("unit_amount")) is not int or not 0 < p["unit_amount"] <= 99999999
                or (bool(p.get("recurring")) != recurring)
                or (not recurring and p["unit_amount"] != 100)):
                raise StripeCheckoutConfigurationError("Trial prices are not configured correctly.")
            if recurring and (not isinstance(p["recurring"], dict)
                or p["recurring"].get("interval") != "month"
                or type(p["recurring"].get("interval_count")) is not int
                or p["recurring"]["interval_count"] != 1):
                raise StripeCheckoutConfigurationError("Trial prices are not configured correctly.")
        params.update(
            mode="subscription",
            line_items=[
                {"price": setup_price, "quantity": 1},
                {"price": monthly_price, "quantity": 1},
            ],
            subscription_data={"trial_period_days": 7, "metadata": dict(metadata)},
        )
    else:
        params.update(
            mode="payment",
            customer_creation="always",
            line_items=[{
                "price_data": {
                    "currency": "usd",
                    "unit_amount": 100,
                    "product_data": {"name": "ClearCheck seven-day trial setup"},
                },
                "quantity": 1,
            }],
        )
    session = stripe.checkout.Session.create(**params)
    checkout_url = _persist_consumer_session(session, owner_id=owner_id, order_id=order_id,
        plan="trial_7d", check_id=check_id, amount=100, livemode=livemode, params=params)
    # Session IDs remain private linkage, not consumer authorization; never log.
    logger.info("clearcheck trial checkout session created")
    return checkout_url


def create_portal_session(
    stripe_customer_id: str,
    *,
    request_base_url: str | None = None,
) -> str:
    """Creates a Stripe Customer Portal session so the user can manage
    their existing subscription (update card, cancel, view invoices)
    without you building any of that UI yourself."""
    _require_configured()

    base_url = _public_return_base_url(request_base_url)
    session = stripe.billing_portal.Session.create(
        customer=stripe_customer_id,
        return_url=f"{base_url}?tab=billing",
    )
    return session.url


def create_clearcheck_trial_portal_session(
    owner_id: str,
    *,
    request_base_url: str | None = None,
) -> str | None:
    """Only the signed-webhook record, never the request, selects a customer.

    A paid customer's portal remains available after trial expiry/cancellation
    so they can manage any subsequent billing. Unknown sessions fail closed.
    """
    record = clearcheck_store.owner_portal_trial(owner_id)
    if record is None:
        return None
    if not record["stripe_subscription_id"]:
        raise ClearCheckNoRecurringSubscriptionError(
            "This trial was a one-time $1 payment. There is no recurring "
            "subscription or automatic renewal to cancel; access expires "
            "after seven days."
        )
    portal_url = create_portal_session(
        record["stripe_customer_id"], request_base_url=request_base_url,
    )
    try:
        _validated_url(portal_url, schemes={"https"})
    except ValueError:
        raise StripeCheckoutInvalidSessionError(
            "Stripe returned an invalid portal session."
        ) from None
    return portal_url


def construct_webhook_event(payload: bytes, sig_header: str | None) -> stripe.Event:
    """Verify the signature using the webhook secret, not the API key.
    Raises stripe.SignatureVerificationError on a bad signature —
    the router turns that into an HTTP 400. NEVER process a webhook body
    without this verification step; an unverified endpoint lets anyone
    on the internet claim to be Stripe and grant themselves a
    subscription."""
    if (
        not isinstance(settings.stripe_webhook_secret, str)
        or not settings.stripe_webhook_secret.strip()
    ):
        raise StripeNotConfiguredError("Stripe webhook is not configured.")
    event = stripe.Webhook.construct_event(
        payload, sig_header, settings.stripe_webhook_secret
    )
    event_dict = _as_dict(event)
    data = event_dict.get("data")
    if (
        not isinstance(event_dict.get("id"), str)
        or not event_dict["id"]
        or not isinstance(event_dict.get("type"), str)
        or not event_dict["type"]
        or not isinstance(data, dict)
        or not isinstance(data.get("object"), dict)
    ):
        raise ValueError("Invalid webhook event")
    return event


def _as_dict(obj: Any) -> dict:
    """Normalizes a Stripe typed resource (Session, Subscription, …) to a
    plain dict. Modern stripe-python returns typed objects whose dict
    methods like .get() are disabled; handlers below work with dicts."""
    if isinstance(obj, dict):
        return obj
    to_dict = getattr(obj, "to_dict_recursive", None) or getattr(obj, "to_dict", None)
    return to_dict() if to_dict else dict(obj)


def handle_webhook_event(event: stripe.Event) -> None:
    """Routes a verified Stripe event to the right handler. Unhandled
    event types are logged and ignored, not treated as errors — Stripe
    sends many event types we don't need to act on."""
    event_type = event["type"]
    logger.info("stripe webhook received")

    data_object = _as_dict(event["data"]["object"])

    if event_type in (
        "customer.subscription.created",
        "customer.subscription.updated",
    ):
        _handle_subscription_upsert(data_object)
    elif event_type == "customer.subscription.deleted":
        _handle_subscription_deleted(data_object)
    elif event_type == "invoice.payment_failed":
        _handle_payment_failed(data_object)
    elif event_type in (
        "checkout.session.completed",
        "checkout.session.async_payment_succeeded",
    ):
        _handle_checkout_completed(data_object, event["id"], _as_dict(event).get("created"), _as_dict(event).get("livemode"))
    elif event_type == "checkout.session.async_payment_failed":
        logger.info("checkout asynchronous payment failed; no unlock performed")
    else:
        logger.info("stripe webhook event not handled (no-op)")


def _is_clearcheck_trial(metadata: Any) -> bool:
    return (
        isinstance(metadata, dict)
        and metadata.get("plan") == "trial_7d"
        and metadata.get("product") == "clearcheck_gate"
    )


def _handle_checkout_completed(session: dict, event_id: str, completed_at: Any = None,
                               event_livemode: bool | None = None) -> None:
    """Only a durable actual Checkout purchase can grant entitlement.

    No legacy metadata/reference fallback: unowned historical payments require
    operator review. This predicate applies to completion and async success.
    Signature verification remains in construct_webhook_event, unchanged.
    """
    metadata = session.get("metadata")
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        raise ValueError("Invalid checkout metadata")
    check = metadata.get("check_id")
    if check is not None and (not isinstance(check, str) or not check.strip()):
        raise ValueError("Invalid checkout check identifier")
    if not (_is_clearcheck_trial(metadata) or metadata.get("purpose") == "clearcheck_unlock"):
        logger.info("checkout is not a bound consumer purchase (no-op)")
        return
    if session.get("payment_status") != "paid":
        logger.info("consumer checkout is not paid (no-op)")
        return
    outcome = clearcheck_store.fulfill_purchase(session, event_id, completed_at, event_livemode)
    if outcome == clearcheck_store.UNKNOWN_CHECK:
        raise ClearCheckUnknownCheckError("Consumer payment cannot yet be processed.")
    logger.info("consumer payment processing outcome=%s", outcome)


def _tenant_id_from_subscription(subscription: dict) -> str | None:
    tenant_id = subscription.get("metadata", {}).get("tenant_id")
    if not tenant_id:
        logger.error("stripe subscription has no tenant attribution")
    return tenant_id


def _tier_from_subscription(subscription: dict) -> Tier:
    items = subscription.get("items", {}).get("data", [])
    if not items:
        logger.warning("stripe subscription has no line items; defaulting to FREE")
        return Tier.FREE
    price_id = items[0]["price"]["id"]
    tier = _PRICE_ID_TO_TIER.get(price_id)
    if tier is None:
        logger.warning("unrecognized subscription price; defaulting to FREE")
        return Tier.FREE
    return tier


def _handle_subscription_upsert(subscription: dict) -> None:
    if _is_clearcheck_trial(subscription.get("metadata")):
        # Created/updated alone never grants access without the paid checkout.
        # Nor can a later trialing/active update revive a revoked entitlement.
        if subscription.get("status") in {"canceled", "incomplete_expired", "unpaid", "past_due"}:
            subscription_id = subscription.get("id")
            if isinstance(subscription_id, str) and subscription_id:
                clearcheck_store.revoke_trial_subscription(subscription_id)
                revoke_trial_subscription(subscription_id)
        return
    tenant_id = _tenant_id_from_subscription(subscription)
    if not tenant_id:
        return

    tier = _tier_from_subscription(subscription)
    period_end = subscription.get("current_period_end")

    upsert_subscription(
        SubscriptionRecord(
            tenant_id=tenant_id,
            stripe_customer_id=subscription.get("customer"),
            stripe_subscription_id=subscription.get("id"),
            tier=tier.value,
            status=subscription.get("status", "unknown"),
            current_period_end=(
                str(period_end) if period_end is not None else None
            ),
            updated_at="",  # set inside upsert_subscription
        )
    )


def _handle_subscription_deleted(subscription: dict) -> None:
    if _is_clearcheck_trial(subscription.get("metadata")):
        subscription_id = subscription.get("id")
        if isinstance(subscription_id, str) and subscription_id:
            clearcheck_store.revoke_trial_subscription(subscription_id)
            revoke_trial_subscription(subscription_id)
        return
    tenant_id = _tenant_id_from_subscription(subscription)
    if not tenant_id:
        return
    # Record the cancellation rather than deleting the row outright —
    # keeps a history and lets effective_tier() correctly downgrade to
    # FREE rather than the tenant just disappearing from the store.
    upsert_subscription(
        SubscriptionRecord(
            tenant_id=tenant_id,
            stripe_customer_id=subscription.get("customer"),
            stripe_subscription_id=subscription.get("id"),
            tier=_tier_from_subscription(subscription).value,
            status="canceled",
            current_period_end=None,
            updated_at="",
        )
    )


def _handle_payment_failed(invoice: dict) -> None:
    """A failed payment doesn't immediately cancel the subscription on
    Stripe's side (Stripe usually retries), but we log it prominently —
    the subsequent customer.subscription.updated event (status will
    become 'past_due') is what actually triggers the access downgrade
    via SubscriptionRecord.is_active()."""
    logger.warning("stripe payment failed; expect subscription status update")
