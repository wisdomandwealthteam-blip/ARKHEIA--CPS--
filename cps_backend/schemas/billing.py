"""Billing contracts. Stripe session IDs are exchanged in bodies, never auth."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator
from cps_backend.schemas.clearcheck import validate_email
from cps_backend.services.tiers import Tier


class CheckoutSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tier: Tier
    customer_email: str | None = Field(default=None, max_length=254)
    _email = field_validator("customer_email")(validate_email)


class CheckoutSessionResponse(BaseModel):
    checkout_url: str


class PortalSessionResponse(BaseModel):
    portal_url: str


class SubscriptionStatusResponse(BaseModel):
    tenant_id: str
    tier: Tier
    display_name: str
    status: str
    rate_limit_per_minute: int
    allowed_modules: list[str]
    monthly_price_usd: float | None
    current_period_end: str | None
    has_stripe_customer: bool


class TrialStatusResponse(BaseModel):
    trial_active: bool
    trial_expires_at: int | None
    has_recurring_subscription: bool = False


class TrialExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(strict=True, min_length=24, max_length=255,
        pattern=r"^cs_(?:test|live)_[A-Za-z0-9]{16,}$")


class TrialPortalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TrialPortalResponse(BaseModel):
    url: str
    portal_url: str
