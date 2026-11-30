"""Serve the committed ClearCheck build on the same origin as its API.

Only actual SPA page routes and known public files are registered. There is no
catch-all route: unknown APIs, private files, and missing assets remain 404s.
The asset mount is restricted to the compiled assets directory, not the repo.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from starlette.staticfiles import StaticFiles


BUILD_ROOT = Path(__file__).resolve().parents[2] / "static" / "clearcheck"
PAGE_PATHS = (
    "/", "/index.html", "/clearcheck", "/governance", "/settlement",
    "/provenance", "/custody", "/edge", "/musicguard", "/custos",
)
PUBLIC_FILES = (
    "manifest.webmanifest", "icon.svg", "icon-maskable.svg", "sw.js",
    "manus-routes.json", "build-info.json",
)
router = APIRouter()


def app_shell() -> FileResponse:
    index = BUILD_ROOT / "index.html"
    if not index.is_file():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "ClearCheck frontend is unavailable.")
    # Checkout return URLs may contain bearer session IDs. Never cache HTML.
    return FileResponse(index, media_type="text/html", headers={
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "same-origin",
    })


for page_path in PAGE_PATHS:
    router.add_api_route(page_path, app_shell, methods=["GET", "HEAD"], include_in_schema=False)
    if page_path not in {"/", "/index.html"}:
        router.add_api_route(page_path + "/", app_shell, methods=["GET", "HEAD"], include_in_schema=False)


def public_file(filename: str) -> FileResponse:
    # Only names declared below can enter this function from a route.
    if filename not in PUBLIC_FILES or not (BUILD_ROOT / filename).is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}
    if filename == "sw.js":
        headers["Service-Worker-Allowed"] = "/"
    media_type = {
        "manifest.webmanifest": "application/manifest+json",
        "sw.js": "application/javascript",
        "manus-routes.json": "application/json",
        "build-info.json": "application/json",
    }.get(filename)
    return FileResponse(BUILD_ROOT / filename, media_type=media_type, headers=headers)


def fixed_public_file(filename: str):
    def serve() -> FileResponse:
        return public_file(filename)
    return serve


for public_name in PUBLIC_FILES:
    router.add_api_route(
        "/" + public_name, fixed_public_file(public_name),
        methods=["GET", "HEAD"], include_in_schema=False,
    )


class CompiledAssets(StaticFiles):
    """Vite content-hashed files may be cached; missing files never become HTML."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response


# Mount must be attached to FastAPI itself: APIRouter inclusion differs across
# FastAPI versions in how nested mounts are copied. Register via main.py.
assets = CompiledAssets(directory=BUILD_ROOT / "assets", check_dir=False, follow_symlink=False)
