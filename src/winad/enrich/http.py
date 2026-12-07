"""The one place enrichment talks to the network. Tests pass a fake `Fetcher` instead.

Outbound requests carry a URL with a domain and aggregate parameters only: nothing from a
capture. A plain User-Agent is sent because Cloudflare in front of vendor APIs rejects
Python's default one.
"""

from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from winad import __version__

USER_AGENT = f"winad/{__version__}"
MAX_BYTES = 5_000_000


@dataclass(frozen=True)
class Response:
    url: str
    final_url: str
    status: int | None
    body: bytes
    error: str | None = None


Fetcher = Callable[[str, dict[str, str]], Response]


# Headers every request carries. On a redirect that leaves the original origin these are the
# only ones kept: anything else the caller set (Authorization, an API key, a cookie) was meant
# for the host it was addressed to.
PLAIN_HEADERS = frozenset({"user-agent", "accept"})
DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = None
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), port or DEFAULT_PORTS.get(scheme)


class OriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but send the caller's own headers only to the origin they were
    addressed to. `urllib` copies every header to the redirect target, which would hand an API
    key to whatever host a redirect names (or to plain http after a downgrade)."""

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _origin(new.full_url) != _origin(req.full_url):
            for name in list(new.headers):
                if name.lower() not in PLAIN_HEADERS:
                    new.remove_header(name)
        return new


def build_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    """The opener `fetch` uses. Extra handlers join the standard ones (a test passes a fake
    transport that way)."""
    return urllib.request.build_opener(OriginRedirectHandler, *handlers)


def fetch(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 20,
    opener: urllib.request.OpenerDirector | None = None,
) -> Response:
    """GET a URL, following redirects. Never raises for HTTP or network errors, or for a URL
    the standard library refuses (an odd host name, a cut connection)."""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "*/*", **(headers or {})}
        )
        with (opener or build_opener()).open(req, timeout=timeout) as resp:
            return Response(url, resp.geturl(), resp.status, resp.read(MAX_BYTES))
    except urllib.error.HTTPError as e:
        return Response(url, e.geturl() or url, e.code, e.read(MAX_BYTES), f"HTTP {e.code}")
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,  # includes UnicodeError: a host name the idna codec refuses
        http.client.HTTPException,  # InvalidURL, IncompleteRead
    ) as e:
        reason = getattr(e, "reason", e)
        return Response(url, url, None, b"", f"{type(e).__name__}: {reason}")


def default_fetcher(url: str, headers: dict[str, str]) -> Response:
    return fetch(url, headers)
