"""What a request's result means: the one definition of "failed" every part of WinAd uses.

Kinds:
  ok        the page got a usable answer (any 1xx-3xx the browser delivered)
  canceled  the page aborted it before any error answer (Medal reloads its ad page
            often): not a failure. A 4xx/5xx that arrived before the abort still counts.
  declined  the server deliberately refused for legal reasons (HTTP 451, e.g. an ID
            provider that gives no ID where the law or the request's consent doesn't allow
            it): an answer, not a fault, so not a failure
  blocked   the server answered but the browser withheld the body (CORS, ORB, CORP)
  http      the server answered with another 4xx or 5xx
  network   no answer at all (DNS, connection, timeout)

A request failed when its kind is blocked, http or network. `FAILED_SQL` is the same rule
for queries over the `requests` table (alias `q`).
"""

from __future__ import annotations

from typing import Any

DECLINED_STATUS = 451  # Unavailable For Legal Reasons (RFC 7725)

FAILED_KINDS = ("blocked", "http", "network")

FAILED_SQL = (
    "(COALESCE(q.status, 0) != 451"
    " AND (q.status >= 400 OR (q.canceled = 0 AND q.outcome = 'failed')))"
)
DECLINED_SQL = "(q.status = 451)"


def kind(
    outcome: str | None,
    status: int | None,
    canceled: Any = False,
    cors_error: Any = None,
    error_text: str | None = None,
) -> str:
    """The kind of result (see the module docstring)."""
    status = status or 0
    if status == DECLINED_STATUS:
        return "declined"
    if canceled and status < 400:
        return "canceled"
    if outcome != "failed" and status < 400:
        return "ok"
    error = error_text or ""
    if cors_error or "BLOCKED_BY" in error or 200 <= status < 400:
        return "blocked"
    if status >= 400:
        return "http"
    return "network"


def is_failed(outcome: str | None, status: int | None, canceled: Any = False) -> bool:
    """True when the request failed: blocked, an HTTP error or no answer."""
    status = status or 0
    if status == DECLINED_STATUS:
        return False
    return status >= 400 or (not canceled and outcome == "failed")


def _field(r: Any, key: str) -> Any:
    """A column of a requests row (dict or sqlite3.Row); None when the row lacks it."""
    if isinstance(r, dict):
        return r.get(key)
    try:
        return r[key]
    except (IndexError, KeyError):
        return None


def row_kind(r: Any) -> str:
    """`kind` for a requests row (sqlite3.Row or dict)."""
    return kind(
        _field(r, "outcome"), _field(r, "status"), _field(r, "canceled"),
        _field(r, "cors_error"), _field(r, "error_text"),
    )  # fmt: skip


def row_failed(r: Any) -> bool:
    """`is_failed` for a requests row (sqlite3.Row or dict)."""
    return is_failed(_field(r, "outcome"), _field(r, "status"), _field(r, "canceled"))
