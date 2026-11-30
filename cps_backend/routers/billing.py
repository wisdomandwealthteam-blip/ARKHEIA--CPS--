"""
cps_backend.routers.billing
==============================
Checkout session creation, customer portal redirection, subscription
status, and the Stripe webhook receiver.
"""
from __future__ import annotations

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request, status

from cps_backend.schemas.billing import (
    CheckoutSessionRequest,
    CheckoutSessionResponse,
    PortalSessionResponse,
    SubscriptionStatusResponse,
)
from cps_backend.services import clearcheck_store
from cps_backend.services.auth import ApiKeyContext, get_api_key_context
from cps_backend.services.billing_store import BillingStoreError, get_subscription
from cps_backend.services.stripe_service import (
    ClearCheckUnknownCheckError,
    StripeCheckoutConfigurationError,
    StripeNotConfiguredError,
    construct_webhook_event,
    create_checkout_session,
    create_portal_session,
    handle_webhook_event,
)
from cps_backend.services.tiers import Tier, tier_config
from cps_backend.utils.logging_setup import logger

router = APIRouter(prefix="/billing", tags=["billing"])


@router.post("/create-checkout-session", response_model=CheckoutSessionResponse)
def create_checkout(
    body: CheckoutSessionRequest,
    request: Request,
    ctx: ApiKeyContext = Depends(get_api_key_context),
) -> CheckoutSessionResponse:
    if body.tier == Tier.FREE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The free tier has no checkout — it's the default, not "
            "a purchasable plan.",
        )
    try:
        url = create_checkout_session(
            tenant_id=ctx.tenant_id,
            tier=body.tier,
            customer_email=body.customer_email,
            request_base_url=str(request.base_url),
        )
    except StripeNotConfiguredError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)
        )
    except StripeCheckoutConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Checkout is temporarily unavailable due to a configuration issue.",
        ) from None
    return CheckoutSessionResponse(checkout_url=url)


@router.post("/create-portal-session", response_model=PortalSessionResponse)
def create_portal(
    request: Request,
    ctx: ApiKeyContext = Depends(get_api_key_context),
) -> PortalSessionResponse:
    record = get_subscription(ctx.tenant_id)
    if record is None or not record.stripe_customer_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No Stripe customer on file for this tenant yet — "
            "there's nothing to manage until you've subscribed at least "
            "once via checkout.",
        )
    try:
        url = create_portal_session(
            record.stripe_customer_id, request_base_url=str(request.base_url),
        )
    except StripeNotConfiguredError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)
        )
    except StripeCheckoutConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Billing portal is temporarily unavailable due to a configuration issue.",
        ) from None
    return PortalSessionResponse(portal_url=url)


@router.get("/status", response_model=SubscriptionStatusResponse)
def billing_status(
    ctx: ApiKeyContext = Depends(get_api_key_context),
) -> SubscriptionStatusResponse:
    record = get_subscription(ctx.tenant_id)
    cfg = tier_config(ctx.tier)

    return SubscriptionStatusResponse(
        tenant_id=ctx.tenant_id,
        tier=ctx.tier,
        display_name=cfg.display_name,
        status=record.status if record else "free",
        rate_limit_per_minute=cfg.rate_limit_per_minute,
        allowed_modules=sorted(cfg.allowed_modules),
        monthly_price_usd=cfg.monthly_price_usd,
        current_period_end=record.current_period_end if record else None,
        has_stripe_customer=bool(record and record.stripe_customer_id),
    )


@router.post("/webhook", include_in_schema=False)
async def stripe_webhook(request: Request) -> dict:
    """Stripe calls this endpoint directly — it is NOT protected by our
    own X-API-Key auth (Stripe doesn't send one). It is instead protected
    by Stripe's webhook signature, verified inside construct_webhook_event.
    Never remove that verification step."""
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")

    try:
        event = construct_webhook_event(payload, sig_header)
    except stripe.SignatureVerificationError:
        logger.warning("stripe webhook signature verification failed")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid signature."
        ) from None
    except StripeNotConfiguredError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stripe webhook is temporarily unavailable.",
        ) from None
    except (ValueError, TypeError, AttributeError):
        # Includes invalid JSON and UTF-8. Do not log the body or exception.
        logger.warning("stripe webhook payload is invalid")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook payload."
        ) from None

    try:
        handle_webhook_event(event)
    except ValueError:
        logger.warning("stripe webhook checkout payload is invalid")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook payload."
        ) from None
    except (ClearCheckUnknownCheckError, clearcheck_store.ClearCheckStoreError, BillingStoreError):
        logger.warning("clearcheck webhook processing temporarily unavailable")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook processing is temporarily unavailable.",
        ) from None
    return {"received": True}
