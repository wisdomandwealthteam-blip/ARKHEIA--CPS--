"""
Unit tests for cps_backend/webhooks.py.

* No network I/O: the single transport seam `webhooks._post_json` is monkeypatched.
* No pytest-asyncio dependency: coroutines are driven with asyncio.run().
* Env is isolated per test via monkeypatch, so existing tests are unaffected.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json

import pytest

from cps_backend import webhooks

ENV_VARS = (
    "ARKHEIA_WEBHOOK_URL",
    "ARKHEIA_WEBHOOK_SECRET",
    "RESEND_API_KEY",
    "ARKHEIA_ALERT_TO_EMAIL",
    "ARKHEIA_ALERT_FROM_EMAIL",
    "ARKHEIA_HTTP_TIMEOUT_SECONDS",
)

SAMPLE = {
    "inquiry_id": "inq_test123",
    "name": "Ada Lovelace",
    "work_email": "ada@example.com",
    "workflow_note": "Contract intake for 40 vendor MSAs a month.\nNeeds audit trail.",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


class Recorder:
    """Stand-in for webhooks._post_json that records calls and returns a status."""

    def __init__(self, status: int = 200, exc: Exception | None = None):
        self.status = status
        self.exc = exc
        self.calls: list[dict] = []

    async def __call__(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": body, "headers": dict(headers), "timeout": timeout})
        if self.exc is not None:
            raise self.exc
        return self.status


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# Signature
# --------------------------------------------------------------------------- #
def test_compute_signature_matches_independent_hmac():
    secret, body = "s3cr3t", b'{"a":1}'
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert webhooks.compute_signature(secret, body) == f"sha256={expected}"


def test_compute_signature_known_vector():
    # RFC 4231 test case 2
    sig = webhooks.compute_signature("Jefe", b"what do ya want for nothing?")
    assert sig == "sha256=5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"


def test_signature_changes_with_body_and_secret():
    a = webhooks.compute_signature("k1", b"x")
    assert a != webhooks.compute_signature("k2", b"x")
    assert a != webhooks.compute_signature("k1", b"y")


def test_canonical_json_is_order_independent_and_compact():
    one = webhooks.canonical_json({"b": 2, "a": {"d": 4, "c": 3}})
    two = webhooks.canonical_json({"a": {"c": 3, "d": 4}, "b": 2})
    assert one == two == b'{"a":{"c":3,"d":4},"b":2}'


# --------------------------------------------------------------------------- #
# Empty-env no-op
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "env",
    [
        {},
        {"ARKHEIA_WEBHOOK_URL": "https://hook.example"},
        {"ARKHEIA_WEBHOOK_SECRET": "s"},
        {"ARKHEIA_WEBHOOK_URL": "   ", "ARKHEIA_WEBHOOK_SECRET": "s"},
    ],
)
def test_emit_event_noop_without_config(monkeypatch, env):
    rec = Recorder()
    monkeypatch.setattr(webhooks, "_post_json", rec)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert run(webhooks.emit_event("pilot.inquiry.created", "inq_x", SAMPLE)) is False
    assert rec.calls == []


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"RESEND_API_KEY": "re_x"},
        {"ARKHEIA_ALERT_TO_EMAIL": "ops@example.com"},
        {"RESEND_API_KEY": "re_x", "ARKHEIA_ALERT_TO_EMAIL": " , "},
    ],
)
def test_send_gmail_alert_noop_without_config(monkeypatch, env):
    rec = Recorder()
    monkeypatch.setattr(webhooks, "_post_json", rec)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert run(webhooks.send_gmail_alert("pilot.inquiry.created", "inq_x", SAMPLE)) is False
    assert rec.calls == []


def test_notify_all_noop_without_config(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(webhooks, "_post_json", rec)
    assert run(webhooks.notify_all("pilot.inquiry.created", "inq_x", SAMPLE)) == {
        "webhook": False,
        "email": False,
    }
    assert rec.calls == []


# --------------------------------------------------------------------------- #
# Mocked webhook delivery
# --------------------------------------------------------------------------- #
def _configure_webhook(monkeypatch, secret="whsec_test"):
    monkeypatch.setenv("ARKHEIA_WEBHOOK_URL", "https://hook.example/arkheia")
    monkeypatch.setenv("ARKHEIA_WEBHOOK_SECRET", secret)
    return secret


def test_emit_event_delivers_signed_envelope(monkeypatch):
    secret = _configure_webhook(monkeypatch)
    rec = Recorder(status=202)  # Power Automate HTTP triggers typically answer 202
    monkeypatch.setattr(webhooks, "_post_json", rec)

    assert run(webhooks.emit_event("pilot.inquiry.created", "inq_test123", SAMPLE)) is True
    assert len(rec.calls) == 1
    call = rec.calls[0]
    assert call["url"] == "https://hook.example/arkheia"

    envelope = json.loads(call["body"])
    assert envelope == {
        "schema": "arkheia.event.v1",
        "event_type": "pilot.inquiry.created",
        "receipt_id": "inq_test123",
        "timestamp": envelope["timestamp"],
        "data": SAMPLE,
    }
    assert envelope["timestamp"].endswith("Z")

    h = call["headers"]
    assert h["Content-Type"].startswith("application/json")
    assert h["X-Arkheia-Event"] == "pilot.inquiry.created"
    assert h["X-Arkheia-Receipt"] == "inq_test123"
    assert h["X-Arkheia-Timestamp"] == envelope["timestamp"]

    # Receiver-side verification over the raw body bytes
    expected = "sha256=" + hmac.new(secret.encode(), call["body"], hashlib.sha256).hexdigest()
    assert hmac.compare_digest(h["X-Arkheia-Signature"], expected)
    # Body is canonical, so re-serializing the parsed envelope reproduces the signed bytes
    assert webhooks.canonical_json(envelope) == call["body"]


def test_emit_event_returns_false_on_non_2xx(monkeypatch):
    _configure_webhook(monkeypatch)
    monkeypatch.setattr(webhooks, "_post_json", Recorder(status=500))
    assert run(webhooks.emit_event("pilot.inquiry.created", "inq_x", SAMPLE)) is False


def test_emit_event_never_raises_on_transport_error(monkeypatch):
    _configure_webhook(monkeypatch)
    monkeypatch.setattr(webhooks, "_post_json", Recorder(exc=TimeoutError("boom")))
    assert run(webhooks.emit_event("pilot.inquiry.created", "inq_x", SAMPLE)) is False


def test_emit_event_never_raises_on_bad_data(monkeypatch):
    _configure_webhook(monkeypatch)
    monkeypatch.setattr(webhooks, "_post_json", Recorder())
    # Non-JSON-native values are stringified, not raised
    assert run(webhooks.emit_event("e", "inq_x", {"obj": object()})) is True
    # data=None is tolerated
    assert run(webhooks.emit_event("e", "inq_x", None)) is True


def test_secret_not_leaked_in_body_or_headers(monkeypatch):
    secret = _configure_webhook(monkeypatch, secret="SUPER_SECRET_VALUE")
    rec = Recorder()
    monkeypatch.setattr(webhooks, "_post_json", rec)
    run(webhooks.emit_event("e", "inq_x", SAMPLE))
    call = rec.calls[0]
    assert secret.encode() not in call["body"]
    assert all(secret not in v for v in call["headers"].values())


# --------------------------------------------------------------------------- #
# Mocked Resend delivery
# --------------------------------------------------------------------------- #
def _configure_email(monkeypatch, to="ops@example.com"):
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setenv("ARKHEIA_ALERT_TO_EMAIL", to)


def test_send_gmail_alert_posts_to_resend_with_default_from(monkeypatch):
    _configure_email(monkeypatch)
    rec = Recorder(status=200)
    monkeypatch.setattr(webhooks, "_post_json", rec)

    assert run(webhooks.send_gmail_alert("pilot.inquiry.created", "inq_test123", SAMPLE)) is True
    call = rec.calls[0]
    assert call["url"] == "https://api.resend.com/emails"
    assert call["headers"]["Authorization"] == "Bearer re_test_key"
    assert call["headers"]["Idempotency-Key"] == "pilot.inquiry.created:inq_test123"

    payload = json.loads(call["body"])
    assert payload["from"] == "ARKHEIA Intake <onboarding@resend.dev>"
    assert payload["to"] == ["ops@example.com"]
    assert payload["reply_to"] == "ada@example.com"
    assert "inq_test123" in payload["subject"]
    assert "html" not in payload
    text = payload["text"]
    for fragment in ("pilot.inquiry.created", "inq_test123", "Ada Lovelace", "ada@example.com", "Needs audit trail."):
        assert fragment in text


def test_send_gmail_alert_custom_from_and_multiple_recipients(monkeypatch):
    _configure_email(monkeypatch, to="a@example.com, b@example.com")
    monkeypatch.setenv("ARKHEIA_ALERT_FROM_EMAIL", "ARKHEIA <alerts@arkheia.example>")
    rec = Recorder()
    monkeypatch.setattr(webhooks, "_post_json", rec)
    assert run(webhooks.send_gmail_alert("e", "inq_x", SAMPLE)) is True
    payload = json.loads(rec.calls[0]["body"])
    assert payload["from"] == "ARKHEIA <alerts@arkheia.example>"
    assert payload["to"] == ["a@example.com", "b@example.com"]


def test_send_gmail_alert_false_on_resend_error(monkeypatch):
    _configure_email(monkeypatch)
    monkeypatch.setattr(webhooks, "_post_json", Recorder(status=403))
    assert run(webhooks.send_gmail_alert("e", "inq_x", SAMPLE)) is False


def test_send_gmail_alert_never_raises(monkeypatch):
    _configure_email(monkeypatch)
    monkeypatch.setattr(webhooks, "_post_json", Recorder(exc=OSError("dns")))
    assert run(webhooks.send_gmail_alert("e", "inq_x", SAMPLE)) is False


# --------------------------------------------------------------------------- #
# Fan-out
# --------------------------------------------------------------------------- #
def test_notify_all_delivers_both_channels(monkeypatch):
    _configure_webhook(monkeypatch)
    _configure_email(monkeypatch)
    rec = Recorder()
    monkeypatch.setattr(webhooks, "_post_json", rec)
    assert run(webhooks.notify_all("pilot.inquiry.created", "inq_x", SAMPLE)) == {
        "webhook": True,
        "email": True,
    }
    assert sorted(c["url"] for c in rec.calls) == [
        "https://api.resend.com/emails",
        "https://hook.example/arkheia",
    ]


def test_notify_all_isolates_channel_failures(monkeypatch):
    _configure_webhook(monkeypatch)
    _configure_email(monkeypatch)

    async def flaky(url, body, headers, timeout):
        if "resend" in url:
            raise ConnectionError("resend down")
        return 200

    monkeypatch.setattr(webhooks, "_post_json", flaky)
    assert run(webhooks.notify_all("e", "inq_x", SAMPLE)) == {"webhook": True, "email": False}
