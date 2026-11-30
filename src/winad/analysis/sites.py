"""Sites visited in a session: the pages loaded in a top-level tab or window.

A page target's main frame has the same id as the target, so a Document request in that frame
is a top-level navigation. Redirect hops (a click tracker on the way to a landing page) are
left out: the page you ended up on is the visit. Ad iframes are sub-frames, never counted.

A page already open when WinAd attaches (a browser started on a URL, an app's first window)
loaded before its requests could be seen, so each page target's URL at attach time counts as
a visit too, unless a page load on the same host in that tab was seen anyway.
"""

from __future__ import annotations

import sqlite3
from typing import Any
from urllib.parse import urlsplit

_LOADS = """
SELECT u.session_id, q.run_id, q.frame_id, q.host, q.url, q.wall_time
FROM requests q
JOIN runs u ON u.id = q.run_id
JOIN targets t ON t.run_id = q.run_id AND t.target_id = q.frame_id AND t.type = 'page'
WHERE q.resource_type = 'Document' AND q.redirect_url IS NULL AND q.host IS NOT NULL
  AND (q.url LIKE 'http://%' OR q.url LIKE 'https://%') {where}
"""

_OPEN_PAGES = """
SELECT u.session_id, t.run_id, t.target_id, t.url, t.attached_at
FROM targets t JOIN runs u ON u.id = t.run_id
WHERE t.type = 'page' AND (t.url LIKE 'http://%' OR t.url LIKE 'https://%') {where}
"""


def sites_by_session(
    db: sqlite3.Connection, session_id: int | None = None
) -> dict[int, list[dict[str, Any]]]:
    """{session id: [{host, visits, first_seen, first_url}, ...]} in the order first visited."""
    where, params = ("AND u.session_id = ?", (session_id,)) if session_id is not None else ("", ())
    visits: list[tuple[int, str, str, float | None]] = []  # (session, host, url, when)
    seen_in_tab: set[tuple[int, str, str]] = set()  # (run, tab, host) with a page load seen
    for sid, run, frame, host, url, when in db.execute(_LOADS.format(where=where), params):
        visits.append((sid, host, url, when))
        seen_in_tab.add((run, frame, host))
    for sid, run, tab, url, when in db.execute(_OPEN_PAGES.format(where=where), params):
        host = urlsplit(url).hostname
        if host and (run, tab, host) not in seen_in_tab:
            visits.append((sid, host, url, when))

    grouped: dict[tuple[int, str], dict[str, Any]] = {}
    for sid, host, url, when in sorted(visits, key=lambda v: (v[0], v[3] or 0.0)):
        entry = grouped.setdefault(
            (sid, host), {"host": host, "visits": 0, "first_seen": when, "first_url": url}
        )
        entry["visits"] += 1
    out: dict[int, list[dict[str, Any]]] = {}
    for (sid, _), entry in grouped.items():
        out.setdefault(sid, []).append(entry)
    return out
