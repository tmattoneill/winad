"""Console messages, grouped and linked to requests.

GET /api/sessions/{id}/console?q=&group=message|none&level=&app=&order=&key=&run=&cursor=&limit=

    q       console filter (see api/console_queries.py): free text, vendor:, level:, is:error,
            is:warning, is:linked, is:adctx, is:exception, source:, host:, "-" and commas
    group   "message" (default): one row per normalised message, with counts, first/last
            seen, level mix, vendor, linked requests and a histogram over the session;
            "none": the entries themselves, in time order, paged with `cursor`
    level   comma list of buckets to show (error,warning,info,verbose); default all.
            `counts` is computed before this filter so the level chips keep their numbers
    app     "0" hides app messages (not ad context and not attributed to an ad vendor)
    order   "vendor" (default: ad-vendor errors first, then by count) or "count"
    key     with group=none: only the entries of one group (its `key`)
    run     limit to one run

Response: {session_id, group, total, groups | items, next_cursor, counts: {error, warning,
info, verbose}, hidden: {level, app}, timeline: {start, end, bin_s, errors: [..]},
query: {q, terms, errors}}. Entry: {id, run_id, kind, level, bucket, source, text, url, line,
col, stack, wall_time, truncated, network_request_id, target: {type, url, title, ad_context},
vendor, category, ad_context, request: {row, method, url, host, path, status, failed,
cors_error, ...} | null, link: "network_request_id" | "url" | null, group}.
"""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.api.console_queries import (
    BUCKETS,
    LEVEL_ALIASES,
    compile_console_query,
    group_entries,
    histogram,
    load_entries,
)
from winad.api.store import BadRequest, connect, page, page_params, resolve_session

TIMELINE_BINS = 30


def _levels(raw: str | None) -> set[str]:
    if not raw:
        return set(BUCKETS)
    out: set[str] = set()
    for part in raw.split(","):
        part = part.strip().lower()
        if not part:
            continue
        b = LEVEL_ALIASES.get(part)
        if b is None:
            raise BadRequest(f"Unknown level {part!r}; use {', '.join(BUCKETS)}.")
        out.add(b)
    return out or set(BUCKETS)


def console(request: Request) -> JSONResponse:
    params = request.query_params
    group = params.get("group") or "message"
    if group not in ("message", "none"):
        raise BadRequest("group must be message or none.")
    order = params.get("order") or "vendor"
    if order not in ("vendor", "count"):
        raise BadRequest("order must be vendor or count.")
    levels = _levels(params.get("level"))
    hide_app = params.get("app") in ("0", "false", "no")
    run_raw = params.get("run")
    if run_raw and not (run_raw.isascii() and run_raw.isdigit()):
        raise BadRequest("run must be a run id.")
    classifier = request.app.state.classifier
    flt = compile_console_query(params.get("q"), classifier.resolve)
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        srow = db.execute(
            "SELECT started_at, ended_at FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        entries = load_entries(db, session_id, classifier, int(run_raw) if run_raw else None)
    times = [e.row["wall_time"] for e in entries if e.row["wall_time"] is not None]
    start = srow["started_at"] if srow["started_at"] is not None else min(times, default=0.0)
    end = srow["ended_at"] or max(times, default=start)
    end = max(end, max(times, default=end), start + 1)

    matched = [e for e in entries if flt(e)]
    hidden_app = 0
    if hide_app:
        kept = [e for e in matched if e.ad_context]
        hidden_app = len(matched) - len(kept)
        matched = kept
    counts = {b: 0 for b in BUCKETS}
    for e in matched:
        counts[e.bucket] += 1
    shown = [e for e in matched if e.bucket in levels]
    timeline = {
        "start": start,
        "end": end,
        "bin_s": (end - start) / TIMELINE_BINS,
        "errors": histogram(
            (e.row["wall_time"] for e in matched if e.bucket == "error"), start, end, TIMELINE_BINS
        ),
    }
    out: dict[str, Any] = {
        "session_id": session_id,
        "group": group,
        "total": len(shown),
        "counts": counts,
        "hidden": {"level": len(matched) - len(shown), "app": hidden_app},
        "timeline": timeline,
        "query": {
            "q": params.get("q") or "",
            "terms": flt.terms,
            "errors": [e.as_dict() for e in flt.errors],
        },
        "next_cursor": None,
    }
    if group == "message":
        out["groups"] = group_entries(shown, start, end, order)
    else:
        key = params.get("key")
        if key:
            shown = [e for e in shown if e.key == key]
            out["total"] = len(shown)
        limit, offset = page_params(params)
        items, next_cursor = page(
            [e.as_dict() for e in shown[offset : offset + limit + 1]], limit, offset
        )
        out["items"] = items
        out["next_cursor"] = next_cursor
    return JSONResponse(out)


routes: list[BaseRoute] = [Route("/api/sessions/{session}/console", console)]
