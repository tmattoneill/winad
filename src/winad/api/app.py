"""The local UI server: a Starlette app over the session store, plus the built front end.

Route modules are a fixed list (no dynamic imports, so packaging finds them). Each exposes
`routes: list[BaseRoute]`; add a new area by creating `api/routes/<area>.py` and adding it to
ROUTE_MODULES below. Handlers read `request.app.state`:

    db_path     Path of the session store (open it with `api.store.connect`)
    classifier  winad Classifier (vendor rules), loaded at launch; the Admin panel swaps it
                after a rules edit (POST /api/admin/reload), so read it per request
    live        the live capture hook (U2), or None

On shutdown (Ctrl+C on `winad ui`) the lifespan stops a capture started from the UI the same
way Ctrl+C stops `winad capture`: the session is saved, the app WinAd launched is closed, and
analysis runs before the process exits.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Route

from winad.api import auth
from winad.api.routes import (
    admin,
    auctions,
    capture,
    console,
    creatives,
    findings,
    live,
    requests,
    sessions,
)
from winad.api.store import ApiError
from winad.core.classifier import Classifier

log = logging.getLogger(__name__)

ROUTE_MODULES = (
    sessions, requests, findings, live, capture, console, creatives, auctions, admin,
)  # fmt: skip


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


async def _api_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, ApiError)
    return _error(exc.status, exc.code, exc.message)


async def _http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)
    if request.url.path.startswith("/api"):
        return _error(exc.status_code, "http_error", str(exc.detail))
    return PlainTextResponse(str(exc.detail), status_code=exc.status_code)


async def _server_error(request: Request, exc: Exception) -> Response:
    log.exception("Unhandled error on %s", request.url.path, exc_info=exc)
    return _error(500, "server_error", f"{type(exc).__name__}: {exc}")


async def _api_not_found(request: Request) -> Response:
    return _error(404, "not_found", f"No API route {request.url.path}")


def _static(ui_dist: Path | None):
    """Serve files from the built front end; anything else gets index.html (hash routing
    means only / and the assets are ever asked for, but a fallback keeps reloads safe)."""
    root = ui_dist.resolve() if ui_dist else None

    async def endpoint(request: Request) -> Response:
        index = root / "index.html" if root else None
        if root is None or index is None or not index.is_file():
            return PlainTextResponse(
                "The YieldScope UI is not built. From the repo: cd ui && npm ci && npm run build",
                status_code=503,
            )
        rel = request.path_params.get("path", "")
        if rel:
            candidate = (root / rel).resolve()
            if candidate.is_file() and candidate.is_relative_to(root):
                return FileResponse(candidate)
            if "." in rel.rsplit("/", 1)[-1]:  # a missing asset, not an app route
                return PlainTextResponse("Not found", status_code=404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return endpoint


@asynccontextmanager
async def _lifespan(app: Starlette) -> AsyncIterator[None]:
    yield
    live = getattr(app.state, "live", None)
    shutdown = getattr(live, "shutdown", None)
    if shutdown is None:
        return
    if getattr(live, "running", False):
        log.warning("Stopping the capture: saving the session and closing the app ...")
    try:
        await shutdown()
    except Exception:
        log.exception("Stopping the capture on shutdown failed")


def create_app(
    db_path: Path,
    token: str,
    *,
    ui_dist: Path | None = None,
    live: Any = None,
    classifier: Classifier | None = None,
) -> Starlette:
    routes: list[BaseRoute] = []
    for module in ROUTE_MODULES:
        routes.extend(module.routes)
    static = _static(ui_dist)
    routes += [
        Route("/api/{rest:path}", _api_not_found, methods=["GET", "POST", "PUT", "DELETE"]),
        Route("/", static),
        Route("/{path:path}", static),
    ]
    app = Starlette(
        routes=routes,
        lifespan=_lifespan,
        # Token check first (it also adds the security headers), then the cross-site check.
        middleware=[Middleware(auth.TokenMiddleware, token=token), Middleware(auth.CrossSiteGuard)],
        exception_handlers={
            ApiError: _api_error,
            HTTPException: _http_error,
            Exception: _server_error,
        },
    )
    app.state.db_path = Path(db_path)
    app.state.classifier = classifier or Classifier.load_default()
    app.state.live = live
    app.state.ui_dist = ui_dist
    return app
