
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
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import stripe

from cps_backend.config import settings
from cps_backend.services import clearcheck_store
from cps_backend.services.billing_store import (
    SubscriptionRecord,
    get_trial,
    record_paid_trial,
    revoke_trial_subscription,
    upsert_subscription,
)
from cps_backend.services.tiers import Tier
from cps_backend.utils.logging_setup import logger
from cps_backend.utils.redaction import mask_email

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
    # NOTE: the frontend is a single-page app with tab state, not a real
    # router (no /billing path exists) — so these redirect to the root
    # with a query param, and App.jsx reads that param on mount to jump
    # to the Billing tab. If you later add real routing, change these to
    # actual paths.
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
    logger.info(
        "checkout session created tenant=%s tier=%s session_id=%s customer_email=%s",
        tenant_id,
        tier.value,
        session.id,
        mask_email(customer_email),
    )
    return session.url


def create_clearcheck_checkout_session(
    check_id: str,
    customer_email: str | None = None,
    *,
    request_base_url: str | None = None,
) -> str:
    """Creates a one-time-payment Stripe Checkout session that unlocks
    the full ClearCheck report for `check_id`. The check_id travels in
    the session metadata — that's how the checkout.session.completed
    webhook knows which check to unlock."""
    _require_configured()

    price = settings.clearcheck_price_cents
    if type(price) is not int or price <= 0:
        raise StripeCheckoutConfigurationError("ClearCheck checkout is not configured.")
    base_url = _public_return_base_url(request_base_url)

    def callback(result: str) -> str:
        return base_url + "?" + urlencode({
            "clearcheck": result, "checkout": result, "check_id": check_id,
        })

    session = stripe.checkout.Session.create(
        mode="payment",
        line_items=[
            {
                "price_data": {
                    "currency": "usd",
                    "unit_amount": price,
                    "product_data": {"name": "ClearCheck full report"},
                },
                "quantity": 1,
            }
        ],
        success_url=callback("success"),
        cancel_url=callback("cancelled"),
        customer_email=customer_email,
        client_reference_id=check_id,
        metadata={"purpose": "clearcheck_unlock", "check_id": check_id},
    )
    checkout_url = getattr(session, "url", None)
    try:
        _validated_url(checkout_url, schemes={"https"})
    except ValueError:
        raise StripeCheckoutInvalidSessionError(
            "Stripe returned an invalid checkout session."
        ) from None
    logger.info("clearcheck checkout session created")
    return checkout_url


def create_clearcheck_trial_checkout_session(
    customer_email: str | None = None,
    *,
    request_base_url: str | None = None,
) -> str:
    """Charge $1 now and, when configured, start a seven-day subscription trial.

    Price IDs are runtime environment variables so this addition does not
    require changing the shared application's settings or legacy tier prices.
    The configured setup Price must be a $1 USD one-time Price; the monthly
    Price must be recurring. Missing either falls back to a $1 payment only.
    """
    _require_configured()
    base_url = _public_return_base_url(request_base_url)
    setup_price = os.environ.get("STRIPE_TRIAL_SETUP_PRICE_ID", "").strip()
    monthly_price = os.environ.get("STRIPE_MONTHLY_PRICE_ID", "").strip()
    metadata = {"plan": "trial_7d", "product": "clearcheck_gate"}
    params: dict[str, Any] = {
        "success_url": f"{base_url}?trial=active&session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base_url}?trial=canceled",
        "customer_email": customer_email,
        "metadata": metadata,
    }
    if setup_price and monthly_price:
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
    checkout_url = getattr(session, "url", None)
    try:
        _validated_url(checkout_url, schemes={"https"})
    except ValueError:
        raise StripeCheckoutInvalidSessionError(
            "Stripe returned an invalid checkout session."
        ) from None
    # Session IDs are bearer credentials for trial access: never log them.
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
    session_id: str,
    *,
    request_base_url: str | None = None,
) -> str | None:
    """Only the signed-webhook record, never the request, selects a customer.

    A paid customer's portal remains available after trial expiry/cancellation
    so they can manage any subsequent billing. Unknown sessions fail closed.
    """
    record = get_trial(session_id)
    if record is None:
        return None
    if not record.stripe_subscription_id:
        raise ClearCheckNoRecurringSubscriptionError(
            "This trial was a one-time $1 payment. There is no recurring "
            "subscription or automatic renewal to cancel; access expires "
            "after seven days."
        )
    portal_url = create_portal_session(
        record.stripe_customer_id, request_base_url=request_base_url,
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
        _handle_checkout_completed(data_object, event["id"], _as_dict(event).get("created"))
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


def _handle_paid_trial(session: dict, completed_at: Any) -> None:
    # Subscription trials normally use no_payment_required. Ours deliberately
    # requires a paid $1 setup invoice; metadata alone cannot grant access.
    if (
        session.get("mode") not in {"payment", "subscription"}
        or session.get("payment_status") != "paid"
        or type(session.get("amount_total")) is not int
        or session["amount_total"] != 100
        or session.get("currency") != "usd"
    ):
        logger.info("clearcheck trial checkout is not a paid $1 checkout (no-op)")
        return
    session_id = session.get("id")
    customer_id = session.get("customer")
    subscription_id = session.get("subscription")
    if (
        not isinstance(session_id, str)
        or not re.fullmatch(r"cs_(?:test|live)_[A-Za-z0-9]{16,}", session_id)
        or len(session_id) > 255
        or not isinstance(customer_id, str)
        or not customer_id.startswith("cus_")
        or (session.get("mode") == "subscription" and (
            not isinstance(subscription_id, str) or not subscription_id.startswith("sub_")
        ))
    ):
        logger.warning("clearcheck trial checkout lacks required identifiers (no-op)")
        return
    # Anchor to the signed successful event's timestamp, not webhook delivery.
    # Old deliveries cannot manufacture another seven days. Missing timestamps
    # in SDK/test fixtures use session creation, then now; replay is still a no-op.
    timestamp = completed_at if type(completed_at) is int else session.get("created")
    now = int(datetime.now(timezone.utc).timestamp())
    if type(timestamp) is not int or timestamp <= 0:
        timestamp = now
    expires_at = min(timestamp, now) + 7 * 24 * 60 * 60
    record_paid_trial(
        session_id, customer_id,
        subscription_id if session.get("mode") == "subscription" else None,
        expires_at,
    )
    logger.info("clearcheck paid trial processed")


def _handle_checkout_completed(session: dict, event_id: str, completed_at: Any = None) -> None:
    """Unlocks a ClearCheck report when its one-time payment completes.
    Idempotent on the Stripe event ID (see clearcheck_store.mark_unlocked)
    — Stripe redeliveries are recorded no-ops. Trial checkouts get a separate
    finite entitlement, never a permanent single-report unlock. Other
    subscriptions are driven by customer.subscription.* events instead."""
    metadata = session.get("metadata")
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        raise ValueError("Invalid checkout metadata")
    if _is_clearcheck_trial(metadata):
        _handle_paid_trial(session, completed_at)
        return
    purpose = metadata.get("purpose")
    if purpose is not None and purpose != "clearcheck_unlock":
        logger.info("checkout session is not a clearcheck unlock (no-op)")
        return
    if session.get("mode") != "payment" or session.get("payment_status") != "paid":
        logger.info("clearcheck checkout is not a paid one-time payment (no-op)")
        return
    check_id = metadata.get("check_id")
    if check_id is None or check_id == "":
        check_id = session.get("client_reference_id")
    if check_id is None or check_id == "":
        logger.error("clearcheck checkout lacks a check_id; no unlock performed")
        return
    if not isinstance(check_id, str) or not check_id.strip():
        raise ValueError("Invalid checkout check identifier")
    # Historical sessions may omit purpose. Recognize an explicit check_id,
    # or a ClearCheck-prefixed client reference, but never unrelated products,
    # plans, or tenant references. Exact IDs are preserved for legacy records.
    if purpose is None and (
        metadata.get("product") or metadata.get("plan")
        or (not metadata.get("check_id") and not check_id.startswith("chk_"))
    ):
        logger.info("checkout session is not a clearcheck unlock (no-op)")
        return
    outcome = clearcheck_store.mark_unlocked(check_id, event_id)
    if outcome == clearcheck_store.UNKNOWN_CHECK:
        raise ClearCheckUnknownCheckError("ClearCheck payment cannot yet be processed.")
    logger.info("clearcheck payment processed")


def _tenant_id_from_subscription(subscription: dict) -> str | None:
    tenant_id = subscription.get("metadata", {}).get("tenant_id")
    if not tenant_id:
        logger.error(
            "stripe subscription %s has no tenant_id metadata — cannot "
            "attribute this event to a tenant",
            subscription.get("id"),
        )
    return tenant_id


def _tier_from_subscription(subscription: dict) -> Tier:
    items = subscription.get("items", {}).get("data", [])
    if not items:
        logger.warning(
            "stripe subscription %s has no line items; defaulting to FREE",
            subscription.get("id"),
        )
        return Tier.FREE
    price_id = items[0]["price"]["id"]
    tier = _PRICE_ID_TO_TIER.get(price_id)
    if tier is None:
        logger.warning(
            "unrecognized stripe price_id=%s on subscription %s; "
            "defaulting to FREE",
            price_id,
            subscription.get("id"),
        )
        return Tier.FREE
    return tier


def _handle_subscription_upsert(subscription: dict) -> None:
    if _is_clearcheck_trial(subscription.get("metadata")):
        # Created/updated alone never grants access without the paid checkout.
        # Nor can a later trialing/active update revive a revoked entitlement.
        if subscription.get("status") in {"canceled", "incomplete_expired", "unpaid", "past_due"}:
            subscription_id = subscription.get("id")
            if isinstance(subscription_id, str) and subscription_id:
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
    customer_id = invoice.get("customer")
    logger.warning(
        "stripe payment failed customer=%s invoice=%s — expect a "
        "subscription.updated event to follow with status=past_due",
        customer_id,
        invoice.get("id"),
    )
