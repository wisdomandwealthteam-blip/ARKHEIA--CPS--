"""Strict production settings and request/log privacy, with no live provider calls."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cps_backend.config import (CORS_FRONTEND_ORIGINS, DEVELOPMENT_API_KEY, FRONTEND_ORIGIN, PRODUCTION_FRONTEND_ORIGINS,
                                Settings, _allowed_origins, _env_bool, settings)
from cps_backend.main import _BoundedBodies, _BoundedConsumerReads, app
from cps_backend.routers import billing
from cps_backend.services import auth, billing_store
from cps_backend.utils.logging_setup import disable_asgi_access_logs

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def clean_env(monkeypatch):
    for key in ("RENDER", "RENDER_SERVICE_ID", "RENDER_INSTANCE_ID", "CPS_ENV", "CPS_REQUIRE_AUTH",
                "CPS_API_KEYS", "PUBLIC_BASE_URL", "CPS_ALLOWED_ORIGINS"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize("value", ["", " ", "treu", "disabled", "2", "null"])
def test_invalid_explicit_auth_bool_fails_closed(clean_env, monkeypatch, value):
    monkeypatch.setenv("CPS_REQUIRE_AUTH", value)
    with pytest.raises(ValueError, match="boolean"):
        Settings()


@pytest.mark.parametrize("value,expected", [("true", True), (" ON ", True), ("yes", True), ("1", True),
                                           ("false", False), (" OFF ", False), ("no", False), ("0", False)])
def test_valid_bool_forms_remain_supported(clean_env, monkeypatch, value, expected):
    monkeypatch.setenv("BOOL_TEST", value)
    assert _env_bool("BOOL_TEST", not expected) is expected


@pytest.mark.parametrize("value", ["", " ", ",", "valid,,other", "demo-key-local-dev", "short", "a" * 32 + ","])
def test_explicit_bad_production_keys_fail_without_echo(clean_env, monkeypatch, value):
    monkeypatch.setenv("CPS_ENV", "production")
    monkeypatch.setenv("CPS_API_KEYS", value)
    with pytest.raises(ValueError) as exc:
        Settings()
    if value.strip():
        assert value not in str(exc.value)


@pytest.mark.parametrize("marker", ["RENDER", "RENDER_SERVICE_ID", "RENDER_INSTANCE_ID"])
def test_render_markers_override_stale_development_auth(clean_env, monkeypatch, marker):
    monkeypatch.setenv(marker, "true" if marker == "RENDER" else "synthetic-deployment")
    monkeypatch.setenv("CPS_ENV", "development")
    monkeypatch.setenv("CPS_REQUIRE_AUTH", "false")
    configured = Settings()
    assert configured.environment == "production" and configured.is_production
    assert configured.require_auth and configured.valid_api_keys == []
    assert configured.public_base_url == FRONTEND_ORIGIN


@pytest.mark.parametrize("value", ["", "http://ericscott.ai", "https://evil.example", "https://ericscott.ai/",
    "https://ericscott.ai@evil.example", "https://ericscott.ai/?session_id=private", "https://ericscott.ai#private"])
def test_production_public_return_origin_is_approved_only(clean_env, monkeypatch, value):
    monkeypatch.setenv("CPS_ENV", "production")
    monkeypatch.setenv("PUBLIC_BASE_URL", value)
    with pytest.raises(ValueError, match="approved HTTPS") as exc:
        Settings()
    assert "private" not in str(exc.value)


def test_production_return_defaults_do_not_depend_on_request_or_render_host(clean_env, monkeypatch):
    monkeypatch.setenv("CPS_ENV", "production")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://attacker-host.example")
    assert Settings().public_base_url == "https://ericscott.ai"
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://www.ericscott.ai")
    assert Settings().public_base_url == "https://www.ericscott.ai"


@pytest.mark.parametrize("value", ["*", "https://ericscott.ai/*", "https://ericscott.ai/", "https://user:private@ericscott.ai",
    "https://ericscott.ai?private", "https://ericscott.ai#private", "https://ericscott.ai.evil/path", "https://bad host",
    "https://ericscott.ai:invalid", "https://ericscott.ai:99999", "https://ericscott.ai\\@evil.example"])
def test_malformed_or_wildcard_cors_configuration_fails(clean_env, monkeypatch, value):
    monkeypatch.setenv("CPS_ALLOWED_ORIGINS", value)
    with pytest.raises(ValueError) as exc:
        _allowed_origins()
    assert "private" not in str(exc.value)


def test_exact_default_cors_does_not_resurrect_historical_origin(clean_env):
    assert _allowed_origins() == list(CORS_FRONTEND_ORIGINS)


def test_production_cors_includes_configured_origins_once(clean_env, monkeypatch):
    monkeypatch.setenv("CPS_ENV", "production")
    extra = ["https://unlisted.example", "https://other-unlisted.example"]
    monkeypatch.setenv("CPS_ALLOWED_ORIGINS", f" {extra[0]}, {FRONTEND_ORIGIN}, {extra[1]}, {extra[0]} ")
    expected = [extra[0], FRONTEND_ORIGIN, extra[1]]
    expected.extend(origin for origin in CORS_FRONTEND_ORIGINS if origin not in expected)
    assert Settings().allowed_origins == expected


@pytest.mark.parametrize("value", ["http://localhost:5173", "*", "https://example.com/path"])
def test_production_cors_rejects_invalid_configured_origins(clean_env, monkeypatch, value):
    monkeypatch.setenv("CPS_ENV", "production")
    monkeypatch.setenv("CPS_ALLOWED_ORIGINS", value)
    with pytest.raises(ValueError, match="exact valid"):
        Settings()


def test_production_cors_middleware_uses_configured_origins(clean_env, monkeypatch):
    monkeypatch.setenv("CPS_ENV", "production")
    monkeypatch.setenv("CPS_ALLOWED_ORIGINS",
                       "https://arkheia-cps-web.onrender.com,https://arkheia-cps-frontend.netlify.app")
    script = """
from fastapi.testclient import TestClient
from cps_backend.main import app

client = TestClient(app)
for origin in (
    "https://ericscott.ai",
    "https://www.ericscott.ai",
    "https://arkheia-cps-web.onrender.com",
    "https://arkheia-cps-frontend.netlify.app",
):
    response = client.get("/health", headers={"Origin": origin})
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    response = client.options("/health", headers={
        "Origin": origin, "Access-Control-Request-Method": "GET",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin

origin = "https://unconfigured.example.com"
assert "access-control-allow-origin" not in client.get("/health", headers={"Origin": origin}).headers
assert client.options("/health", headers={
    "Origin": origin, "Access-Control-Request-Method": "GET",
}).status_code == 400
"""
    subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=os.environ.copy(), check=True)


@pytest.fixture
def isolated_settings(tmp_path, clean_env):
    values = {name: getattr(settings, name) for name in ("environment", "require_auth", "valid_api_keys",
        "public_base_url", "billing_store_path", "clearcheck_store_path")}
    object.__setattr__(settings, "billing_store_path", str(tmp_path / "billing.json"))
    object.__setattr__(settings, "clearcheck_store_path", str(tmp_path / "consumer.json"))
    try:
        yield
    finally:
        for key, value in values.items():
            object.__setattr__(settings, key, value)


def test_production_without_enterprise_keys_disables_legacy_identity_but_not_owner_bootstrap(isolated_settings):
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "require_auth", False)  # stale old deployment cannot bypass
    object.__setattr__(settings, "valid_api_keys", [DEVELOPMENT_API_KEY])  # defense in depth
    client = TestClient(app, client=("prod-config-isolated", 123))
    for headers in ({}, {"X-API-Key": DEVELOPMENT_API_KEY}, {"X-API-Key": "untrusted"}):
        assert client.get("/billing/status", headers=headers).status_code == 401
    result = client.post("/api/clearcheck/session", json={})
    assert result.status_code == 201 and result.json()["owner_token"].startswith("oc_")
    assert client.get("/health").status_code == 200


def test_billing_store_failure_in_auth_is_private_503(isolated_settings, monkeypatch):
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "valid_api_keys", ["synthetic-enterprise-credential-long-enough"])
    def fail(_):
        raise billing_store.BillingStoreError("private-query-credential")
    monkeypatch.setattr(auth, "effective_tier", fail)
    with pytest.raises(HTTPException) as exc:
        auth.resolve_api_key("synthetic-enterprise-credential-long-enough")
    assert exc.value.status_code == 503 and "private" not in exc.value.detail


def test_billing_route_store_failure_has_private_503_and_cors(isolated_settings, monkeypatch, caplog):
    object.__setattr__(settings, "environment", "development")
    object.__setattr__(settings, "require_auth", False)
    def fail(_):
        raise billing_store.BillingStoreError("private-query-credential")
    monkeypatch.setattr(billing, "get_subscription", fail)
    response = TestClient(app, raise_server_exceptions=True).get("/billing/status", headers={"Origin": FRONTEND_ORIGIN})
    assert response.status_code == 503
    assert response.headers["access-control-allow-origin"] == FRONTEND_ORIGIN
    assert "private-query-credential" not in response.text + caplog.text


def test_readiness_store_failure_does_not_break_liveness(isolated_settings, monkeypatch):
    import cps_backend.main as main
    def fail():
        raise RuntimeError("private-storage-secret")
    monkeypatch.setattr(main, "_check_readiness", fail)
    client = TestClient(app)
    ready = client.get("/ready")
    assert ready.status_code == 503 and ready.json() == {"status": "unavailable"}
    assert "private" not in ready.text
    assert client.get("/health").status_code == 200


def test_readiness_checks_local_stores_but_optional_clearance_and_keys_do_not_gate(isolated_settings):
    client = TestClient(app)
    response = client.get("/ready")
    assert response.status_code == 200 and response.json() == {"status": "ready"}
    assert client.get("/health").json() == {"status": "ok"}


def test_asgi_access_filter_drops_query_credentials_even_if_logger_reenabled(caplog):
    access = logging.getLogger("uvicorn.access")
    disable_asgi_access_logs()
    old = access.disabled
    access.disabled = False  # later embedding logger config cannot defeat the filter
    try:
        with caplog.at_level(logging.INFO, logger="uvicorn.access"):
            access.info('%s - "%s %s HTTP/%s" %d', "client", "GET", "/health?session_id=SYNTHETIC-BEARER-MARKER", "1.1", 200)
        assert "SYNTHETIC-BEARER-MARKER" not in caplog.text
    finally:
        access.disabled = old


def test_general_oversized_and_slow_inputs_are_bounded_before_consumer_dispatch(monkeypatch):
    called = []
    async def downstream(scope, receive, send):
        called.append(1)
    middleware = _BoundedBodies(downstream)
    scope = {"type": "http", "method": "POST", "path": "/api/clearcheck/preview", "headers": [(b"content-length", b"1048577")]}
    output = []
    async def receive():
        raise AssertionError("oversized body must not be consumed")
    async def send(message):
        output.append(message)
    asyncio.run(middleware(scope, receive, send))
    assert output[0]["status"] == 413 and called == []
    monkeypatch.setattr(middleware, "TIMEOUT_SECONDS", 0.01)
    scope["headers"] = []
    async def slow_receive():
        await asyncio.sleep(0.05)
        return {"type": "http.request", "body": b"{}", "more_body": False}
    output.clear()
    asyncio.run(middleware(scope, slow_receive, send))
    assert output[0]["status"] == 408 and called == []


@pytest.mark.live
def test_actual_uvicorn_old_command_cannot_log_query_credentials_and_prod_dev_identity_is_401(tmp_path):
    """Actual ASGI formatter, without --no-access-log; never contacts a provider."""
    env = os.environ.copy()
    for key in ("CPS_API_KEYS", "CPS_ALLOWED_ORIGINS", "PUBLIC_BASE_URL", "RENDER", "RENDER_SERVICE_ID", "RENDER_INSTANCE_ID"):
        env.pop(key, None)
    env.update({"CPS_ENV": "production", "CPS_REQUIRE_AUTH": "false", "STRIPE_SECRET_KEY": "",
        "STRIPE_WEBHOOK_SECRET": "", "CPS_BILLING_STORE_PATH": str(tmp_path / "billing.json"),
        "CPS_CLEARCHECK_STORE_PATH": str(tmp_path / "consumer.json"), "PYTHONPATH": str(ROOT)})
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log = tmp_path / "uvicorn.log"
    with log.open("w") as handle:
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "cps_backend.main:app", "--host", "127.0.0.1",
                                    "--port", str(port)], cwd=ROOT, env=env, stdout=handle, stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=2, trust_env=False) as client:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    assert process.poll() is None, "local Uvicorn exited"
                    try:
                        if client.get("/health").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.05)
                else:
                    raise AssertionError("local Uvicorn readiness timed out")
                assert client.get("/health?session_id=SYNTHETIC-BEARER-MARKER").status_code == 200
                assert client.get("/missing?api_key=SYNTHETIC-BEARER-MARKER").status_code == 404
                assert client.get("/billing/status").status_code == 401
                assert client.get("/billing/status", headers={"X-API-Key": DEVELOPMENT_API_KEY}).status_code == 401
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    assert "SYNTHETIC-BEARER-MARKER" not in log.read_text()
    assert "--no-access-log" in (ROOT / "02_render-1.yaml").read_text()


def test_production_general_body_rate_quota_is_bounded(isolated_settings):
    from arkheia_clearance.ingress import Admission
    object.__setattr__(settings, "environment", "production")
    async def downstream(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    middleware = _BoundedBodies(downstream)
    middleware.admission = Admission(capacity=2, refill_per_second=1, concurrency=1, clock=lambda: 0)
    scope = {"type": "http", "method": "POST", "path": "/api/clearcheck/preview", "headers": []}
    output = []
    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}
    async def send(message):
        output.append(message)
    for expected in (204, 204, 429):
        output.clear()
        asyncio.run(middleware(scope, receive, send))
        assert output[0]["status"] == expected


@pytest.mark.parametrize("path", ["/api/clearcheck/report/chk_test", "/api/clearcheck/trial/status",
                                  "/api/clearcheck/orders", "/v1/public-keys"])
def test_production_consumer_reads_are_rate_limited_before_dispatch(isolated_settings, path):
    from arkheia_clearance.ingress import Admission
    object.__setattr__(settings, "environment", "production")
    async def downstream(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    middleware = _BoundedConsumerReads(downstream)
    middleware.admission = Admission(capacity=1, refill_per_second=1, concurrency=1, clock=lambda: 0)
    scope = {"type": "http", "method": "GET", "path": path, "headers": []}
    output = []
    async def receive():
        return {"type": "http.request", "body": b""}
    async def send(message):
        output.append(message)
    for expected in (204, 429):
        output.clear()
        asyncio.run(middleware(scope, receive, send))
        assert output[0]["status"] == expected


def test_development_general_body_keeps_nonqueued_slots_without_production_throughput_quota(isolated_settings):
    from arkheia_clearance.ingress import Admission
    object.__setattr__(settings, "environment", "development")
    async def downstream(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
    middleware = _BoundedBodies(downstream)
    middleware.admission = Admission(capacity=1, refill_per_second=1, concurrency=1, clock=lambda: 0)
    scope = {"type": "http", "method": "POST", "path": "/api/platform/example", "headers": []}
    output = []
    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}
    async def send(message):
        output.append(message)
    for _ in range(3):
        output.clear()
        asyncio.run(middleware(scope, receive, send))
        assert output[0]["status"] == 204
    assert middleware.admission.acquire(rate_limit=False) is None
    try:
        output.clear()
        asyncio.run(middleware(scope, receive, send))
        assert output[0]["status"] == 503
    finally:
        middleware.admission.release()


@pytest.mark.parametrize("value", [",", "https://ericscott.ai,", "https://ericscott.ai,,https://www.ericscott.ai"])
def test_empty_entries_in_explicit_cors_list_fail_closed(clean_env, monkeypatch, value):
    monkeypatch.setenv("CPS_ALLOWED_ORIGINS", value)
    with pytest.raises(ValueError, match="exact valid"):
        _allowed_origins()


def test_explicit_server_credential_mode_still_resolves_production_billing(isolated_settings):
    object.__setattr__(settings, "environment", "production")
    object.__setattr__(settings, "require_auth", False)
    key = "synthetic-server-only-credential-long-enough"
    object.__setattr__(settings, "valid_api_keys", [key])
    response = TestClient(app).get("/billing/status", headers={"X-API-Key": key})
    assert response.status_code == 200 and response.json()["tier"] == "free"
    assert key not in response.text


def test_interrupted_general_body_never_rethrows_transport_secret():
    called = []
    async def downstream(scope, receive, send):
        called.append(1)
    middleware = _BoundedBodies(downstream)
    scope = {"type": "http", "method": "POST", "path": "/api/clearcheck/preview", "headers": []}
    output = []
    async def receive():
        raise RuntimeError("private-body-transport-marker")
    async def send(message):
        output.append(message)
    asyncio.run(middleware(scope, receive, send))
    assert output[0]["status"] == 400 and called == []
    assert b"private-body-transport-marker" not in b"".join(m.get("body", b"") for m in output)
