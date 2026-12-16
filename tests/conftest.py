"""Integration fixtures: real auth/tier resolution, temporary subscription data."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from cps_backend import config
from cps_backend.main import app
from cps_backend.services import auth, billing_store, rate_limit
from cps_backend.services.billing_store import SubscriptionRecord, upsert_subscription
from cps_backend.services.tiers import Tier


FREE_KEY = "test-free-key"
PRO_KEY = "test-pro-key"
ENTERPRISE_KEY = "test-enterprise-key"


@pytest.fixture
def configure_subscription():
    """Return a helper that writes a subscription using the production store API."""
    def configure(api_key: str, tier: Tier, status: str = "active") -> None:
        upsert_subscription(
            SubscriptionRecord(
                tenant_id=f"tenant:{api_key}",
                stripe_customer_id="cus_test_only",
                stripe_subscription_id="sub_test_only",
                tier=tier.value,
                status=status,
                current_period_end=None,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
        )

    return configure


@pytest.fixture
def client(tmp_path, monkeypatch, configure_subscription):
    test_settings = replace(
        config.settings,
        require_auth=True,
        rate_limit_enabled=True,
        valid_api_keys=[FREE_KEY, PRO_KEY, ENTERPRISE_KEY],
        billing_store_path=str(tmp_path / "subscriptions.json"),
    )
    # These modules hold their own references to the immutable settings object.
    for module in (config, auth, billing_store, rate_limit):
        monkeypatch.setattr(module, "settings", test_settings)
    monkeypatch.setattr(rate_limit, "_request_log", type(rate_limit._request_log)(rate_limit._request_log.default_factory))

    # Free intentionally has no subscription; effective_tier resolves it to FREE.
    configure_subscription(PRO_KEY, Tier.PRO)
    configure_subscription(ENTERPRISE_KEY, Tier.ENTERPRISE)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def telemetry_payload():
    return {
        "telemetry": {
            "states": [
                {"name": "active", "is_absorbing": False},
                {"name": "success", "is_absorbing": True},
                {"name": "failure", "is_absorbing": True},
            ],
            "transition_counts": {"active": {"active": 5, "success": 3, "failure": 2}},
            "start_state": "active",
        }
    }
