"""When the API's in-memory results go stale, and how they are dropped.

Findings, auctions, the session list and the summary are cached. A new row changes the
cheap keys (counts, newest ids), but analysis (`winad analyse`, a capture's own analysis step,
the Admin re-analyse) rewrites rows in place: it re-labels `requests.vendor`, `category` and
`ad_context`, re-resolves `ad_events.vendor` and replaces the `parsed` rows. No id moves, so
a key made of ids misses it.

Two guards:

- `analysis_stamp` fingerprints what analysis can change, straight from the database, so
  `winad analyse` run in another terminal is seen. Findings and auctions put it in their keys.
- `clear_caches` drops everything after analysis the server runs itself, and after a rules
  edit. Results for closed sessions that skip the stamp (the session list, the summary) live
  in a `ClosedSessionCache`, which also expires entries after a minute, so a terminal analysis
  shows up there without a stamp scan on every poll.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from starlette.requests import Request

# How long a closed session's cached numbers are trusted before they are read again.
CLOSED_TTL_S = 60.0

_clearers: list[Callable[[], None]] = []


def register_cache(clear: Callable[[], None]) -> None:
    """Have `clear_caches` call `clear`. For caches that live in a module, not on the app."""
    _clearers.append(clear)


def clear_app_caches(app: Any) -> None:
    """Drop every cached result: the findings and creatives caches kept on the app, then the
    registered ones."""
    findings = getattr(app.state, "findings_cache", None)
    if findings is not None:
        findings.clear()
    app.state.creatives_built = None
    for clear in _clearers:
        clear()


def clear_caches(request: Request) -> None:
    """Drop results computed with the old rules or the old analysis (findings, auctions,
    creatives, the session list and summary)."""
    clear_app_caches(request.app)


def analysis_stamp(db: sqlite3.Connection, session_id: int) -> tuple[Any, ...]:
    """A fingerprint of what analysis writes for a session: the vendor, category and ad
    context of every request, the vendor of every hook event, and the parser output.

    Grouped counts, not row ids, because analysis changes values in place and re-inserts
    `parsed` rows at the same ids. One pass over the session's rows (about 0.15 s for 200,000
    requests), so it is for the keys of results that cost more to compute (findings,
    auctions), not for a poll. CROSS JOIN keeps SQLite on the session's runs and their index.
    """
    requests = db.execute(
        """SELECT q.vendor, q.category, q.ad_context, COUNT(*)
           FROM runs u CROSS JOIN requests q ON q.run_id = u.id WHERE u.session_id = ?
           GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""",
        (session_id,),
    ).fetchall()
    events = db.execute(
        """SELECT e.vendor, COUNT(*) FROM ad_events e JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ? GROUP BY 1 ORDER BY 1""",
        (session_id,),
    ).fetchall()
    parsed = db.execute(
        """SELECT p.parser, p.version, COUNT(*)
           FROM parsed p JOIN requests q ON q.id = p.request_row JOIN runs u ON u.id = q.run_id
           WHERE u.session_id = ? GROUP BY 1, 2 ORDER BY 1, 2""",
        (session_id,),
    ).fetchall()
    return tuple(tuple(tuple(row) for row in rows) for rows in (requests, events, parsed))


class ClosedSessionCache:
    """Results for sessions that have ended, which change only when analysis rewrites them.

    An entry is good while its `version` matches (the caller passes what it knows cheaply,
    such as `ended_at`) and for `ttl` seconds. Thread safe: handlers run in a thread pool.
    """

    def __init__(self, size: int = 64, ttl: float = CLOSED_TTL_S):
        self.size = size
        self.ttl = ttl
        self.clock: Callable[[], float] = time.monotonic
        self._entries: OrderedDict[tuple[Any, ...], tuple[Any, float, Any]] = OrderedDict()
        self._lock = threading.Lock()
        register_cache(self.clear)

    def get(self, key: tuple[Any, ...], version: Any) -> Any | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_version, stored_at, value = entry
            if stored_version != version or self.clock() - stored_at > self.ttl:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    def put(self, key: tuple[Any, ...], version: Any, value: Any) -> None:
        with self._lock:
            self._entries[key] = (version, self.clock(), value)
            self._entries.move_to_end(key)
            while len(self._entries) > self.size:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
