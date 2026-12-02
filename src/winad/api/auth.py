"""Per-launch token auth for the local UI server.

`winad ui` makes a random token and opens the browser on `/?token=...`. That request sets an
HttpOnly, SameSite=Strict cookie and redirects to `/` (dropping the token from the address
bar; the browser keeps the `#/...` fragment). Every `/api/*` request then needs the cookie or
an `X-WinAd-Token` header (the Vite dev server uses the header), else 401. The static front
end itself is served without the token: it holds no data.
"""

from __future__ import annotations

import os
import secrets

from starlette.datastructures import Headers, QueryParams
from starlette.responses import JSONResponse, RedirectResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COOKIE = "winad_token"
HEADER = "x-winad-token"
TOKEN_ENV = "WINAD_UI_TOKEN"  # fixes the token, for `npm run dev` against a running server

# The UI shows captured traffic as text and stored images only: no remote resources, no
# frames, no plugins. This policy makes that a browser rule as well as a code rule. The one
# exception is media over https: an ad video plays from its CDN, only after a click on Play.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; font-src 'self' data:; "
    "media-src 'self' https:; "
    "frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
)


def new_token() -> str:
    return os.environ.get(TOKEN_ENV) or secrets.token_urlsafe(24)


def token_ok(expected: str, given: str | None) -> bool:
    return bool(given) and secrets.compare_digest(expected.encode(), (given or "").encode())


class TokenMiddleware:
    """Pure ASGI middleware: token gate for /api, cookie bootstrap on /?token=, security
    headers on every response."""

    def __init__(self, app: ASGIApp, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]
        if path == "/" and scope.get("query_string"):
            given = QueryParams(scope["query_string"]).get("token")
            if given is not None:
                response = RedirectResponse("/", status_code=303)
                if token_ok(self.token, given):
                    response.set_cookie(
                        COOKIE, self.token, httponly=True, samesite="strict", path="/"
                    )
                await response(scope, receive, self._with_headers(send))
                return
        if path.startswith("/api/") or path == "/api":
            headers = Headers(scope=scope)
            cookies = _cookies(headers.get("cookie", ""))
            if not (
                token_ok(self.token, headers.get(HEADER))
                or token_ok(self.token, cookies.get(COOKIE))
            ):
                response = JSONResponse(
                    {
                        "error": "unauthorized",
                        "message": "Open the link `winad ui` printed (it carries the token).",
                    },
                    status_code=401,
                )
                await response(scope, receive, self._with_headers(send))
                return
        await self.app(scope, receive, self._with_headers(send))

    @staticmethod
    def _with_headers(send: Send) -> Send:
        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw = list(message.get("headers", []))
                names = {k.lower() for k, _ in raw}
                extra = {
                    b"content-security-policy": CSP.encode(),
                    b"x-content-type-options": b"nosniff",
                    b"referrer-policy": b"no-referrer",
                    b"x-frame-options": b"DENY",
                }
                raw.extend((k, v) for k, v in extra.items() if k not in names)
                message = {**message, "headers": raw}
            await send(message)

        return wrapped


def _cookies(header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep:
            out[name] = value
    return out
