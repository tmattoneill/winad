"""Findings for a session: the Brief screen's data.

GET /api/sessions/{id}/findings[?baseline=N|none]

    {session_id, verdict: {headline, lead, tone, detail, trust: {level, reasons}},
     counts: {critical, warn, info, insight},
     findings: [{id, rule, severity, subject, title, detail,
                 evidence: {count, label, source, query, rows, row, exact, note, ...},
                 impact: {wasted_requests?, auctions_share?, latency_ms?, value_at_risk?: [...]},
                 confidence, next_action, flags, items}],
     kpis: {auctions, bid_rate, win_rate, timeout_rate, rendered, viewable, observed_ecpm,
            observed_value_per_hour: {label, value, unit, of, currency, source, note, query,
                                      screen, baseline, delta, delta_unit?}},
     baseline: {session_id, label, profile, started_at, prebid_versions, auto} | null,
     top_bidders: {basis, currency, total, rendered_wins, items: [{vendor, value, share, count}]},
     top_advertisers: {basis, items: [{domain, wins, bids, via, buyers}]},
     changes: [{kind, added, removed, added_total, removed_total}],
     health: {late_attaches, partial_rows, dropped_writes, pause_median_ms, ...}}

The baseline defaults to the previous session with the same profile; `?baseline=none` turns
it off. Computed at request time from a read-only connection (analysis/findings.py) and
cached in memory until the session changes, or analysis rewrites it (no findings table in UI
Phase I). A bad `baseline` or session id is a 400 or 404; anything else that fails inside the
analysis is a bug and reaches the server's 500 handler.
"""

from __future__ import annotations

import sqlite3
from collections import OrderedDict
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.analysis.findings import baseline_session, brief
from winad.api.freshness import analysis_stamp
from winad.api.store import BadRequest, NotFound, connect, resolve_session

# A 2-hour session takes a few seconds to analyse (most of it running the evidence queries).
# Results are cached per app, keyed on everything that can change them: the session's end,
# its newest request and hook event (a live session grows), the baseline asked for, and what
# analysis wrote for the session and its baseline (it rewrites vendors and parser output in
# place, so a re-analysis moves no id).
_CACHE_SIZE = 16


def _cache(request: Request) -> OrderedDict[tuple[Any, ...], dict[str, Any]]:
    state = request.app.state
    if not hasattr(state, "findings_cache"):
        state.findings_cache = OrderedDict()
    return state.findings_cache


def _version(db: sqlite3.Connection, session_id: int) -> tuple[Any, ...]:
    return tuple(
        db.execute(
            """SELECT s.ended_at,
                 (SELECT MAX(q.id) FROM requests q JOIN runs u ON u.id = q.run_id
                   WHERE u.session_id = s.id),
                 (SELECT MAX(e.id) FROM ad_events e JOIN runs u ON u.id = e.run_id
                   WHERE u.session_id = s.id),
                 (SELECT MAX(id) FROM sessions)
               FROM sessions s WHERE s.id = ?""",
            (session_id,),
        ).fetchone()
    )


def _check_baseline(db: sqlite3.Connection, session_id: int, baseline: str | None) -> int | None:
    """The baseline session id, or a 400 (not a number) or 404 (no such session). Only this
    call is translated: a ValueError or LookupError from `brief` itself is a bug."""
    try:
        return baseline_session(db, session_id, baseline)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    except LookupError as exc:
        raise NotFound(str(exc)) from None


def session_findings(request: Request) -> JSONResponse:
    baseline = request.query_params.get("baseline") or None
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        baseline_id = _check_baseline(db, session_id, baseline)
        key = (
            session_id,
            baseline,
            *_version(db, session_id),
            analysis_stamp(db, session_id),
            analysis_stamp(db, baseline_id) if baseline_id is not None else None,
        )
        cache = _cache(request)
        payload = cache.get(key)
        if payload is None:
            payload = brief(db, session_id, request.app.state.classifier, baseline)
            cache[key] = payload
            while len(cache) > _CACHE_SIZE:
                cache.popitem(last=False)
        else:
            cache.move_to_end(key)
    return JSONResponse(payload)


routes: list[BaseRoute] = [
    Route("/api/sessions/{session}/findings", session_findings),
]
