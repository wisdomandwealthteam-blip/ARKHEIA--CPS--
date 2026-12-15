"""Minimal anonymous inquiry contract; never accept account/payment data."""
from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

INQUIRY_PATH = "/api/pilot/inquiries"
# Accommodates even fully escaped Unicode at the field limits, while bounding
# JSON whitespace/transport overhead before any request body is buffered.
MAX_BODY_BYTES = 16_384
_ACCOUNT_DIGITS = re.compile(r"\d(?:[\s()./+\-\u2010-\u2015]*\d){11,}")
_LOCAL_EMAIL = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.\-]+")
_DOMAIN_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?")


def _email_valid(value: str) -> bool:
    if value.count("@") != 1 or not value.isascii():
        return False
    local, domain = value.split("@")
    labels = domain.split(".")
    return bool(
        0 < len(local) <= 64 and _LOCAL_EMAIL.fullmatch(local)
        and not local.startswith(".") and not local.endswith(".") and ".." not in local
        and len(domain) <= 253 and len(labels) >= 2
        and all(_DOMAIN_LABEL.fullmatch(label) for label in labels)
        and (re.fullmatch(r"[A-Za-z]{2,63}", labels[-1])
             or labels[-1].lower().startswith("xn--"))
    )


class PilotInquiry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str = Field(min_length=1, max_length=100)
    work_email: str = Field(min_length=1, max_length=254)
    workflow_note: str = Field(min_length=1, max_length=1000)

    @field_validator("name", "work_email", "workflow_note", mode="before")
    @classmethod
    def clean_text(cls, value, info):
        if not isinstance(value, str):
            return value  # Strict string validation rejects numbers/containers.
        for index, char in enumerate(value):
            if info.field_name == "workflow_note" and (
                char == "\n" or (char == "\r" and value[index:index + 2] == "\r\n")
            ):
                continue
            if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}:
                raise ValueError("Unsafe control character")
        value = value.strip()
        if _ACCOUNT_DIGITS.search(value):
            raise ValueError("Account or card data is not accepted")
        return value

    @field_validator("work_email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        if not _email_valid(value):
            raise ValueError("Invalid email address")
        return value


class PilotInquiryReceipt(BaseModel):
    status: Literal["received"] = "received"
    inquiry_id: str = Field(pattern=r"^inq_[0-9a-f]{32}$")
