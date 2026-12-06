"""Bounded consumer request/response contracts; raw inputs never enter storage."""
from __future__ import annotations

import re
from datetime import date
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def safe_text(value: str) -> str:
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value) or not value.strip():
        raise ValueError("Invalid text")
    return value


def validate_email(value: str | None) -> str | None:
    if value is not None and (len(value) > 254 or not re.fullmatch(r"[^\s@\x00-\x1f\x7f-\x9f]+@[^\s@\x00-\x1f\x7f-\x9f]+\.[^\s@\x00-\x1f\x7f-\x9f]+", value)):
        raise ValueError("Invalid email address")
    return value


class AccountStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    PAID = "paid"
    CHARGED_OFF = "charged_off"
    IN_COLLECTION = "in_collection"
    DISPUTED = "disputed"


class ClearCheckAccountEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_number: str = Field(min_length=1, max_length=64)
    creditor_name: str = Field(min_length=1, max_length=128)
    status: AccountStatus
    date_opened: date
    date_closed: date | None = None
    date_of_last_activity: date | None = None
    reported_balance: float = Field(strict=True, ge=0, le=1_000_000_000, allow_inf_nan=False)
    reported_past_due: float = Field(default=0, strict=True, ge=0, le=1_000_000_000, allow_inf_nan=False)
    credit_limit: float | None = Field(default=None, strict=True, ge=0, le=1_000_000_000, allow_inf_nan=False)

    _safe_text = field_validator("account_number", "creditor_name")(safe_text)


class ClearCheckPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consumer_name: str = Field(min_length=1, max_length=128)
    consumer_email: str | None = Field(default=None, max_length=254)
    ssn_last4: str | None = Field(default=None, pattern=r"^[0-9]{4}$", min_length=4, max_length=4)
    jurisdiction: str = Field(default="US", min_length=2, max_length=6, pattern=r"^[A-Za-z]{2}(?:-[A-Za-z0-9]{1,3})?$")
    report_date: date
    accounts: list[ClearCheckAccountEntry] = Field(min_length=1, max_length=100)

    _safe_name = field_validator("consumer_name")(safe_text)
    _email = field_validator("consumer_email")(validate_email)

    @field_validator("jurisdiction")
    @classmethod
    def normalize_jurisdiction(cls, value: str) -> str:
        return value.upper()


class Finding(BaseModel):
    code: str
    severity: str
    account_ref: str
    field: str
    description: str


class ClearCheckPreviewResponse(BaseModel):
    check_id: str
    findings_count: int
    redacted_summary: list[str]
    jurisdiction: str
    jurisdiction_metadata: dict[str, Any]
    notice: str
    unlock_required: bool


class ClearCheckReportResponse(BaseModel):
    check_id: str
    unlocked: bool
    findings_count: int
    findings: list[Finding]
    jurisdiction: str
    jurisdiction_metadata: dict[str, Any]
    notice: str


class ClearCheckCheckoutRequest(BaseModel):
    """single_report requires check_id; trial_7d may omit it entirely."""
    model_config = ConfigDict(extra="forbid", json_schema_extra={"allOf": [{
        "if": {"properties": {"plan": {"const": "single_report"}}},
        "then": {"required": ["check_id"], "properties": {"check_id": {"type": "string", "minLength": 1}}},
    }]})
    check_id: str | None = Field(default=None, strict=True, min_length=1, max_length=128,
        description="Required, nonblank own report ID for single_report; optional for trial_7d.")
    customer_email: str | None = Field(default=None, max_length=254)
    plan: Literal["single_report", "trial_7d"] = "single_report"
    _email = field_validator("customer_email")(validate_email)

    @field_validator("check_id")
    @classmethod
    def check_identifier(cls, value: str | None) -> str | None:
        return safe_text(value) if value is not None else None

    @model_validator(mode="after")
    def require_single_report_check(self):
        if self.plan == "single_report" and self.check_id is None:
            raise ValueError("single_report requires check_id")
        return self


class ClearCheckCheckoutResponse(BaseModel):
    checkout_url: str
    url: str | None = None


class OwnerSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OwnerSessionResponse(BaseModel):
    owner_token: str


class ConsumerOrder(BaseModel):
    order_id: str
    check_id: str | None
    plan: Literal["single_report", "trial_7d"]
    status: Literal["pending", "paid", "canceled"]
    amount_cents: int
    currency: str
    created_at: str


class ConsumerOrdersResponse(BaseModel):
    orders: list[ConsumerOrder]
