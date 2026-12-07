"""The Live screen's data: an SSE event stream and a per-bidder snapshot.

    GET /api/live/stream?q=&session=           text/event-stream
    GET /api/sessions/{id}/live/bidders?q=     JSON snapshot (rows + meters)

One stream, three sources behind it:

- **bus**: `winad ui` is running the capture itself (`POST /api/capture/start`). Events come
  from the in-process `LiveBus`, including requests still in flight, within a second.
- **poll**: the session is live (no `ended_at`) but captured by another process, normally
  `winad capture medal` in a terminal. New rows of `requests`, `ad_events` and `console` are
  read every second (like `winad tail`), so the stream is about one second behind and only
  sees requests once they complete (no in-flight network requests; "open" then counts Prebid
  requests not yet answered).
- **store**: the session has ended. The stream sends one final snapshot and ends.

SSE events (`event:` name, `data:` JSON):

    hello      {source, session, live, query: {q, terms, errors}, interval}
    snapshot   {session_id, live, final, now, rows, meters, events}   on connect and at the end
    request | request_start | ad_event | console | run | session | target
               one bus event (shapes in `winad.capture.bus`); `row` is the stored row id when
               the event came from the store, else null
    tick       {now, live, rows, meters, counters, dropped, idle_s}   every second while live
    end        {session_id, reason}                                   then the stream closes

Comments (`: keepalive`) are sent every 15 s. A reconnecting EventSource gets a fresh hello and
snapshot, so nothing needs replaying. Each event reaches the browser once: on the bus path the
snapshot's tail and the live queue overlap for the moment of connecting, and the queue skips
what the snapshot already holds.

Filtering (`q`, the query language of `core/query.py`): stored requests are filtered in SQL
with `compile_query`, exactly as the request list. Bus events, hook events and console
errors use `LiveFilter`, a Python predicate over the event fields for the same Phase I terms.
Its limits: `cat:`, `host:`, `path:`, `method:`, `status:`, `type:` and `ms` only match
request events (hook events and console errors have no such fields, so those terms hide
them, and `-term` keeps them); `is:bid` matches network bid requests by category and type
(the parsed bid requests the SQL uses do not exist until analysis) and Prebid bidRequested
events. Bidder rows are filtered by the vendor/bidder, cat and free-text terms only.
"""

from __future__ import annotations

import asyncio
import fnmatch
import heapq
import json
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import BaseRoute, Route

from winad.api.routes.capture import CaptureController, get_controller
from winad.api.store import connect, loads, resolve_session
from winad.capture.bus import (
    BidderBoard,
    ad_event_payload,
    ad_relevant,
    is_console_error,
    is_failed,
    is_network_bid,
)
from winad.core.classifier import Classifier
from winad.core.query import _STATUS_CLASS, _TERM, Compiled, compile_query

TAIL_LIMIT = 200
POLL_INTERVAL = 1.0
HEARTBEAT_S = 15.0
TEXT_CAP = 500

Event = tuple[str | None, Any]  # (event name, payload) or (None, comment text)

# -- the Python predicate ------------------------------------------------------------------


@dataclass(frozen=True)
class _Term:
    field: str  # "" for free text
    op: str
    values: tuple[str, ...]
    negate: bool


class LiveFilter:
    """The query language as a predicate over live event dicts (see the module docstring)."""

    def __init__(self, compiled: Compiled, resolve: Callable[[str], list[str]] | None = None):
        self.resolve = resolve
        self.terms: list[_Term] = []
        self._names: dict[str, set[str]] = {}
        for token in compiled.terms:  # only the terms the compiler accepted
            m = _TERM.match(token)
            if m and not m.group("value").startswith("//"):
                op = m.group("op")
                raw = m.group("value")
                values = tuple(v for v in raw.split(",") if v) if op == ":" else (raw,)
                self.terms.append(_Term(m.group("field"), op, values, m.group("neg") == "-"))
            elif token.startswith("-") and len(token) > 1:
                self.terms.append(_Term("", ":", (token[1:],), True))
            else:
                self.terms.append(_Term("", ":", (token,), False))

    def __bool__(self) -> bool:
        return bool(self.terms)

    def _vendor_names(self, value: str) -> set[str]:
        if value not in self._names:
            names = self.resolve(value) if self.resolve and "*" not in value else []
            self._names[value] = {n.lower() for n in names}
        return self._names[value]

    @staticmethod
    def _contains(text: Any, value: str) -> bool:
        if text is None:
            return False
        text = str(text).lower()
        value = value.lower()
        if "*" in value:
            return fnmatch.fnmatchcase(text, value)
        return value in text

    def _one(self, field: str, op: str, value: str, ev: dict[str, Any]) -> bool:
        kind = ev.get("kind")
        is_request = kind in ("request", "request_start")
        if field == "":
            return any(
                self._contains(ev.get(k), value)
                for k in ("url", "vendor", "host", "bidder", "text", "ad_unit")
            )
        if field in ("vendor", "bidder"):
            vendor = (ev.get("vendor") or "").lower()
            return (
                self._contains(ev.get("vendor"), value)
                or (vendor != "" and vendor in self._vendor_names(value))
                or self._contains(ev.get("bidder"), value)
            )
        if field == "is":
            v = value.lower()
            if v == "failed":
                return bool(ev.get("failed")) if is_request else False
            if v == "adctx":
                return bool(ev.get("ad_context"))
            if v == "bid":
                if is_request:
                    return is_network_bid(ev)
                return kind == "ad_event" and ev.get("type") == "bidRequested"
            return False
        if not is_request:
            return False
        if field == "cat":
            if value.lower() in ("none", "null"):
                return ev.get("category") is None
            return (ev.get("category") or "").lower() == value.lower()
        if field == "host":
            return self._contains(ev.get("host"), value)
        if field == "path":
            url = str(ev.get("url") or "")
            try:
                parts = urlsplit(url)
                path = parts.path or "/"
                if parts.query:
                    path += "?" + parts.query
            except ValueError:
                return False
            pattern = value if value.startswith(("/", "*")) else "/" + value
            return fnmatch.fnmatchcase(path, pattern + "*")
        if field == "method":
            return (ev.get("method") or "").upper() == value.upper()
        if field == "status":
            status = ev.get("status")
            if value.lower() in ("none", "null", "0"):
                return not status
            m = _STATUS_CLASS.match(value)
            if m:
                low = int(m.group(1)) * 100
                return isinstance(status, int) and low <= status <= low + 99
            return value.isdigit() and status == int(value)
        if field == "type":
            if value.lower() in ("websocket", "ws"):
                return (ev.get("type") or "") == "WebSocket"
            return (ev.get("type") or "").lower() == value.lower()
        if field == "ms":
            ms = ev.get("ms")
            if ms is None:
                return False
            number = float(value)
            return {">": ms > number, "<": ms < number, ">=": ms >= number, "<=": ms <= number}[op]
        return False

    def match(self, ev: dict[str, Any]) -> bool:
        for term in self.terms:
            hit = any(self._one(term.field, term.op, v, ev) for v in term.values)
            if hit == term.negate:
                return False
        return True

    def match_row(self, row: dict[str, Any]) -> bool:
        """Bidder rows: vendor/bidder, cat and free-text terms; the rest don't apply."""
        ev = {"kind": "row", "vendor": row["bidder"], "category": row.get("category")}
        for term in self.terms:
            if term.field in ("vendor", "bidder", ""):
                hit = any(self._one(term.field, term.op, v, ev) for v in term.values)
            elif term.field == "cat":
                cat = (row.get("category") or "").lower()
                hit = any(cat == v.lower() for v in term.values)
            else:
                continue
            if hit == term.negate:
                return False
        return True


# -- stored rows as live events --------------------------------------------------------------

_REQUEST_COLS = """q.id, q.run_id, q.request_id, q.seq, q.wall_time, q.vendor, q.category,
    q.host, q.method, q.url, q.resource_type, q.status, q.outcome, q.canceled, q.duration_ms,
    q.encoded_data_length, q.ad_context, q.error_text, q.blocked_reason"""


def request_row_event(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "kind": "request",
        "t": r["wall_time"],
        "row": r["id"],
        "run_id": r["run_id"],
        "request_id": r["request_id"],
        "seq": r["seq"],
        "vendor": r["vendor"],
        "category": r["category"],
        "host": r["host"],
        "method": r["method"],
        "url": r["url"],
        "type": r["resource_type"],
        "status": r["status"],
        "outcome": r["outcome"],
        "failed": is_failed(r["outcome"], r["status"], r["canceled"]),
        "canceled": bool(r["canceled"]),
        "ms": r["duration_ms"],
        "size": r["encoded_data_length"],
        "ad_context": bool(r["ad_context"]),
        "error": r["blocked_reason"] or r["error_text"],
    }


def ad_event_row_event(r: sqlite3.Row) -> dict[str, Any]:
    return ad_event_payload(
        row=r["id"],
        run_id=r["run_id"],
        t=r["wall_time"],
        library=r["library"],
        type_=r["type"],
        auction_id=r["auction_id"],
        ad_unit=r["ad_unit"],
        bidder=r["bidder"],
        vendor=r["vendor"],
        cpm=r["cpm"],
        currency=r["currency"],
        size=r["size"],
        media_type=r["media_type"],
        source=r["source"],
        ttr=r["time_to_respond"],
        status=r["status"],
        payload=loads(r["payload"]),
    )


def console_row_event(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "kind": "console",
        "t": r["wall_time"],
        "row": r["id"],
        "run_id": r["run_id"],
        "level": "error" if r["kind"] == "exception" else r["level"],
        "source": r["source"],
        "text": (r["text"] or "")[:TEXT_CAP],
        "url": r["url"],
    }


def _session_info(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "label": row["label"],
        "profile": row["profile"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "end_reason": row["end_reason"],
        "live": row["ended_at"] is None,
    }


class _Tail:
    """The newest `keep` events by time (all of them when `keep` is None), without holding
    the rest. Events at the same time stay in the order they were added."""

    def __init__(self, keep: int | None):
        self.keep = keep
        self._heap: list[tuple[float, int, dict[str, Any]]] = []
        self._added = 0

    def add(self, event: dict[str, Any]) -> None:
        if self.keep == 0:
            return
        self._added += 1
        item = (event.get("t") or 0, self._added, event)
        if self.keep is None or len(self._heap) < self.keep:
            heapq.heappush(self._heap, item)
        else:
            heapq.heappushpop(self._heap, item)

    def events(self) -> list[dict[str, Any]]:
        return [event for _, _, event in sorted(self._heap, key=lambda item: item[:2])]


class StoreFeed:
    """One session read from the store incrementally: the polling fallback, and (read in one
    go) the after-the-fact snapshot. `poll()` is blocking; run it in a thread."""

    def __init__(
        self,
        db_path: Path,
        session_id: int,
        classifier: Classifier,
        compiled: Compiled,
        live_filter: LiveFilter,
    ):
        self.db_path = db_path
        self.session_id = session_id
        self.compiled = compiled
        self.filter = live_filter
        self.board = BidderBoard(classifier)
        self.session: dict[str, Any] = {}
        self.last_request = 0
        self.last_event = 0
        self.last_console = 0
        self.polls = 0
        self.last_row_at: float | None = None  # wall time of the newest row seen

    @property
    def live(self) -> bool:
        return bool(self.session.get("live"))

    def poll(self, keep: int | None = None) -> list[dict[str, Any]]:
        """New matching tail events (oldest first); folds every new row into the board.

        The first poll of a long session reads all of it, so it is bounded two ways. `keep`
        limits the events handed back to the newest few (the stream shows a tail, the bidder
        snapshot none), so they are not all held and sorted. And the first read skips requests
        that are neither ad traffic nor under an ad page: they cannot change the board or
        enter the tail, and their times come from one MIN/MAX query instead."""
        first = self.polls == 0
        tail = _Tail(keep)
        with connect(self.db_path) as db:
            row = db.execute("SELECT * FROM sessions WHERE id = ?", (self.session_id,)).fetchone()
            if row is None:
                return []
            self.session = _session_info(row)
            runs = "SELECT id FROM runs WHERE session_id = ?"
            only_ads = ""
            if first:
                only_ads = "AND (q.category IS NOT NULL OR q.ad_context = 1)"
                first_t, last_t = db.execute(
                    f"SELECT MIN(q.wall_time), MAX(q.wall_time) FROM requests q"
                    f" WHERE q.run_id IN ({runs})",
                    (self.session_id,),
                ).fetchone()
                for t in (first_t, last_t):
                    self.board._seen(t)  # the board's span, as if every row had been added
                    self._seen(t)
            for r in db.execute(
                f"""SELECT {_REQUEST_COLS}, CASE WHEN {self.compiled.where} THEN 1 ELSE 0 END AS m
                    FROM requests q WHERE q.run_id IN ({runs}) AND q.id > ? {only_ads}
                    ORDER BY q.id""",
                [*self.compiled.params, self.session_id, self.last_request],
            ):
                self.last_request = r["id"]
                ev = request_row_event(r)
                self.board.add_request(ev)
                if r["m"] and ad_relevant(ev["category"], ev["ad_context"]):
                    tail.add(ev)
                self._seen(ev["t"])
            for r in db.execute(
                f"SELECT * FROM ad_events WHERE run_id IN ({runs}) AND id > ? ORDER BY id",
                (self.session_id, self.last_event),
            ):
                self.last_event = r["id"]
                ev = ad_event_row_event(r)
                self.board.add_ad_event(ev)
                if self.filter.match(ev):
                    tail.add(ev)
                self._seen(ev["t"])
            for r in db.execute(
                f"""SELECT id, run_id, kind, level, source, text, url, wall_time FROM console
                    WHERE run_id IN ({runs}) AND id > ? ORDER BY id""",
                (self.session_id, self.last_console),
            ):
                self.last_console = r["id"]
                ev = console_row_event(r)
                if is_console_error(ev) and self.filter.match(ev):
                    tail.add(ev)
                self._seen(ev["t"])
            if self.polls == 0 and not self.live:
                self._buyers(db)
        self.polls += 1
        return tail.events()

    def _seen(self, t: float | None) -> None:
        if t is not None and (self.last_row_at is None or t > self.last_row_at):
            self.last_row_at = t

    def _buyers(self, db: sqlite3.Connection) -> None:
        """After analysis: who bought through other bidders (parsed bid responses)."""
        buyers: list[str] = []
        for r in db.execute(
            """SELECT p.data, q.vendor FROM parsed p JOIN requests q ON q.id = p.request_row
               WHERE p.parser = 'bid_response' AND q.run_id IN
               (SELECT id FROM runs WHERE session_id = ?)""",
            (self.session_id,),
        ):
            data = loads(r["data"])
            if not isinstance(data, dict):
                continue
            for bid in data.get("bids") or []:
                if isinstance(bid, dict):
                    buyers += [b for b in bid.get("buyers") or [] if b and b != r["vendor"]]
        self.board.add_buyers(buyers)

    def now(self) -> float:
        if self.live:
            return time.time()
        return self.session.get("ended_at") or self.board.last_t or time.time()


# -- snapshots -------------------------------------------------------------------------------


def _board_view(
    board: BidderBoard,
    live_filter: LiveFilter,
    *,
    now: float,
    live: bool,
    started_at: float | None,
) -> dict[str, Any]:
    rows = [r for r in board.rows(now, live=live) if live_filter.match_row(r)]
    meters = board.meters(now, started_at=started_at, live=live, rows=rows)
    return {"now": now, "rows": rows, "meters": meters}


def _query_info(q: str, compiled: Compiled) -> dict[str, Any]:
    return {"q": q, "terms": compiled.terms, "errors": [e.as_dict() for e in compiled.errors]}


def _resolve(db_path: Path, value: str | None) -> dict[str, Any]:
    with connect(db_path) as db:
        session_id = resolve_session(db, value)
        row = db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return _session_info(row)


def _bus_session(ctl: CaptureController | None, value: str | None) -> int | None:
    """The in-process capture's session, if the request is for it."""
    if ctl is None or not ctl.running or ctl.session_id is None:
        return None
    if value in (None, "", "latest"):
        return ctl.session_id
    try:
        return ctl.session_id if int(value) == ctl.session_id else None
    except ValueError:
        return None


def _store_snapshot(
    app: Any, value: str | None, compiled: Compiled, live_filter: LiveFilter
) -> dict[str, Any]:
    """Blocking: read the session from the store into a fresh board and build its view."""
    info = _resolve(app.state.db_path, value)
    feed = StoreFeed(app.state.db_path, info["id"], app.state.classifier, compiled, live_filter)
    feed.poll(keep=0)  # the snapshot has no tail
    view = _board_view(
        feed.board, live_filter, now=feed.now(), live=feed.live, started_at=info["started_at"]
    )
    return {"session_id": info["id"], "live": feed.live, "source": "store", **view}


async def bidders(request: Request) -> JSONResponse:
    # Async so the bus board is read on the event loop, where the capture's tasks change it.
    # Read from a worker thread, it raced them ("dictionary changed size during iteration").
    # The store path builds its own board and reads blocking, so it runs in a thread.
    app = request.app
    q = request.query_params.get("q", "")
    compiled = compile_query(q, app.state.classifier.resolve)
    live_filter = LiveFilter(compiled, app.state.classifier.resolve)
    ctl = get_controller(app, create=False)
    value = request.path_params["session"]
    bus_sid = _bus_session(ctl, value)
    if ctl is not None and bus_sid is not None:
        view = _board_view(
            ctl.board, live_filter, now=time.time(), live=True, started_at=ctl.started_at
        )
        return JSONResponse(
            {"session_id": bus_sid, "live": True, "source": "bus", **view,
             "query": _query_info(q, compiled)}
        )  # fmt: skip
    snapshot = await asyncio.to_thread(_store_snapshot, app, value, compiled, live_filter)
    return JSONResponse({**snapshot, "query": _query_info(q, compiled)})


# -- the stream ------------------------------------------------------------------------------


async def live_events(
    app: Any,
    session: str | None,
    q: str,
    *,
    disconnected: Callable[[], Awaitable[bool]],
    interval: float = POLL_INTERVAL,
    heartbeat: float = HEARTBEAT_S,
) -> AsyncIterator[Event]:
    """The stream as (event, payload) pairs; (None, text) is a comment."""
    db_path: Path = app.state.db_path
    classifier: Classifier = app.state.classifier
    compiled = compile_query(q, classifier.resolve)
    live_filter = LiveFilter(compiled, classifier.resolve)
    query = _query_info(q, compiled)
    ctl = get_controller(app, create=False)
    bus_sid = _bus_session(ctl, session)
    last_beat = time.monotonic()

    if ctl is not None and bus_sid is not None:
        sub = ctl.bus.subscribe()
        try:
            info = await asyncio.to_thread(_resolve, db_path, str(bus_sid))
            yield "hello", {"source": "bus", "session": info, "live": True, "query": query,
                            "interval": interval}  # fmt: skip
            recent = list(ctl.recent)
            # We subscribed before this copy, so an event published in between is in `recent`
            # and in our queue. The bus hands every subscriber the same payload object, so the
            # snapshot's own events mark what the queue must not send again. `recent` stays
            # alive for the stream, which keeps these ids from being reused.
            in_snapshot = {id(e) for e in recent}
            events = [e for e in recent if live_filter.match(e)][-TAIL_LIMIT:]
            view = _board_view(
                ctl.board, live_filter, now=time.time(), live=True, started_at=ctl.started_at
            )
            yield "snapshot", {"session_id": bus_sid, "live": True, "final": False, **view,
                               "events": events}  # fmt: skip
            next_tick = time.monotonic() + interval
            while ctl.running and ctl.session_id == bus_sid:
                if await disconnected():
                    return
                batch = await sub.get(timeout=max(0.0, next_tick - time.monotonic()))
                for event in batch:
                    data = event.data
                    if id(data) in in_snapshot:
                        continue
                    if event.kind in ("request", "request_start", "ad_event"):
                        if live_filter.match(data):
                            yield event.kind, data
                    elif event.kind == "console":
                        if is_console_error(data) and live_filter.match(data):
                            yield event.kind, data
                    elif event.kind in ("run", "session", "target"):
                        yield event.kind, data
                if time.monotonic() >= next_tick:
                    next_tick = time.monotonic() + interval
                    view = _board_view(
                        ctl.board, live_filter, now=time.time(), live=True,
                        started_at=ctl.started_at,
                    )  # fmt: skip
                    yield "tick", {"live": True, **view, "counters": ctl.counters,
                                   "dropped": sub.dropped, "idle_s": None}  # fmt: skip
                if time.monotonic() - last_beat >= heartbeat:
                    last_beat = time.monotonic()
                    yield None, "keepalive"
        finally:
            sub.close()
        # The capture ended: wait for its session row to be closed, then finish from the store.
        for _ in range(int(10 / max(interval, 0.05))):
            info = await asyncio.to_thread(_resolve, db_path, str(bus_sid))
            if not info["live"] or await disconnected():
                break
            await asyncio.sleep(min(interval, 0.5))
        session = str(bus_sid)

    info = await asyncio.to_thread(_resolve, db_path, session)
    feed = StoreFeed(db_path, info["id"], classifier, compiled, live_filter)
    first = await asyncio.to_thread(feed.poll, TAIL_LIMIT)
    source = "poll" if feed.live else "store"
    yield "hello", {"source": source, "session": feed.session, "live": feed.live,
                    "query": query, "interval": interval}  # fmt: skip
    if feed.live:
        view = _board_view(
            feed.board, live_filter, now=feed.now(), live=True, started_at=info["started_at"]
        )
        yield "snapshot", {"session_id": info["id"], "live": True, "final": False, **view,
                           "events": first[-TAIL_LIMIT:]}  # fmt: skip
        while feed.live:
            await asyncio.sleep(interval)
            if await disconnected():
                return
            for ev in await asyncio.to_thread(feed.poll):
                yield ev["kind"], ev
            if not feed.live:
                break
            now = feed.now()
            view = _board_view(
                feed.board, live_filter, now=now, live=True, started_at=info["started_at"]
            )
            idle = round(now - feed.last_row_at, 1) if feed.last_row_at else None
            yield "tick", {"live": True, **view, "counters": {}, "dropped": 0, "idle_s": idle}
            if time.monotonic() - last_beat >= heartbeat:
                last_beat = time.monotonic()
                yield None, "keepalive"
        # Ended while we watched: one more full read for the final numbers (incl. buyers).
        feed = StoreFeed(db_path, info["id"], classifier, compiled, live_filter)
        first = await asyncio.to_thread(feed.poll, TAIL_LIMIT)
    view = _board_view(
        feed.board, live_filter, now=feed.now(), live=False, started_at=info["started_at"]
    )
    yield "snapshot", {"session_id": info["id"], "live": False, "final": True, **view,
                       "events": first[-TAIL_LIMIT:]}  # fmt: skip
    yield "end", {"session_id": info["id"], "reason": feed.session.get("end_reason")}


def sse(name: str | None, data: Any) -> str:
    if name is None:
        return f": {data}\n\n"
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"


async def stream(request: Request) -> StreamingResponse:
    session = request.query_params.get("session") or None
    q = request.query_params.get("q", "")
    ctl = get_controller(request.app, create=False)
    if _bus_session(ctl, session) is None:
        # Validate before the response starts, so a bad session is a JSON 404, not a stream.
        await asyncio.to_thread(_resolve, request.app.state.db_path, session)

    async def body() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        async for name, data in live_events(
            request.app, session, q, disconnected=request.is_disconnected
        ):
            yield sse(name, data)

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


routes: list[BaseRoute] = [
    Route("/api/live/stream", stream),
    Route("/api/sessions/{session}/live/bidders", bidders),
]
