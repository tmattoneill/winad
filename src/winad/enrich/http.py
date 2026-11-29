"""The one place enrichment talks to the network. Tests pass a fake `Fetcher` instead.

Outbound requests carry a URL with a domain and aggregate parameters only: nothing from a
capture. A plain User-Agent is sent because Cloudflare in front of vendor APIs rejects
Python's default one.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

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


def fetch(url: str, headers: dict[str, str] | None = None, timeout: float = 20) -> Response:
    """GET a URL, following redirects. Never raises for HTTP or network errors."""
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return Response(url, resp.geturl(), resp.status, resp.read(MAX_BYTES))
    except urllib.error.HTTPError as e:
        return Response(url, e.geturl() or url, e.code, e.read(MAX_BYTES), f"HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        return Response(url, url, None, b"", f"{type(e).__name__}: {reason}")


def default_fetcher(url: str, headers: dict[str, str]) -> Response:
    return fetch(url, headers)
