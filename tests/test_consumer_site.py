"""The Render origin must not serve marketing pages or frontend assets."""
from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from cps_backend.main import app


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", [
    "/", "/index.html", "/clearcheck", "/clearcheck/", "/?tab=clearcheck",
    "/governance", "/settlement", "/provenance", "/custody", "/edge",
    "/musicguard", "/custos", "/assets/index.js", "/sw.js",
    "/manifest.webmanifest", "/manus-routes.json", "/build-info.json",
    "/api/not-real", "/billing/not-real", "/v1/not-real",
    "/data/clearcheck_checks.json", "/cps_backend/config.py", "/.env", "/.git/config",
])
def test_frontend_and_private_paths_remain_json_404(client, path):
    response = client.get(path)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"detail": "Not Found"}
    assert response.headers["x-robots-tag"] == "noindex, nofollow"


def test_existing_health_docs_and_webhooks_still_reach_backend(client):
    assert client.get("/health").json() == {"status": "ok"}
    schema = client.get("/openapi.json")
    assert schema.json()["info"]["title"].startswith("ARKHEIA")
    assert schema.headers["x-robots-tag"] == "noindex, nofollow"
    assert "Swagger UI" in client.get("/docs").text
    for path in ("/api/stripe/webhook", "/api/clearcheck/webhook", "/billing/webhook"):
        response = client.post(path, content=b"{}")
        assert response.status_code in {400, 503}
        assert "text/html" not in response.headers.get("content-type", "")
