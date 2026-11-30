"""Request helpers for the few API routes that take input (capture control, Admin panel)."""

from __future__ import annotations

import ipaddress
from typing import Any

from starlette.requests import Request

from winad.api.store import ApiError, BadRequest


async def json_body(request: Request) -> dict[str, Any]:
    """The request's JSON object body; an empty body is {}. Raises BadRequest otherwise."""
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        data = await request.json()
    except ValueError:
        raise BadRequest("Body must be JSON.") from None
    if not isinstance(data, dict):
        raise BadRequest("Body must be a JSON object.")
    return data


def is_loopback(request: Request) -> bool:
    """Whether the client connected from this machine (127.0.0.0/8 or ::1)."""
    host = request.client.host if request.client else ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_loopback(request: Request, what: str) -> None:
    """Refuse (403) unless the client is on this machine. `winad ui --listen` exposes the API
    on the LAN (token still needed); some writes stay local-only on top of that."""
    if not is_loopback(request):
        raise ApiError(
            403,
            f"{what} can only be changed from this machine (open the UI on 127.0.0.1).",
            "forbidden",
        )
