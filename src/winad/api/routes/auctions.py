"""Auctions list and waterfall (UI step U4).

GET /api/sessions/{id}/auctions?q=&sort=&cursor=&limit=&run=
    One row per auction: {session_id, items: [row], total, next_cursor, counts, query}.
    A row is `analysis.auctions.list_row`: time, ad units (refresh index per unit), bidders
    asked / responded / bid, top bid, Prebid winner, GAM yes/no, rendered, viewable, result,
    duration and confidence ("hook" or "inferred").
    Sort keys: time n unit asked bids top duration result (prefix "-" for descending);
    default "-time" (newest first).
GET /api/sessions/{id}/auctions/{auction_id}
    The full stitched auction (`analysis.auctions.stitch_session`): bidder bars with start
    and end offsets in ms from auctionInit, their network rows, Prebid Server calls and
    seats, per ad unit the targeting snapshot, GAM request, GPT render and viewable markers,
    plus `notes`. Every value says where it came from (hook / network / inferred).

Filter language for `q` (a subset of spec section 6, applied to auctions):

    bidder:X     an asked bidder's code or vendor contains X (or X is a bidder code/vendor)
    unit:X       an ad unit code or GPT path contains X
    is:won       a Prebid win          is:timeout   a bidder timed out
    is:late      a late bid            is:rendered  rendered (GPT filled or Prebid render)
    is:viewable  viewable              is:gam       a GAM request was joined
    is:inferred  timing-based (no hooks)   is:hook  built from Prebid hook events
    cpm>N cpm<N  top bid CPM (also >= <=)
    free text    auction id, ad unit or bidder contains it
    -term        negation;  a,b  OR within a field

Unknown fields and bad values come back in `query.errors`, never silently ignored.

Stitching runs at request time over the read-only store and is cached per session until the
session's rows change (a live capture) or analysis rewrites them, so paging and opening
auctions stays fast on a soak.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.analysis.auctions import list_row, stitch_session
from winad.api.freshness import analysis_stamp, register_cache
from winad.api.store import BadRequest, NotFound, connect, page, page_params, resolve_session
from winad.core.classifier import Classifier
from winad.core.query import QueryError, tokenize

FIELDS = ("bidder", "vendor", "unit", "is", "cpm")
IS_VALUES = ("won", "timeout", "late", "rendered", "viewable", "gam", "inferred", "hook")
_TERM = re.compile(r"^(?P<neg>-?)(?P<field>[a-z_]+)(?P<op>:|>=|<=|>|<)(?P<value>.*)$", re.S)

SORTS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "time": lambda r: r["time"],
    "n": lambda r: r["n"],
    "unit": lambda r: ",".join(u["gpt_path"] or u["code"] or "" for u in r["ad_units"]),
    "asked": lambda r: r["asked"],
    "bids": lambda r: r["bids"],
    "top": lambda r: (r["top_bid"] or {}).get("cpm"),
    "duration": lambda r: r["duration_ms"],
    "result": lambda r: r["result"],
}

# -- cache -----------------------------------------------------------------------------------

_CACHE_SIZE = 6
_cache: OrderedDict[tuple[Any, ...], list[dict[str, Any]]] = OrderedDict()
_lock = threading.Lock()


def _clear() -> None:
    with _lock:
        _cache.clear()


register_cache(_clear)


def _version(db: sqlite3.Connection, session_id: int) -> tuple[Any, ...]:
    """Changes whenever the session gains rows (a live capture) or is re-analysed. Analysis
    changes values in place and moves no id, which the stamp catches."""
    req = db.execute(
        """SELECT COUNT(*), MAX(q.id) FROM requests q JOIN runs u ON u.id = q.run_id
           WHERE u.session_id = ?""",
        (session_id,),
    ).fetchone()
    ev = db.execute(
        """SELECT COUNT(*), MAX(e.id) FROM ad_events e JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ?""",
        (session_id,),
    ).fetchone()
    return (tuple(req), tuple(ev), analysis_stamp(db, session_id))


def session_auctions(
    db_path: Path, db: sqlite3.Connection, session_id: int, classifier: Classifier
) -> list[dict[str, Any]]:
    key = (str(db_path), session_id, _version(db, session_id))
    with _lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return hit
    auctions = stitch_session(db, session_id, classifier)
    with _lock:
        for old in [k for k in _cache if k[:2] == key[:2]]:
            del _cache[old]
        _cache[key] = auctions
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return auctions


# -- filtering -------------------------------------------------------------------------------


def _bidder_match(row: dict[str, Any], value: str, resolve: Callable[[str], list[str]]) -> bool:
    v = value.lower()
    names = {n.lower() for n in resolve(value)}
    return any(v in b.lower() for b in row["bidders"]) or any(
        v in x.lower() or x.lower() in names for x in row["vendors"]
    )


def _unit_match(row: dict[str, Any], value: str) -> bool:
    v = value.lower()
    return any(v in (u["code"] or "").lower() or v in (u["gpt_path"] or "").lower()
               for u in row["ad_units"])  # fmt: skip


def _is_match(row: dict[str, Any], value: str) -> bool:
    v = value.lower()
    if v not in IS_VALUES:
        raise ValueError(f"is: takes {', '.join(IS_VALUES)}, not {value!r}")
    return {
        "won": row["wins"] > 0,
        "timeout": bool(row["timed_out"]),
        "late": bool(row["late"]),
        "rendered": bool(row["rendered"]),
        "viewable": bool(row["viewable"]),
        "gam": bool(row["gam"]),
        "inferred": row["confidence"] == "inferred",
        "hook": row["confidence"] == "hook",
    }[v]


def _cpm_match(row: dict[str, Any], op: str, value: str) -> bool:
    try:
        number = float(value)
    except ValueError:
        raise ValueError(f"cpm needs a number, not {value!r}") from None
    cpm = (row["top_bid"] or {}).get("cpm")
    if cpm is None:
        return False
    return {">": cpm > number, "<": cpm < number, ">=": cpm >= number, "<=": cpm <= number}[op]


def _text_match(row: dict[str, Any], value: str) -> bool:
    v = value.lower()
    return (
        v in row["id"].lower()
        or _unit_match(row, value)
        or any(v in b.lower() for b in row["bidders"] + row["vendors"])
    )


def compile_filter(
    q: str | None, resolve: Callable[[str], list[str]]
) -> tuple[Callable[[dict[str, Any]], bool], list[QueryError], list[str]]:
    """A predicate over list rows, the errors and the applied terms."""
    preds: list[Callable[[dict[str, Any]], bool]] = []
    errors: list[QueryError] = []
    terms: list[str] = []
    for token in tokenize(q or ""):
        if not token or token == "-":
            continue
        m = _TERM.match(token)
        if m and not m.group("value").startswith("//"):
            negate = m.group("neg") == "-"
            name, op, raw = m.group("field"), m.group("op"), m.group("value")
            if name not in FIELDS:
                errors.append(QueryError(token, f"unknown field {name!r} for auctions"))
                continue
            if op != ":" and name != "cpm":
                errors.append(QueryError(token, f"{name} does not take {op}"))
                continue
            if op == ":" and name == "cpm":
                errors.append(QueryError(token, "use cpm>N or cpm<N"))
                continue
            values = [v for v in raw.split(",") if v] if op == ":" else [raw]
            if not values:
                errors.append(QueryError(token, f"{name} needs a value"))
                continue
            try:
                if name == "is":
                    for v in values:
                        _is_match({"wins": 0, "timed_out": 0, "late": 0, "rendered": 0,
                                   "viewable": 0, "gam": 0, "confidence": ""}, v)  # fmt: skip
                if name == "cpm":
                    float(raw)
            except ValueError as exc:
                errors.append(QueryError(token, str(exc)))
                continue

            def field_pred(
                row: dict[str, Any], name: str = name, op: str = op, values: list[str] = values
            ) -> bool:
                if name in ("bidder", "vendor"):
                    return any(_bidder_match(row, v, resolve) for v in values)
                if name == "unit":
                    return any(_unit_match(row, v) for v in values)
                if name == "is":
                    return any(_is_match(row, v) for v in values)
                return _cpm_match(row, op, values[0])

            pred: Callable[[dict[str, Any]], bool] = field_pred
        else:
            negate = token.startswith("-") and len(token) > 1
            text = token[1:] if negate else token

            def text_pred(row: dict[str, Any], text: str = text) -> bool:
                return _text_match(row, text)

            pred = text_pred

        if negate:
            preds.append(lambda row, p=pred: not p(row))
        else:
            preds.append(pred)
        terms.append(token)
    return (lambda row: all(p(row) for p in preds)), errors, terms


def _sorted(rows: list[dict[str, Any]], sort: str | None) -> list[dict[str, Any]]:
    sort = sort or "-time"
    desc = sort.startswith("-")
    key = sort.lstrip("-")
    if key not in SORTS:
        raise BadRequest(f"Unknown sort {key!r}; use one of {', '.join(SORTS)}.")
    get = SORTS[key]
    present = [r for r in rows if get(r) is not None]
    missing = [r for r in rows if get(r) is None]  # always last
    present.sort(key=lambda r: (get(r), r["n"]), reverse=desc)
    return present + missing


# -- handlers --------------------------------------------------------------------------------


def list_auctions(request: Request) -> JSONResponse:
    state = request.app.state
    params = request.query_params
    limit, offset = page_params(params)
    run = params.get("run")
    with connect(state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        auctions = session_auctions(state.db_path, db, session_id, state.classifier)
    rows = [list_row(a) for a in auctions]
    if run not in (None, ""):
        try:
            run_id = int(run)
        except ValueError:
            raise BadRequest("run must be a number.") from None
        rows = [r for r in rows if r["run_id"] == run_id]
    q = params.get("q") or ""
    match, errors, terms = compile_filter(q, state.classifier.resolve)
    matched = [r for r in rows if match(r)]
    ordered = _sorted(matched, params.get("sort"))
    items, next_cursor = page(ordered[offset : offset + limit + 1], limit, offset)
    return JSONResponse(
        {
            "session_id": session_id,
            "items": items,
            "total": len(matched),
            "next_cursor": next_cursor,
            "counts": {
                "auctions": len(rows),
                "hook": sum(r["confidence"] == "hook" for r in rows),
                "inferred": sum(r["confidence"] == "inferred" for r in rows),
                "wins": sum(r["wins"] for r in rows),
            },
            "query": {"q": q, "terms": terms, "errors": [e.as_dict() for e in errors]},
        }
    )


def auction_detail(request: Request) -> JSONResponse:
    state = request.app.state
    auction_id = request.path_params["auction_id"]
    with connect(state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        auctions = session_auctions(state.db_path, db, session_id, state.classifier)
    for i, a in enumerate(auctions):
        if a["id"] == auction_id:
            prev_a = auctions[i - 1] if i > 0 else None
            return JSONResponse(
                {
                    "session_id": session_id,
                    "auction": a,
                    "previous": ({"id": prev_a["id"], "time": prev_a["time"]} if prev_a else None),
                }
            )
    raise NotFound(f"Auction {auction_id!r} not found in session {session_id}.")


routes: list[BaseRoute] = [
    Route("/api/sessions/{session}/auctions", list_auctions),
    Route("/api/sessions/{session}/auctions/{auction_id}", auction_detail),
]
