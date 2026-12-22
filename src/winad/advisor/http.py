"""The one place the Advisor talks to a model server. Tests pass a fake `Transport`.

Standard library only (no SDK dependency; see project/decisions.md). Redirects are never
followed: a model API that answers 3xx is misconfigured, and following it would send the key
and the question to wherever the redirect points.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from winad import __version__

USER_AGENT = f"winad/{__version__}"
MAX_BYTES = 20_000_000


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: dict[str, str] = field(repr=False)  # carries the key
    body: bytes | None = None

    def json(self) -> Any:
        return json.loads(self.body or b"null")


@dataclass(frozen=True)
class HttpResponse:
    status: int | None
    body: bytes
    error: str | None = None

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


Transport = Callable[[HttpRequest, float], HttpResponse]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: urllib then raises HTTPError with the 3xx status."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def urllib_transport(req: HttpRequest, timeout: float) -> HttpResponse:
    """Send one request. Never raises for HTTP or network errors."""
    try:
        request = urllib.request.Request(
            req.url,
            data=req.body,
            method=req.method,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json", **req.headers},
        )
        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(request, timeout=timeout) as resp:
            return HttpResponse(resp.status, resp.read(MAX_BYTES))
    except urllib.error.HTTPError as e:
        return HttpResponse(e.code, e.read(MAX_BYTES), f"HTTP {e.code}")
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
        http.client.HTTPException,
    ) as e:
        reason = getattr(e, "reason", e)
        return HttpResponse(None, b"", f"{type(e).__name__}: {reason}")


def json_body(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")
