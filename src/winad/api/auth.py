"""Per-launch token auth for the local UI server.

`winad ui` makes a random token and opens the browser on `/?token=...`. That request sets an
HttpOnly, SameSite=Strict cookie and redirects to `/` (dropping the token from the address
bar; the browser keeps the `#/...` fragment). Every `/api/*` request then needs the cookie or
an `X-WinAd-Token` header (the Vite dev server uses the header), else 401. The static front
end itself is served without the token: it holds no data.

The cookie goes to every port on 127.0.0.1 (SameSite does not separate ports), so a page served
from another local port could send a POST to `/api/capture/start` with the cookie attached.
`CrossSiteGuard` refuses state-changing requests that the browser says another page started.

The same fact means two `winad ui` servers on 127.0.0.1 share one cookie jar. Each token cookie
carries the port the browser used (`winad_token_8765`), so the second server does not replace
the first one's login.
"""

from __future__ import annotations

import os
import re
import secrets
from urllib.parse import urlsplit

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


# Methods that change state. GET stays open to the token holder: a cross-site read cannot see
# the response (no CORS headers are sent), and the UI loads stored images through <img>.
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Sec-Fetch-Site values for a request the user made from the UI page itself or typed in.
OWN_SITES = frozenset({"same-origin", "none"})


_HOST_PORT = re.compile(r":(\d{1,5})$", re.ASCII)


def cookie_name(headers: Headers) -> str:
    """The token cookie's name for the host and port the browser used: `winad_token_8765`.

    The port comes from the Host header, which is what the browser's address names, so it stays
    right behind a port forward as well. It is digits only, so the name is always a valid
    cookie name. A request with no port keeps the plain name.
    """
    match = _HOST_PORT.search(headers.get("host", ""))
    return f"{COOKIE}_{match.group(1)}" if match else COOKIE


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
        headers = Headers(scope=scope)
        if path == "/" and scope.get("query_string"):
            given = QueryParams(scope["query_string"]).get("token")
            if given is not None:
                response = RedirectResponse("/", status_code=303)
                if token_ok(self.token, given):
                    response.set_cookie(
                        cookie_name(headers), self.token, httponly=True, samesite="strict", path="/"
                    )
                await response(scope, receive, self._with_headers(send))
                return
        if path.startswith("/api/") or path == "/api":
            cookies = _cookies(headers.get("cookie", ""))
            if not (
                token_ok(self.token, headers.get(HEADER))
                or token_ok(self.token, cookies.get(cookie_name(headers)))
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


def started_by_another_page(headers: Headers) -> bool:
    """Whether the browser says a page other than WinAd's own made this request.

    Sec-Fetch-Site is the main check. `same-site` counts as foreign: it covers another port on
    the same host, which is the case that matters here. A client that sends neither header
    (curl, a script, the tests) is not a browser page and gets through. A browser that sends
    Origin but not Sec-Fetch-Site (an older one, or `winad ui --listen` opened over plain http
    from another machine, which the browser does not treat as secure) is judged by whether
    Origin names the host it connected to.
    """
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site.lower() not in OWN_SITES
    origin = headers.get("origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc.lower() != headers.get("host", "").lower()


class CrossSiteGuard:
    """Pure ASGI middleware: refuse state-changing requests that another page started."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in MUTATING_METHODS
            and started_by_another_page(Headers(scope=scope))
        ):
            response = JSONResponse(
                {
                    "error": "cross_site",
                    "message": "Refused: another web page sent this request. "
                    "Use the YieldScope tab that `winad ui` opened, or a tool such as curl.",
                },
                status_code=403,
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _cookies(header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep:
            out[name] = value
    return out
