"""Stripe key compatibility is classification only, never payment authority."""
import pytest
import stripe

from cps_backend.config import settings
from cps_backend.services import stripe_service


@pytest.fixture(autouse=True)
def restore_key_and_environment():
    original_key, original_environment = settings.stripe_secret_key, settings.environment
    original_opt_in = settings.allow_stripe_test_mode
    original_sdk = stripe.api_key
    yield
    object.__setattr__(settings, "stripe_secret_key", original_key)
    object.__setattr__(settings, "environment", original_environment)
    object.__setattr__(settings, "allow_stripe_test_mode", original_opt_in)
    stripe.api_key = original_sdk


@pytest.mark.parametrize("prefix,expected", [
    ("sk_live_", True), ("rk_live_", True),
    ("sk_test_", False), ("rk_test_", False),
])
def test_documented_server_keys_preserve_sdk_and_mode(prefix, expected, caplog):
    key = prefix + "synthetic_local_compatibility_only"
    object.__setattr__(settings, "stripe_secret_key", key)
    object.__setattr__(settings, "environment", "development")
    assert stripe_service._consumer_environment() is expected
    assert stripe.api_key == key
    assert key not in caplog.text


@pytest.mark.parametrize("prefix", ["sk_test_", "rk_test_", "pk_live_", "pk_test_", "unknown_"])
def test_production_rejects_test_publishable_unknown_without_exposure(prefix, caplog):
    key = prefix + "synthetic_local_compatibility_only"
    object.__setattr__(settings, "stripe_secret_key", key)
    object.__setattr__(settings, "environment", "production")
    with pytest.raises(stripe_service.StripeCheckoutConfigurationError) as error:
        stripe_service._consumer_environment()
    assert key not in str(error.value) + caplog.text


@pytest.mark.parametrize("prefix", ["pk_live_", "pk_test_", "price_", "unknown_"])
def test_sandbox_opt_in_does_not_accept_non_server_keys(prefix):
    object.__setattr__(settings, "stripe_secret_key", prefix + "local_fixture")
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "allow_stripe_test_mode", True)
    with pytest.raises(stripe_service.StripeCheckoutConfigurationError):
        stripe_service._consumer_environment()


def test_sandbox_opt_in_requires_explicit_boolean(monkeypatch):
    from cps_backend.config import Settings

    monkeypatch.setenv("CPS_ALLOW_STRIPE_TEST_MODE", "true")
    assert Settings().allow_stripe_test_mode is True
    monkeypatch.setenv("CPS_ALLOW_STRIPE_TEST_MODE", "false")
    assert Settings().allow_stripe_test_mode is False
    monkeypatch.setenv("CPS_ALLOW_STRIPE_TEST_MODE", "invalid")
    with pytest.raises(ValueError, match="CPS_ALLOW_STRIPE_TEST_MODE"):
        Settings()
