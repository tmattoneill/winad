"""Requests: the filtered list, one request in full (the drawer), and stored blobs.

GET /api/sessions/{id}/requests?q=&sort=&cursor=&limit=&run=
    Compact rows for a table. `q` is the filter language (core/query.py); unknown terms come
    back in `query.errors`. `sort` is a column key (time, ms, status, size, vendor, host,
    method, type, id), "-" prefix for descending; default "time".
GET /api/requests/{row}
    Everything stored about one request row: columns, headers (main and raw), bodies
    (decoded text or base64, capped), parser output, console lines with the same network
    request id, and the redirect chain it belongs to.
GET /api/blobs/{sha256}
    A stored blob. Images are served with their type; anything else as an inert download.
    SVG is an image only for `<img>` loads (Sec-Fetch-Dest: image), sandboxed; any other
    destination (a navigation, a frame) gets the inert download.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from winad.api.store import (
    BadRequest,
    NotFound,
    body_json,
    connect,
    loads,
    page,
    page_params,
    resolve_session,
)
from winad.core import outcome
from winad.core.query import PATH_SQL, compile_query
from winad.storage.codec import decompress

SORTS = {
    "time": "q.wall_time",
    "id": "q.id",
    "ms": "q.duration_ms",
    "status": "q.status",
    "size": "q.encoded_data_length",
    "vendor": "q.vendor",
    "host": "q.host",
    "method": "q.method",
    "type": "q.resource_type",
}

LIST_COLUMNS = f"""q.id, q.run_id, q.request_id, q.hop, q.kind, q.wall_time, q.method, q.url,
    q.host, {PATH_SQL} AS path, q.resource_type, q.vendor, q.category, q.status, q.status_text,
    q.mime_type, q.duration_ms, q.encoded_data_length, q.outcome, q.canceled, q.error_text,
    q.ad_context, q.partial, q.from_disk_cache, q.from_memory_cache"""


def _failed(row: sqlite3.Row | dict[str, Any]) -> bool:
    return outcome.row_failed(row)


def _list_row(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    for key in ("canceled", "ad_context", "partial", "from_disk_cache", "from_memory_cache"):
        out[key] = bool(out[key])
    out["failed"] = _failed(row)
    return out


def _order(sort: str | None) -> str:
    sort = sort or "time"
    desc = sort.startswith("-")
    key = sort.lstrip("-")
    if key not in SORTS:
        raise BadRequest(f"Unknown sort {key!r}; use one of {', '.join(SORTS)}.")
    direction = "DESC" if desc else "ASC"
    # NULLs last either way; q.id breaks ties so pages are stable.
    return f"{SORTS[key]} IS NULL, {SORTS[key]} {direction}, q.id {direction}"


def list_requests(request: Request) -> JSONResponse:
    params = request.query_params
    limit, offset = page_params(params)
    compiled = compile_query(params.get("q"), request.app.state.classifier.resolve)
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        where = ["u.session_id = ?", f"({compiled.where})"]
        args: list[Any] = [session_id, *compiled.params]
        run = params.get("run")
        if run:
            # isdigit() alone accepts "²", which int() then rejects: a 500, not a 400.
            if not (run.isascii() and run.isdigit()):
                raise BadRequest("run must be a run id.")
            where.append("q.run_id = ?")
            args.append(int(run))
        base = f"FROM requests q JOIN runs u ON u.id = q.run_id WHERE {' AND '.join(where)}"
        total = db.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
        rows = db.execute(
            f"SELECT {LIST_COLUMNS} {base} ORDER BY {_order(params.get('sort'))} LIMIT ? OFFSET ?",
            [*args, limit + 1, offset],
        ).fetchall()
    items, next_cursor = page([_list_row(r) for r in rows], limit, offset)
    return JSONResponse(
        {
            "session_id": session_id,
            "items": items,
            "total": total,
            "next_cursor": next_cursor,
            "query": {
                "q": params.get("q") or "",
                "terms": compiled.terms,
                "errors": [e.as_dict() for e in compiled.errors],
            },
        }
    )


def _headers(db: sqlite3.Connection, row_id: int) -> dict[str, Any]:
    out: dict[str, Any] = {"request": {}, "response": {}}
    for h in db.execute(
        "SELECT direction, source, headers, extra FROM headers WHERE request_row = ?", (row_id,)
    ):
        out.setdefault(h["direction"], {})[h["source"]] = {
            "headers": loads(h["headers"]),
            "extra": loads(h["extra"]),
        }
    return out


def _chain(db: sqlite3.Connection, req: sqlite3.Row) -> list[dict[str, Any]]:
    """The redirect chain a row belongs to. Hops of one chain have consecutive seq numbers
    for the same request id; hop 0 starts it (request ids are reused later, so stop at the
    next hop 0)."""
    start = req["seq"] - req["hop"]
    rows = db.execute(
        """SELECT q.id, q.hop, q.seq, q.method, q.url, q.status, q.redirect_url, q.duration_ms
            FROM requests q WHERE q.run_id = ? AND q.request_id = ? AND q.seq >= ?
            ORDER BY q.seq LIMIT 50""",
        (req["run_id"], req["request_id"], start),
    ).fetchall()
    chain: list[dict[str, Any]] = []
    for r in rows:
        if chain and r["hop"] == 0:
            break
        chain.append(dict(r))
    return chain if len(chain) > 1 else []


def request_detail(request: Request) -> JSONResponse:
    try:
        row_id = int(request.path_params["row"])
    except ValueError:
        raise BadRequest("Request row must be a number.") from None
    with connect(request.app.state.db_path) as db:
        req = db.execute(
            "SELECT q.*, u.session_id FROM requests q JOIN runs u ON u.id = q.run_id"
            " WHERE q.id = ?",
            (row_id,),
        ).fetchone()
        if req is None:
            raise NotFound(f"Request {row_id} not found.")
        fields = dict(req)
        for key in ("timing", "initiator", "security", "cors_error"):
            fields[key] = loads(fields[key])
        for key in (
            "partial", "canceled", "ad_context", "has_post_data", "from_disk_cache",
            "from_memory_cache", "from_service_worker", "from_prefetch_cache",
        ):  # fmt: skip
            fields[key] = bool(fields[key])
        fields["failed"] = _failed(req)
        fields["path"] = db.execute(
            f"SELECT {PATH_SQL} FROM requests q WHERE q.id = ?", (row_id,)
        ).fetchone()[0]
        bodies: dict[str, Any] = {"request": None, "response": None}
        for b in db.execute(
            "SELECT * FROM bodies WHERE request_row = ? ORDER BY id", (row_id,)
        ).fetchall():
            if bodies.get(b["direction"]) is None:
                bodies[b["direction"]] = body_json(db, b)
        parsed = [
            {"parser": p["parser"], "version": p["version"], "data": loads(p["data"])}
            for p in db.execute(
                "SELECT parser, version, data FROM parsed WHERE request_row = ? ORDER BY parser",
                (row_id,),
            )
        ]
        console = [
            {**dict(c), "stack": loads(c["stack"]), "truncated": bool(c["truncated"])}
            for c in db.execute(
                """SELECT id, kind, level, source, text, url, line, col, stack, wall_time,
                          truncated
                   FROM console WHERE run_id = ? AND network_request_id = ?
                   ORDER BY wall_time, id LIMIT 200""",
                (req["run_id"], req["request_id"]),
            )
        ]
        target = db.execute(
            "SELECT type, url, title FROM targets WHERE run_id = ? AND cdp_session_id = ?",
            (req["run_id"], req["cdp_session_id"]),
        ).fetchone()
        frames = None
        if req["kind"] == "websocket":
            frames = db.execute(
                "SELECT COUNT(*) FROM websocket_frames WHERE run_id = ? AND request_id = ?",
                (req["run_id"], req["request_id"]),
            ).fetchone()[0]
        chain = _chain(db, req)
        headers = _headers(db, row_id)
    return JSONResponse(
        {
            "request": fields,
            "target": dict(target) if target else None,
            "headers": headers,
            "bodies": bodies,
            "parsed": parsed,
            "console": console,
            "redirects": chain,
            "websocket_frames": frames,
        }
    )


def blob(request: Request) -> Response:
    sha = request.path_params["sha256"].lower()
    if not (len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)):
        raise BadRequest("Not a sha256.")
    with connect(request.app.state.db_path) as db:
        row = db.execute(
            "SELECT mime_type, codec, data FROM blobs WHERE sha256 = ?", (sha,)
        ).fetchone()
        if row is None:
            raise NotFound(f"Blob {sha} not found.")
        data = decompress(row["data"], row["codec"])
    mime = row["mime_type"] or "application/octet-stream"
    headers = {
        "Cache-Control": "private, max-age=86400, immutable",
        # Stored content is evidence, never a page: no scripts, no sub-resources.
        "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; sandbox",
    }
    if mime == "image/svg+xml":
        # SVG is served as an image only for <img> loads, where browsers run no script and
        # fetch nothing. Anything else (a navigation, a frame, an object) gets an inert
        # download, so stored SVG never renders as a document. The CSP sandbox is a second
        # wall should a browser render it anyway.
        headers["Vary"] = "Sec-Fetch-Dest"
        dest = request.headers.get("sec-fetch-dest", "").lower()
        if dest in ("image", ""):
            headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
            )
            headers["Content-Disposition"] = f'inline; filename="{sha}.svg"'
            headers["Cross-Origin-Resource-Policy"] = "same-origin"
            return Response(data, media_type=mime, headers=headers)
    if not mime.startswith("image/") or mime == "image/svg+xml":
        headers["Content-Disposition"] = f'attachment; filename="{sha[:12]}.bin"'
        headers["X-WinAd-Mime"] = mime
        mime = "application/octet-stream"
    return Response(data, media_type=mime, headers=headers)


routes: list[BaseRoute] = [
    Route("/api/sessions/{session}/requests", list_requests),
    Route("/api/requests/{row}", request_detail),
    Route("/api/blobs/{sha256}", blob),
]
