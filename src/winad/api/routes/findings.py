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
it off. Computed at request time from a read-only connection (analysis/findings.py).
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.analysis.findings import brief
from winad.api.store import BadRequest, NotFound, connect, resolve_session


def session_findings(request: Request) -> JSONResponse:
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        try:
            payload = brief(
                db,
                session_id,
                request.app.state.classifier,
                request.query_params.get("baseline") or None,
            )
        except ValueError as exc:
            raise BadRequest(str(exc)) from None
        except LookupError as exc:
            raise NotFound(str(exc)) from None
    return JSONResponse(payload)


routes: list[BaseRoute] = [
    Route("/api/sessions/{session}/findings", session_findings),
]
