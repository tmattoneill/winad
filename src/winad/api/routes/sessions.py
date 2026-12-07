"""Sessions: the list for the picker, and the summary numbers for the header and ticker.

GET /api/sessions                    every session, newest first, with the app captured (profile
                                     display name, browser) and the sites visited (hosts)
GET /api/sessions/{id}/summary       duration, request counts, auctions (hook plus inferred, as
                                     the Auctions screen counts them), bids, wins and the
                                     observed Prebid value (spec section 3). {id} may be
                                     "latest".

The session list is polled every few seconds and the summary of a live session every three,
so their cost matters on a long capture. Numbers for a session that has ended change only when
analysis rewrites it, so they are kept in a `ClosedSessionCache` (see `api/freshness.py`);
only a live session is counted on each call. Even then, the auction count (the dearest part)
is redone only when the session has gained a row since the last call.

Money follows spec section 3: observed Prebid value is the sum of bidWon CPM / 1000 for wins
that rendered (a Prebid adRenderSucceeded for the same adId), per currency, never summed
across currencies.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from typing import Any

import yaml
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.analysis.auctions import count_auctions
from winad.analysis.sites import sites_by_session
from winad.api.freshness import ClosedSessionCache
from winad.api.store import connect, resolve_session
from winad.core.outcome import FAILED_SQL
from winad.profiles import load_profile


def _app_name(profile: str, memo: dict[str, str] | None = None) -> str:
    """The profile's display name ("Medal", "Chrome"), or its name if it no longer loads.
    `memo` keeps names for the length of one request, so a list of sessions that share a
    profile reads its file once."""
    if memo is not None and profile in memo:
        return memo[profile]
    try:
        name = load_profile(profile).display_name
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
        # A profile file that is gone or broken must not take the session list down.
        name = profile
    if memo is not None:
        memo[profile] = name
    return name


def _session_row(row: sqlite3.Row, names: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "label": row["label"],
        "profile": row["profile"],
        "app": _app_name(row["profile"], names),
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "end_reason": row["end_reason"],
        "live": row["ended_at"] is None,
    }


def _minutes(started: float | None, ended: float | None) -> float | None:
    if started is None or ended is None:
        return None
    return round(max(0.0, ended - started) / 60, 1)


# Per-session numbers of the list for sessions that have ended: {requests, ad_requests,
# ad_context_requests, last_seen, versions, sites}.
_closed_stats = ClosedSessionCache()


def _session_stats(db: sqlite3.Connection, ids: list[int]) -> dict[int, dict[str, Any]]:
    """The list's per-session numbers for `ids`, in a fixed number of queries (not one set per
    session). CROSS JOIN keeps SQLite on the sessions' runs and the (run_id, wall_time) index
    rather than scanning every session's requests."""
    marks = ",".join("?" * len(ids))
    stats: dict[int, dict[str, Any]] = {
        sid: {
            "requests": 0,
            "ad_requests": 0,
            "ad_context_requests": 0,
            "last_seen": None,
            "versions": [],
            "sites": [],
        }
        for sid in ids
    }
    for r in db.execute(
        f"""SELECT u.session_id, COUNT(*), SUM(q.category IS NOT NULL), SUM(q.ad_context = 1),
                   MAX(q.wall_time)
            FROM runs u CROSS JOIN requests q ON q.run_id = u.id
            WHERE u.session_id IN ({marks}) GROUP BY u.session_id""",
        ids,
    ):
        stats[r[0]].update(
            requests=r[1], ad_requests=r[2] or 0, ad_context_requests=r[3] or 0, last_seen=r[4]
        )
    for r in db.execute(
        f"""SELECT DISTINCT u.session_id, e.library_version
            FROM runs u CROSS JOIN ad_events e ON e.run_id = u.id
            WHERE u.session_id IN ({marks}) AND e.library = 'prebid'
            AND e.library_version IS NOT NULL ORDER BY 1, 2""",
        ids,
    ):
        stats[r[0]]["versions"].append(r[1])
    # `sites_by_session` takes one session or all of them; one pass beats one per session.
    sites = sites_by_session(db, ids[0] if len(ids) == 1 else None)
    for sid in ids:
        stats[sid]["sites"] = [s["host"] for s in sites.get(sid, [])]
    return stats


def list_sessions(request: Request) -> JSONResponse:
    db_path = str(request.app.state.db_path)
    with connect(request.app.state.db_path) as db:
        rows = db.execute("SELECT * FROM sessions ORDER BY id DESC").fetchall()
        runs: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for run in db.execute("SELECT id, session_id, browser FROM runs ORDER BY id"):
            runs[run["session_id"]].append(run)
        # A closed session's numbers change only with analysis. Its version (end time and
        # runs) also tells a session apart from an older one that had the same id.
        closed = {
            row["id"]: (row["ended_at"], tuple(r["id"] for r in runs[row["id"]]))
            for row in rows
            if row["ended_at"] is not None
        }
        stats: dict[int, dict[str, Any]] = {}
        for session_id, version in closed.items():
            cached = _closed_stats.get((db_path, session_id), version)
            if cached is not None:
                stats[session_id] = cached
        missing = [row["id"] for row in rows if row["id"] not in stats]
        if missing:
            fresh = _session_stats(db, missing)
            stats.update(fresh)
            for session_id, stat in fresh.items():
                if session_id in closed:
                    _closed_stats.put((db_path, session_id), closed[session_id], stat)
    names: dict[str, str] = {}
    items = []
    for row in rows:
        stat = stats[row["id"]]
        end = row["ended_at"] or stat["last_seen"]
        session_runs = runs[row["id"]]
        items.append(
            {
                **_session_row(row, names),
                "minutes": _minutes(row["started_at"], end),
                "runs": len(session_runs),
                "requests": stat["requests"],
                "ad_requests": stat["ad_requests"],
                "ad_context_requests": stat["ad_context_requests"],
                "prebid_versions": stat["versions"],
                "browser": session_runs[-1]["browser"] if session_runs else None,
                "sites": stat["sites"],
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


# The summary payload of sessions that have ended.
_closed_summaries = ClosedSessionCache()

# The auction count of live sessions, kept until a row arrives (or the rules change).
_live_auctions = ClosedSessionCache(size=8)


def _live_auction_count(db: sqlite3.Connection, db_path: str, session_id: int) -> dict[str, int]:
    """`count_auctions` for a live session, redone only when a row has arrived. It reads
    about 90 ms of a 200 ms summary at 200,000 requests, and the summary is polled every 3 s.

    The version is the newest request id and the newest hook event id: ids only grow, so each
    new row moves one of them, and reading them costs microseconds. A row of another session
    can move them too, which costs only an extra count. The version is read before counting,
    so a row that lands mid-count leaves the entry looking old and the next call counts
    again. A rules edit clears the entry, and the cache drops it after a minute in any case.
    """
    version = tuple(
        db.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]
        for table in ("requests", "ad_events")
    )
    key = (db_path, session_id)
    counted = _live_auctions.get(key, version)
    if counted is None:
        counted = count_auctions(db, session_id)
        _live_auctions.put(key, version, counted)
    return counted


def summary(request: Request) -> JSONResponse:
    db_path = str(request.app.state.db_path)
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        srow = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if srow["ended_at"] is None:
            return JSONResponse(_summary(db, session_id, srow, db_path))
        runs = tuple(
            r[0] for r in db.execute("SELECT id FROM runs WHERE session_id = ?", (session_id,))
        )
        key, version = (db_path, session_id), (srow["ended_at"], runs)
        payload = _closed_summaries.get(key, version)
        if payload is None:
            payload = _summary(db, session_id, srow, db_path)
            _closed_summaries.put(key, version, payload)
    return JSONResponse(payload)


def _summary(
    db: sqlite3.Connection, session_id: int, srow: sqlite3.Row, db_path: str
) -> dict[str, Any]:
    runs = [
        {
            "id": r["id"],
            "started_at": r["started_at"],
            "ended_at": r["ended_at"],
            "end_reason": r["end_reason"],
            "app_version": r["app_version"],
            "browser": r["browser"],
        }
        for r in db.execute("SELECT * FROM runs WHERE session_id = ? ORDER BY id", (session_id,))
    ]
    req = db.execute(
        f"""SELECT COUNT(*) AS requests,
                  SUM(q.category IS NOT NULL) AS ad_requests,
                  SUM(q.ad_context = 1) AS ad_context_requests,
                  SUM({FAILED_SQL}) AS failed,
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
    auctions = (
        count_auctions(db, session_id)
        if srow["ended_at"] is not None  # the whole payload is cached
        else _live_auction_count(db, db_path, session_id)
    )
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
    return {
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


routes: list[BaseRoute] = [
    Route("/api/sessions", list_sessions),
    Route("/api/sessions/{session}/summary", summary),
]
