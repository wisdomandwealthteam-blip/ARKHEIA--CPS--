"""Liveness must be exact JSON and free of blocking dependency work."""
from __future__ import annotations

import ast
import inspect
import textwrap

from fastapi.testclient import TestClient

from cps_backend.main import app
from cps_backend.routers.health import health, router

client = TestClient(app)


def test_health_is_exact_json():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"status": "ok"}


def test_health_head_is_available_for_uptime_monitors():
    response = client.head("/health")
    assert response.status_code == 200
    assert response.content == b""


def test_health_has_no_dependencies_or_blocking_work():
    assert inspect.iscoroutinefunction(health)
    assert not inspect.signature(health).parameters
    tree = ast.parse(textwrap.dedent(inspect.getsource(health)))
    body = ast.Module(body=tree.body[0].body, type_ignores=[])
    calls = [node.func for node in ast.walk(body) if isinstance(node, ast.Call)]
    assert len(calls) == 1
    assert isinstance(calls[0], ast.Name) and calls[0].id == "HealthResponse"
    assert not any(isinstance(node, ast.Await) for node in ast.walk(tree))
    route = next(route for route in router.routes if getattr(route, "path", None) == "/health")
    assert not route.dependant.dependencies


def test_api_robots_disallows_all_crawling():
    response = client.get("/robots.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == "User-agent: *\nDisallow: /\n"
