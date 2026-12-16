"""Exercise the mounted emergence endpoint using real X-API-Key authentication."""
import pytest
from fastapi import status

from cps_backend.services.auth import resolve_api_key
from cps_backend.services.tiers import Tier, module_allowed, tier_config
from emergence.api import routes as engine_routes


@pytest.fixture
def telemetry_payload():
    """One transient and two absorbing states, with an analytically known result."""
    return {
        "telemetry": {
            "states": [
                {"name": "active", "is_absorbing": False},
                {"name": "success", "is_absorbing": True},
                {"name": "failure", "is_absorbing": True},
            ],
            "transition_counts": {
                "active": {"active": 5, "success": 3, "failure": 2},
            },
            "start_state": "active",
        }
    }


@pytest.mark.parametrize(
    ("tier", "allowed"),
    [(Tier.FREE, False), (Tier.PRO, True), (Tier.ENTERPRISE, True)],
)
def test_emergence_tier_policy(tier, allowed):
    assert module_allowed(tier, "emergence") is allowed
    assert tier_config(Tier.PRO).allowed_modules == frozenset(
        {"auto", "housing", "aggregate", "emergence"}
    )
    assert tier_config(Tier.FREE).allowed_modules == frozenset({"auto"})
    assert tier_config(Tier.ENTERPRISE).allowed_modules == frozenset({"*"})


def test_free_api_key_is_forbidden_before_engine_runs(
    client, telemetry_payload, monkeypatch
):
    assert resolve_api_key("test-free-key").tier is Tier.FREE

    def must_not_run(*args, **kwargs):
        raise AssertionError("The engine must not run for a forbidden Free caller")

    monkeypatch.setattr(engine_routes, "compute_absorption", must_not_run)
    response = client.post(
        "/emergence/assess",
        headers={"X-API-Key": "test-free-key"},
        json=telemetry_payload,
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json() == {
        "detail": "Your subscription tier does not allow access to the emergence module."
    }


def test_pro_api_key_returns_absorbing_markov_chain_assessment(client, telemetry_payload):
    assert resolve_api_key("test-pro-key").tier is Tier.PRO
    response = client.post(
        "/emergence/assess",
        headers={"X-API-Key": "test-pro-key"},
        json=telemetry_payload,
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()

    # Q = [[0.5]], R = [[0.3, 0.2]], N = (I-Q)^-1 = [[2]].
    # B = N R = [[0.6, 0.4]]; N 1 = [2] steps to absorption.
    prediction = body["prediction"]
    assert prediction["regime_probabilities"] == pytest.approx(
        {"success": 0.6, "failure": 0.4}
    )
    assert sum(prediction["regime_probabilities"].values()) == pytest.approx(1.0)
    assert prediction["expected_steps_to_absorption"] == pytest.approx(2.0)
    assert prediction["confidence_interval"] is None
    assert body["detection"] == {
        "closest_regime": "collapse_risk",
        "distance": 0.3367,
        "confidence": "moderate",
        "all_distances": {
            "healthy_growth": 0.5809,
            "stagnation": 0.4062,
            "collapse_risk": 0.3367,
            "chaotic": 0.4528,
        },
    }
    assert body["governance"] == []
    assert body["notes"] == []
    assert response.headers["X-Request-ID"]


def test_enterprise_wildcard_allows_emergence(client, telemetry_payload):
    assert resolve_api_key("test-enterprise-key").tier is Tier.ENTERPRISE
    response = client.post(
        "/emergence/assess",
        headers={"X-API-Key": "test-enterprise-key"},
        json=telemetry_payload,
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["prediction"]["regime_probabilities"] == pytest.approx(
        {"success": 0.6, "failure": 0.4}
    )


@pytest.mark.parametrize(
    ("headers", "detail"),
    [
        ({}, "Missing X-API-Key header."),
        ({"X-API-Key": "invalid-key"}, "Invalid or unrecognized API key."),
    ],
    ids=["missing-key", "invalid-key"],
)
def test_missing_or_invalid_api_key_is_unauthorized(
    client, telemetry_payload, headers, detail
):
    response = client.post("/emergence/assess", headers=headers, json=telemetry_payload)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize("subscription_status", ["past_due", "canceled"])
def test_inactive_pro_subscription_is_forbidden(
    client, telemetry_payload, configure_subscription, subscription_status
):
    configure_subscription("test-pro-key", Tier.PRO, status=subscription_status)
    assert resolve_api_key("test-pro-key").tier is Tier.FREE
    response = client.post(
        "/emergence/assess",
        headers={"X-API-Key": "test-pro-key"},
        json=telemetry_payload,
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_tier_is_resolved_again_after_subscription_downgrade(
    client, telemetry_payload, configure_subscription
):
    headers = {"X-API-Key": "test-pro-key"}
    assert client.post(
        "/emergence/assess", headers=headers, json=telemetry_payload
    ).status_code == status.HTTP_200_OK
    configure_subscription("test-pro-key", Tier.PRO, status="past_due")
    assert client.post(
        "/emergence/assess", headers=headers, json=telemetry_payload
    ).status_code == status.HTTP_403_FORBIDDEN


def test_emergence_and_existing_routers_are_mounted(client):
    response = client.get("/openapi.json")
    assert response.status_code == status.HTTP_200_OK
    paths = response.json()["paths"]
    assert "/emergence/assess" in paths
    assert "post" in paths["/emergence/assess"]
    assert "/emergence/emergence/assess" not in paths
    assert "/risk/auto" in paths
    assert any(path.startswith("/billing/") for path in paths)
