"""Sessions: the list for the picker, and the summary numbers for the header and ticker.

GET /api/sessions                    every session, newest first, with the app captured (profile
                                     display name, browser) and the sites visited (hosts)
GET /api/sessions/{id}/summary       duration, request counts, auctions (hook plus inferred, as
                                     the Auctions screen counts them), bids, wins and the
                                     observed Prebid value (spec section 3). {id} may be
                                     "latest".

Money follows spec section 3: observed Prebid value is the sum of bidWon CPM / 1000 for wins
that rendered (a Prebid adRenderSucceeded for the same adId), per currency, never summed
across currencies.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.analysis.auctions import count_auctions
from winad.analysis.sites import sites_by_session
from winad.api.store import connect, resolve_session
from winad.profiles import load_profile


def _app_name(profile: str) -> str:
    """The profile's display name ("Medal", "Chrome"), or its name if it no longer loads."""
    try:
        return load_profile(profile).display_name
    except (OSError, ValueError, KeyError):
        return profile


def _session_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "label": row["label"],
        "profile": row["profile"],
        "app": _app_name(row["profile"]),
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "end_reason": row["end_reason"],
        "live": row["ended_at"] is None,
    }


def _minutes(started: float | None, ended: float | None) -> float | None:
    if started is None or ended is None:
        return None
    return round(max(0.0, ended - started) / 60, 1)


def list_sessions(request: Request) -> JSONResponse:
    with connect(request.app.state.db_path) as db:
        versions: dict[int, list[str]] = defaultdict(list)
        for r in db.execute(
            """SELECT DISTINCT u.session_id, e.library_version FROM ad_events e
               JOIN runs u ON u.id = e.run_id
               WHERE e.library = 'prebid' AND e.library_version IS NOT NULL
               ORDER BY 1, 2"""
        ):
            versions[r[0]].append(r[1])
        rows = db.execute(
            """SELECT s.*,
                (SELECT COUNT(*) FROM runs r WHERE r.session_id = s.id) AS runs,
                (SELECT MAX(q.wall_time) FROM requests q JOIN runs r ON q.run_id = r.id
                  WHERE r.session_id = s.id) AS last_seen,
                (SELECT COUNT(*) FROM requests q JOIN runs r ON q.run_id = r.id
                  WHERE r.session_id = s.id) AS requests,
                (SELECT COUNT(*) FROM requests q JOIN runs r ON q.run_id = r.id
                  WHERE r.session_id = s.id AND q.category IS NOT NULL) AS ad_requests,
                (SELECT COUNT(*) FROM requests q JOIN runs r ON q.run_id = r.id
                  WHERE r.session_id = s.id AND q.ad_context = 1) AS ad_context_requests,
                (SELECT r.browser FROM runs r WHERE r.session_id = s.id
                  ORDER BY r.id DESC LIMIT 1) AS browser
               FROM sessions s ORDER BY s.id DESC"""
        ).fetchall()
        sites = sites_by_session(db)
        items = []
        for row in rows:
            end = row["ended_at"] or row["last_seen"]
            items.append(
                {
                    **_session_row(row),
                    "minutes": _minutes(row["started_at"], end),
                    "runs": row["runs"],
                    "requests": row["requests"],
                    "ad_requests": row["ad_requests"],
                    "ad_context_requests": row["ad_context_requests"],
                    "prebid_versions": versions.get(row["id"], []),
                    "browser": row["browser"],
                    "sites": [s["host"] for s in sites.get(row["id"], [])],
                }
            )
    return JSONResponse({"items": items})


def _ad_id(payload: Any) -> str | None:
    """The Prebid adId of a hook event. Payloads are {"data": {...}} from the hooks
    (adhooks.js); adRenderSucceeded carries it as data.adId or data.bid.adId."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        return None
    ad_id = data.get("adId")
    bid = data.get("bid")
    if not ad_id and isinstance(bid, dict):
        ad_id = bid.get("adId")
    return str(ad_id) if ad_id else None


def _observed_value(db: sqlite3.Connection, session_id: int) -> dict[str, Any]:
    wins: list[dict[str, Any]] = []
    rendered_ids: set[str] = set()
    for e in db.execute(
        """SELECT e.type, e.cpm, e.currency, e.payload FROM ad_events e
           JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ? AND e.library = 'prebid'
           AND e.type IN ('bidWon', 'adRenderSucceeded')""",
        (session_id,),
    ):
        try:
            payload = json.loads(e["payload"]) if e["payload"] else {}
        except ValueError:
            payload = {}
        ad_id = _ad_id(payload)
        if e["type"] == "adRenderSucceeded":
            if ad_id:
                rendered_ids.add(str(ad_id))
        else:
            wins.append({"cpm": e["cpm"], "currency": e["currency"], "ad_id": ad_id})
    by_currency: dict[str, dict[str, Any]] = {}
    rendered = 0
    for w in wins:
        if not w["ad_id"] or str(w["ad_id"]) not in rendered_ids:
            continue
        rendered += 1
        if w["cpm"] is None:
            continue
        cur = w["currency"] or "?"
        slot = by_currency.setdefault(cur, {"currency": cur, "cpm_sum": 0.0, "wins": 0})
        slot["cpm_sum"] += float(w["cpm"])
        slot["wins"] += 1
    values = [
        {
            "currency": s["currency"],
            "value": round(s["cpm_sum"] / 1000, 6),
            "wins": s["wins"],
            "ecpm": round(s["cpm_sum"] / s["wins"], 4) if s["wins"] else None,
        }
        for s in sorted(by_currency.values(), key=lambda s: -s["cpm_sum"])
    ]
    return {"wins": len(wins), "rendered_wins": rendered, "values": values}


def summary(request: Request) -> JSONResponse:
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        srow = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        runs = [
            {
                "id": r["id"],
                "started_at": r["started_at"],
                "ended_at": r["ended_at"],
                "end_reason": r["end_reason"],
                "app_version": r["app_version"],
                "browser": r["browser"],
            }
            for r in db.execute(
                "SELECT * FROM runs WHERE session_id = ? ORDER BY id", (session_id,)
            )
        ]
        req = db.execute(
            """SELECT COUNT(*) AS requests,
                      SUM(q.category IS NOT NULL) AS ad_requests,
                      SUM(q.ad_context = 1) AS ad_context_requests,
                      SUM(q.canceled = 0 AND (q.outcome = 'failed' OR q.status >= 400)) AS failed,
                      MAX(q.wall_time) AS last_seen
               FROM requests q JOIN runs u ON u.id = q.run_id WHERE u.session_id = ?""",
            (session_id,),
        ).fetchone()
        ev = db.execute(
            """SELECT SUM(e.type = 'bidResponse') AS bids,
                      SUM(e.type = 'bidWon') AS wins,
                      SUM(e.type = 'adRenderSucceeded') AS rendered,
                      COUNT(*) AS hook_events
               FROM ad_events e JOIN runs u ON u.id = e.run_id
               WHERE u.session_id = ? AND e.library = 'prebid'""",
            (session_id,),
        ).fetchone()
        # The Auctions screen's count (hook auctions plus ones inferred from traffic in runs
        # without hooks), without stitching: the summary is polled live.
        auctions = count_auctions(db, session_id)
        network_bids = db.execute(
            """SELECT COALESCE(SUM(json_array_length(p.data, '$.bids')), 0)
               FROM parsed p JOIN requests q ON q.id = p.request_row
               JOIN runs u ON u.id = q.run_id
               WHERE u.session_id = ? AND p.parser = 'bid_response'""",
            (session_id,),
        ).fetchone()[0]
        versions = [
            r[0]
            for r in db.execute(
                """SELECT DISTINCT e.library_version FROM ad_events e
                   JOIN runs u ON u.id = e.run_id
                   WHERE u.session_id = ? AND e.library = 'prebid'
                   AND e.library_version IS NOT NULL ORDER BY 1""",
                (session_id,),
            )
        ]
        console_errors = db.execute(
            """SELECT COUNT(*) FROM console c JOIN runs u ON u.id = c.run_id
               WHERE u.session_id = ? AND c.level = 'error'""",
            (session_id,),
        ).fetchone()[0]
        money = _observed_value(db, session_id)
        sites = sites_by_session(db, session_id).get(session_id, [])

    started = srow["started_at"]
    # No end yet: live, or a capture that died. Use the last request seen, not the clock, so
    # an abandoned session does not grow forever.
    end = srow["ended_at"] or req["last_seen"] or started
    duration_s = round(max(0.0, end - started), 1)
    hours = duration_s / 3600
    hook_bids = ev["bids"] or 0
    requests_n = req["requests"] or 0
    ad_requests = req["ad_requests"] or 0
    for v in money["values"]:
        v["per_hour"] = round(v["value"] / hours, 6) if hours > 0 else None
    return JSONResponse(
        {
            "session": {**_session_row(srow), "runs": runs},
            "duration_s": duration_s,
            "requests": requests_n,
            "ad_requests": ad_requests,
            "ad_share": round(100 * ad_requests / requests_n, 1) if requests_n else None,
            "ad_context_requests": req["ad_context_requests"] or 0,
            "failed_requests": req["failed"] or 0,
            "console_errors": console_errors,
            "prebid_versions": versions,
            "sites": sites,
            "hook_events": ev["hook_events"] or 0,
            "auctions": auctions["hook"] + auctions["inferred"],
            "auctions_hook": auctions["hook"],
            "auctions_inferred": auctions["inferred"],
            # Hook bids when Prebid hooks ran; otherwise bids parsed from bid responses.
            "bids": hook_bids if hook_bids else network_bids,
            "bids_source": "hook" if hook_bids else ("network" if network_bids else None),
            "network_bids": network_bids,
            "wins": ev["wins"] or 0,
            "rendered": ev["rendered"] or 0,
            "observed_value": {
                "label": "observed Prebid value",
                "note": "Sum of bidWon CPM / 1000 for wins that rendered. Not revenue.",
                "rendered_wins": money["rendered_wins"],
                "values": money["values"],
            },
        }
    )


routes: list[BaseRoute] = [
    Route("/api/sessions", list_sessions),
    Route("/api/sessions/{session}/summary", summary),
]
