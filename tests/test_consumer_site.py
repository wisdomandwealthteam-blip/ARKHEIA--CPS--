"""ClearCheck's public build must not shadow APIs or expose repository files."""
from __future__ import annotations

import json
from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

from cps_backend.main import app
from cps_backend.routers import consumer_site


@pytest.fixture
def site(tmp_path, monkeypatch):
    build = tmp_path / "static" / "clearcheck"
    (build / "assets").mkdir(parents=True)
    (build / "index.html").write_text('<!doctype html><title>ClearCheck test shell</title>')
    (build / "assets" / "index-123abc.js").write_text('console.log("public app")')
    for filename in consumer_site.PUBLIC_FILES:
        content = '{"routes":[{"path":"/"}]}' if filename == "manus-routes.json" else '{}'
        (build / filename).write_text(content)
    (tmp_path / "private.json").write_text('private-store-sentinel')
    monkeypatch.setattr(consumer_site, "BUILD_ROOT", build)
    monkeypatch.setattr(consumer_site.assets, "directory", str(build / "assets"))
    monkeypatch.setattr(consumer_site.assets, "all_directories", [str(build / "assets")])
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", [
    "/", "/index.html", "/clearcheck", "/clearcheck/", "/?tab=clearcheck",
    "/?check_id=chk_test&checkout=success", "/?trial=active&session_id=cs_test_x",
    "/governance", "/settlement", "/provenance", "/custody", "/edge", "/musicguard", "/custos",
])
def test_known_page_routes_serve_uncached_shell(site, path):
    response = site.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "same-origin"
    assert "ClearCheck test shell" in response.text


def test_public_files_and_hashed_assets_have_correct_headers(site):
    response = site.get("/assets/index-123abc.js")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers["x-content-type-options"] == "nosniff"
    worker = site.get("/sw.js")
    assert "javascript" in worker.headers["content-type"]
    assert worker.headers["cache-control"] == "no-cache"
    assert worker.headers["service-worker-allowed"] == "/"
    routes = site.get("/manus-routes.json")
    assert routes.status_code == 200
    assert routes.json()["routes"] == [{"path": "/"}]


@pytest.mark.parametrize("path", [
    "/api/not-real", "/api/clearcheck/not-real", "/api", "/billing/not-real", "/v1/not-real",
    "/assets/missing.js", "/assets/index-123abc.js/missing", "/unknown-page",
    "/data/clearcheck_checks.json", "/cps_backend/config.py", "/clearcheck_frontend/package.json",
    "/.env", "/.git/config", "/static/clearcheck/index.html", "/assets/%2e%2e/%2e%2e/private.json",
])
def test_unknown_api_asset_and_private_paths_never_receive_html(site, path):
    response = site.get(path)
    assert response.status_code == 404
    assert "text/html" not in response.headers.get("content-type", "")
    assert "private-store-sentinel" not in response.text
    assert "ClearCheck test shell" not in response.text


def test_asset_mount_cannot_follow_private_symlinks(site):
    target = Path(consumer_site.assets.directory).parents[2] / "private.json"
    (Path(consumer_site.assets.directory) / "leak.json").symlink_to(target)
    assert site.get("/assets/leak.json").status_code == 404


def test_existing_health_docs_and_webhooks_still_reach_backend(site):
    assert site.get("/health").json()["status"] == "ok"
    assert site.get("/openapi.json").json()["info"]["title"].startswith("ARKHEIA")
    assert "Swagger UI" in site.get("/docs").text
    for path in ("/api/stripe/webhook", "/api/clearcheck/webhook", "/billing/webhook"):
        response = site.post(path, content=b"{}")
        assert response.status_code in {400, 503}
        assert "text/html" not in response.headers.get("content-type", "")


def test_missing_frontend_is_503_without_breaking_health(site):
    (consumer_site.BUILD_ROOT / "index.html").unlink()
    assert site.get("/").status_code == 503
    assert site.get("/health").status_code == 200


def test_head_root_and_unknown_post_do_not_fallback(site):
    assert site.head("/").status_code == 200
    assert site.head("/").content == b""
    assert site.post("/").status_code == 405


def test_committed_build_assets_are_present_and_same_origin():
    root = Path(__file__).resolve().parents[1] / "static" / "clearcheck"
    html = (root / "index.html").read_text()
    names = re.findall(r'(?:src|href)="(/assets/[^\"]+)"', html)
    assert names
    for name in names:
        assert (root / name.lstrip("/")).is_file()
    scripts = "\n".join(path.read_text() for path in (root / "assets").glob("*.js"))
    assert "arkheia-cps-10.onrender.com/api/" not in scripts
    assert "arkheia-cps-13.onrender.com/api/" not in scripts
    info = json.loads((root / "build-info.json").read_text())
    assert info["api_mode"] == "same-origin"
    assert re.fullmatch(r"[0-9a-f]{64}", info["source_sha256"])
