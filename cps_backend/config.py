"""Environment configuration with fail-closed production security defaults.

Enterprise API keys are optional: absent keys disable enterprise auth, not the
independent owner-capability consumer service. Explicit invalid values never
silently enable development behavior. Error messages do not echo env values.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from cps_backend.product_metadata import PRODUCT_TITLE

DEVELOPMENT_API_KEY = "demo-key-local-dev"
FRONTEND_ORIGIN = "https://ericscott.ai"
PRODUCTION_FRONTEND_ORIGINS = (FRONTEND_ORIGIN, "https://www.ericscott.ai")
CORS_FRONTEND_ORIGINS = (
    "https://arkheia-cps-web.onrender.com",
    "https://fairnes.netlify.app",
    *PRODUCTION_FRONTEND_ORIGINS,
)


def _render_production() -> bool:
    return (os.environ.get("RENDER", "").strip().lower() == "true"
            or any(os.environ.get(k, "").strip() for k in ("RENDER_SERVICE_ID", "RENDER_INSTANCE_ID")))


def _environment() -> str:
    value = os.environ.get("CPS_ENV", "development").strip().lower()
    if _render_production() or value in {"production", "prod"}:
        return "production"
    if not value:
        raise ValueError("CPS_ENV must not be blank")
    return value


def _clearcheck_price_cents() -> int | None:
    """Preserve valid integer settings; defer invalid configuration to checkout."""
    value = os.environ.get("CPS_CLEARCHECK_PRICE_CENTS", "999").strip()
    if not re.fullmatch(r"[+-]?[0-9]+", value):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    normalized = val.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be an explicit boolean")


def _env_list(name: str, default: list[str]) -> list[str]:
    val = os.environ.get(name)
    if val is None or not val.strip():
        return list(default)
    return [v.strip() for v in val.strip().split(",") if v.strip()]


def _valid_origin(value: str, *, production: bool = False) -> bool:
    if (not value or len(value) > 2048 or "\\" in value
            or any(c.isspace() or ord(c) < 32 or ord(c) >= 127 for c in value)):
        return False
    try:
        p = urlsplit(value)
        if (p.scheme not in ({"https"} if production else {"https", "http"})
                or not p.hostname or p.username is not None or p.password is not None
                or p.path or p.query or p.fragment or "?" in value or "#" in value
                or p.netloc.endswith(":") or "%" in p.netloc
                or value != f"{p.scheme}://{p.netloc}"):
            return False
        _ = p.port
        host = p.hostname
        if ":" in host:
            import ipaddress
            ipaddress.IPv6Address(host)
        elif not (len(host) <= 253 and all(re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in host.split("."))):
            return False
        return True
    except ValueError:
        return False


def _allowed_origins() -> list[str]:
    raw = os.environ.get("CPS_ALLOWED_ORIGINS")
    if raw is not None and raw.strip() and any(not o.strip() for o in raw.split(",")):
        raise ValueError("CPS_ALLOWED_ORIGINS must contain exact valid web origins")
    origins = _env_list("CPS_ALLOWED_ORIGINS", list(CORS_FRONTEND_ORIGINS))
    if len(origins) > 32 or any(not _valid_origin(o, production=_environment() == "production") for o in origins):
        raise ValueError("CPS_ALLOWED_ORIGINS must contain exact valid web origins")
    # Keep all approved frontends alongside explicitly configured origins.
    return list(dict.fromkeys([*origins, *CORS_FRONTEND_ORIGINS]))


def _api_keys() -> list[str]:
    raw = os.environ.get("CPS_API_KEYS")
    if raw is None:
        return [] if _environment() == "production" else [DEVELOPMENT_API_KEY]
    keys = [value.strip() for value in raw.split(",")]
    if (not keys or len(keys) > 64 or any(not k or len(k) > 512 or any(
            c.isspace() or ord(c) < 32 or ord(c) >= 127 for c in k) for k in keys)):
        raise ValueError("CPS_API_KEYS contains invalid or empty entries")
    if _environment() == "production" and any(k == DEVELOPMENT_API_KEY or len(k) < 32 for k in keys):
        raise ValueError("CPS_API_KEYS requires non-development production credentials")
    return list(dict.fromkeys(keys))


@dataclass(frozen=True)
class Settings:
    app_name: str = PRODUCT_TITLE
    environment: str = field(default_factory=_environment)
    log_level: str = os.environ.get("CPS_LOG_LEVEL", "INFO")
    allowed_origins: list[str] = field(default_factory=_allowed_origins)
    require_auth: bool = field(default_factory=lambda: _env_bool("CPS_REQUIRE_AUTH", False))
    valid_api_keys: list[str] = field(default_factory=_api_keys)

    rate_limit_enabled: bool = _env_bool("CPS_RATE_LIMIT_ENABLED", True)
    rate_limit_per_minute_free: int = int(os.environ.get("CPS_RATE_LIMIT_FREE", "30"))
    rate_limit_per_minute_paid: int = int(os.environ.get("CPS_RATE_LIMIT_PAID", "600"))

    stripe_secret_key: str = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    stripe_webhook_secret: str = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
    stripe_price_id_pro: str = os.environ.get("STRIPE_PRICE_ID_PRO", "")
    stripe_price_id_enterprise: str = os.environ.get("STRIPE_PRICE_ID_ENTERPRISE", "")
    allow_stripe_test_mode: bool = field(default_factory=lambda: _env_bool("CPS_ALLOW_STRIPE_TEST_MODE", False))

    # Production never uses request Host or Render's API origin for payments.
    # None remains distinguishable from explicit invalid values in development.
    public_base_url: str | None = field(default_factory=lambda: os.environ.get("PUBLIC_BASE_URL"))
    render_external_url: str | None = field(default_factory=lambda: os.environ.get("RENDER_EXTERNAL_URL"))
    frontend_base_url: str = os.environ.get("CPS_FRONTEND_BASE_URL", "http://localhost:5173").strip()

    billing_store_path: str = os.environ.get("CPS_BILLING_STORE_PATH", "data/subscriptions.json")
    clearcheck_store_path: str = os.environ.get("CPS_CLEARCHECK_STORE_PATH", "data/clearcheck_checks.json")
    pilot_inquiry_store_path: str = field(default_factory=lambda: os.environ.get(
        "CPS_PILOT_INQUIRY_STORE_PATH", "data/pilot_inquiries.json"))
    clearcheck_price_cents: int | None = field(default_factory=_clearcheck_price_cents)

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in {"production", "prod"} or _render_production()

    def __post_init__(self) -> None:
        if type(self.require_auth) is not bool:
            raise ValueError("CPS_REQUIRE_AUTH must be an explicit boolean")
        if self.is_production:
            object.__setattr__(self, "require_auth", True)
            if any(not isinstance(k, str) or not k.strip() or k == DEVELOPMENT_API_KEY or len(k) < 32
                   for k in self.valid_api_keys):
                raise ValueError("CPS_API_KEYS requires non-development production credentials")
            value = FRONTEND_ORIGIN if self.public_base_url is None else self.public_base_url
            if value not in PRODUCTION_FRONTEND_ORIGINS:
                raise ValueError("PUBLIC_BASE_URL must be an approved HTTPS storefront origin")
            object.__setattr__(self, "public_base_url", value)
        if any(not _valid_origin(o, production=self.is_production) for o in self.allowed_origins):
            raise ValueError("CPS_ALLOWED_ORIGINS must contain exact valid web origins")
        if self.is_production and not set(CORS_FRONTEND_ORIGINS).issubset(self.allowed_origins):
            raise ValueError("CPS_ALLOWED_ORIGINS must include the approved frontend origins")


settings = Settings()
