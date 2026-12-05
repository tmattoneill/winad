"""Correlate Network domain events into complete request records.

What the Phase 0 recordings taught (see project/phase-1-capture-core.md):

- Key by `requestId` within an app run, not by session: an iframe's document request starts
  in its parent page's session and finishes in the iframe's own session; worker scripts start
  in the page and finish in the worker.
- `requestWillBeSentExtraInfo` / `responseReceivedExtraInfo` (raw headers, cookies) can arrive
  before or after their main events. Both are buffered and paired to hops in order.
- A redirect reuses the requestId: `requestWillBeSent` with `redirectResponse` closes the
  previous hop and opens the next. Chains of 5 hops are normal for user syncs.
- Requests can be in flight when their target goes away; those close as `incomplete`.

Records are emitted once complete (finished or failed, expected ExtraInfo arrived or its grace
period ran out, and no collector is holding them) to every sink.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from winad.capture.records import (
    FAILED,
    FINISHED,
    INCOMPLETE,
    REDIRECTED,
    WS_CLOSED,
    WS_OPEN,
    FrameRecord,
    RequestRecord,
)
from winad.cdp.sessions import Connection, TargetListener, TargetState
from winad.core.classifier import Classifier

log = logging.getLogger(__name__)

WEB_SCHEMES = ("http", "https", "ws", "wss")
FAILED_STATUS_GRACE = 1.0  # s a failed request waits for the ExtraInfo that holds its status
SECURITY_FIELDS = (
    "protocol",
    "keyExchange",
    "cipher",
    "subjectName",
    "issuer",
    "validFrom",
    "validTo",
)

RecordSink = Callable[[RequestRecord], None]
FrameSink = Callable[[FrameRecord], None]


@dataclass
class _Open:
    request_id: str
    hops: list[RequestRecord]
    last_session: str | None
    req_extra: list[dict[str, Any]] = field(default_factory=list)
    resp_extra: list[dict[str, Any]] = field(default_factory=list)
    terminal: bool = False
    holds: int = 0
    deadline: float | None = None

    @property
    def current(self) -> RequestRecord:
        return self.hops[-1]


@dataclass
class _EarlyExtra:
    created: float
    req: list[dict[str, Any]] = field(default_factory=list)
    resp: list[dict[str, Any]] = field(default_factory=list)


class NetworkTracker(TargetListener):
    def __init__(
        self,
        conn: Connection,
        classifier: Classifier,
        *,
        clock: Callable[[], float] = time.monotonic,
        extra_info_grace: float = 5.0,
        orphan_ttl: float = 30.0,
        frame_payload_cap: int = 64 * 1024,
    ):
        self.conn = conn
        self.classifier = classifier
        self._clock = clock
        self.extra_info_grace = extra_info_grace
        self.orphan_ttl = orphan_ttl
        self.frame_payload_cap = frame_payload_cap
        self.record_sinks: list[RecordSink] = []
        self.frame_sinks: list[FrameSink] = []
        # Called synchronously when a request finishes, before it is emitted, so the body
        # collector can post getResponseBody while the body is still in the browser.
        self.finished_hooks: list[RecordSink] = []
        self.failed_hooks: list[RecordSink] = []  # same, for failed requests (request bodies)
        self.counters: Counter[str] = Counter()
        self.non_web: Counter[str] = Counter()  # file:, data:, blob: requests by scheme

        self._open: dict[str, _Open] = {}
        self._early: dict[str, _EarlyExtra] = {}
        self._ignored: set[str] = set()  # non-web request IDs
        self._next_seq: dict[str, int] = {}
        # Set by the pipeline when the profile names ad pages: is this request ad context?
        self.ad_context: Callable[[RequestRecord], bool] | None = None
        self._sockets: dict[str, RequestRecord] = {}
        self._wall_offset: float | None = None  # wallTime - timestamp, same browser clock
        self._last_flush = 0.0

    # -- wiring -----------------------------------------------------------------------

    def register(self) -> None:
        on = self.conn.on
        on("Network.requestWillBeSent", self.on_request)
        on("Network.requestWillBeSentExtraInfo", self.on_request_extra)
        on("Network.responseReceived", self.on_response)
        on("Network.responseReceivedExtraInfo", self.on_response_extra)
        on("Network.requestServedFromCache", self.on_served_from_cache)
        on("Network.dataReceived", self.on_data)
        on("Network.loadingFinished", self.on_finished_event)
        on("Network.loadingFailed", self.on_failed)
        on("Network.webSocketCreated", self.on_ws_created)
        on("Network.webSocketWillSendHandshakeRequest", self.on_ws_handshake_request)
        on("Network.webSocketHandshakeResponseReceived", self.on_ws_handshake_response)
        on("Network.webSocketFrameSent", self.on_ws_frame_sent)
        on("Network.webSocketFrameReceived", self.on_ws_frame_received)
        on("Network.webSocketFrameError", self.on_ws_frame_error)
        on("Network.webSocketClosed", self.on_ws_closed)

    @property
    def open_count(self) -> int:
        return len(self._open)

    # -- holds (used by the body collector) -------------------------------------------

    def hold(self, record: RequestRecord) -> None:
        entry = self._open.get(record.request_id)
        if entry is not None and record in entry.hops:
            entry.holds += 1

    def release(self, record: RequestRecord) -> None:
        entry = self._open.get(record.request_id)
        if entry is None or record not in entry.hops:
            return
        entry.holds = max(0, entry.holds - 1)
        self._try_emit(entry)

    # -- time -------------------------------------------------------------------------

    def tick(self) -> None:
        """Flush requests whose ExtraInfo grace has run out and drop stale buffers."""
        now = self._clock()
        self._last_flush = now
        for entry in [e for e in self._open.values() if e.deadline is not None]:
            if entry.deadline is not None and now >= entry.deadline:
                if not self._has_promised(entry):
                    self.counters["extra_info_missing"] += 1
                self._emit(entry)
        for rid in [r for r, buf in self._early.items() if now - buf.created > self.orphan_ttl]:
            del self._early[rid]
            self.counters["extra_info_unmatched"] += 1

    def _maybe_tick(self) -> None:
        if self._clock() - self._last_flush >= 0.25:
            self.tick()

    def close_all(self, reason: str = "session ended") -> None:
        """Close everything still open (session end or disconnect)."""
        for entry in list(self._open.values()):
            self._close_incomplete(entry, reason)
        for rid, record in list(self._sockets.items()):
            record.outcome = WS_OPEN
            self._emit_record(record)
            del self._sockets[rid]
        self.counters["extra_info_unmatched"] += len(self._early)
        self._early.clear()

    def target_detached(self, state: TargetState) -> None:
        for entry in [e for e in self._open.values() if e.last_session == state.session_id]:
            if entry.terminal and entry.holds > 0:
                continue  # its body fetch fails now and releases it, error recorded
            self._close_incomplete(entry, f"{state.type} target detached")

    # -- request events ---------------------------------------------------------------

    def on_request(self, p: dict[str, Any], session_id: str | None) -> None:
        self._maybe_tick()
        rid = p["requestId"]
        req = p.get("request") or {}
        url = req.get("url", "")
        scheme = url.split(":", 1)[0].lower()
        if scheme not in WEB_SCHEMES:
            self._ignored.add(rid)
            self.non_web[scheme or "?"] += 1
            return
        if "wallTime" in p and "timestamp" in p:
            self._wall_offset = p["wallTime"] - p["timestamp"]

        entry = self._open.get(rid)
        redirect = p.get("redirectResponse")
        if entry is not None and redirect is not None:
            previous = entry.current
            self._apply_response(previous, redirect, session_id)
            previous.outcome = REDIRECTED
            previous.end_ts = p.get("timestamp")
            previous.redirect_url = url
            previous.expects_extra_info = bool(p.get("redirectHasExtraInfo"))
            encoded = redirect.get("encodedDataLength")
            if isinstance(encoded, int):
                previous.encoded_data_length = encoded
            hop = previous.hop + 1
        else:
            if entry is not None:
                # Same requestId again without a redirect: close the old one first.
                self.counters["request_id_reused_while_open"] += 1
                self._close_incomplete(entry, "request id reused")
            elif redirect is not None:
                self.counters["redirect_without_request"] += 1
            hop = 0
            entry = _Open(request_id=rid, hops=[], last_session=session_id)
            self._open[rid] = entry
            early = self._early.pop(rid, None)
            if early is not None:
                entry.req_extra.extend(early.req)
                entry.resp_extra.extend(early.resp)

        record = self._new_record(rid, hop, session_id)
        record.url = url
        record.method = req.get("method", "")
        record.resource_type = p.get("type")
        record.frame_id = p.get("frameId")
        record.loader_id = p.get("loaderId")
        record.document_url = p.get("documentURL")
        record.initiator = compact_initiator(p.get("initiator"))
        record.wall_time = p.get("wallTime")
        record.start_ts = p.get("timestamp")
        record.request_headers = req.get("headers")
        record.has_post_data = bool(req.get("hasPostData"))
        record.post_data = req.get("postData")
        self._classify(record)
        entry.hops.append(record)
        entry.last_session = session_id

    def on_request_extra(self, p: dict[str, Any], session_id: str | None) -> None:
        rid = p.get("requestId", "")
        if rid in self._ignored:
            return
        entry = self._open.get(rid)
        if entry is None:
            self._early.setdefault(rid, _EarlyExtra(self._clock())).req.append(p)
            return
        entry.req_extra.append(p)
        self._try_emit(entry)

    def on_response_extra(self, p: dict[str, Any], session_id: str | None) -> None:
        rid = p.get("requestId", "")
        if rid in self._ignored:
            return
        entry = self._open.get(rid)
        if entry is None:
            self._early.setdefault(rid, _EarlyExtra(self._clock())).resp.append(p)
            return
        entry.resp_extra.append(p)
        self._try_emit(entry)

    def on_response(self, p: dict[str, Any], session_id: str | None) -> None:
        self._maybe_tick()
        rid = p.get("requestId", "")
        if rid in self._ignored:
            return
        response = p.get("response") or {}
        entry = self._open.get(rid)
        if entry is None:
            entry = self._open_partial(rid, response.get("url", ""), p.get("type"), session_id)
            if entry is None:
                return
        record = entry.current
        self._apply_response(record, response, session_id)
        record.response_ts = p.get("timestamp")
        record.expects_extra_info = bool(p.get("hasExtraInfo"))
        if record.resource_type is None:
            record.resource_type = p.get("type")
        entry.last_session = session_id

    def on_served_from_cache(self, p: dict[str, Any], session_id: str | None) -> None:
        entry = self._open.get(p.get("requestId", ""))
        if entry is not None:
            entry.current.from_memory_cache = True

    def on_data(self, p: dict[str, Any], session_id: str | None) -> None:
        entry = self._open.get(p.get("requestId", ""))
        if entry is not None:
            entry.current.data_length += int(p.get("dataLength") or 0)
            entry.last_session = session_id

    def on_finished_event(self, p: dict[str, Any], session_id: str | None) -> None:
        self._maybe_tick()
        rid = p.get("requestId", "")
        if rid in self._ignored:
            self._ignored.discard(rid)
            return
        entry = self._open.get(rid)
        if entry is None:
            self.counters["orphan_finish"] += 1
            return
        record = entry.current
        record.outcome = FINISHED
        record.end_ts = p.get("timestamp")
        record.encoded_data_length = p.get("encodedDataLength")
        record.response_session_id = session_id
        entry.terminal = True
        entry.last_session = session_id
        for callback in self.finished_hooks:
            try:
                callback(record)
            except Exception:
                log.exception("finished hook failed")
        self._try_emit(entry)

    def on_failed(self, p: dict[str, Any], session_id: str | None) -> None:
        self._maybe_tick()
        rid = p.get("requestId", "")
        if rid in self._ignored:
            self._ignored.discard(rid)
            return
        entry = self._open.get(rid)
        if entry is None:
            self.counters["orphan_failure"] += 1
            return
        record = entry.current
        record.outcome = FAILED
        record.end_ts = p.get("timestamp")
        record.error_text = p.get("errorText")
        record.canceled = bool(p.get("canceled"))
        record.blocked_reason = p.get("blockedReason")
        record.cors_error = p.get("corsErrorStatus")
        record.response_session_id = record.response_session_id or session_id
        if record.resource_type is None:
            record.resource_type = p.get("type")
        entry.terminal = True
        for callback in self.failed_hooks:
            try:
                callback(record)
            except Exception:
                log.exception("failed hook failed")
        self._try_emit(entry)

    # -- WebSockets -------------------------------------------------------------------

    def on_ws_created(self, p: dict[str, Any], session_id: str | None) -> None:
        rid = p["requestId"]
        record = self._new_record(rid, 0, session_id)
        record.kind = "websocket"
        record.resource_type = "WebSocket"
        record.method = "GET"
        record.url = p.get("url", "")
        record.initiator = compact_initiator(p.get("initiator"))
        self._classify(record)
        self._sockets[rid] = record

    def on_ws_handshake_request(self, p: dict[str, Any], session_id: str | None) -> None:
        record = self._sockets.get(p.get("requestId", ""))
        if record is None:
            return
        record.wall_time = p.get("wallTime")
        record.start_ts = p.get("timestamp")
        record.request_headers = (p.get("request") or {}).get("headers")

    def on_ws_handshake_response(self, p: dict[str, Any], session_id: str | None) -> None:
        record = self._sockets.get(p.get("requestId", ""))
        if record is None:
            return
        response = p.get("response") or {}
        record.response_ts = p.get("timestamp")
        record.status = response.get("status")
        record.status_text = response.get("statusText")
        record.response_headers = response.get("headers")
        record.request_headers_raw = response.get("requestHeaders")
        record.response_session_id = session_id

    def on_ws_frame_sent(self, p: dict[str, Any], session_id: str | None) -> None:
        self._ws_frame(p, session_id, "sent")

    def on_ws_frame_received(self, p: dict[str, Any], session_id: str | None) -> None:
        self._ws_frame(p, session_id, "received")

    def _ws_frame(self, p: dict[str, Any], session_id: str | None, direction: str) -> None:
        record = self._sockets.get(p.get("requestId", ""))
        if record is None:
            return
        frame = p.get("response") or {}
        payload = frame.get("payloadData") or ""
        if direction == "sent":
            record.frames_sent += 1
        else:
            record.frames_received += 1
        record.frame_bytes += len(payload)
        if not record.is_ad:
            return  # app traffic (chat, realtime): counted, not stored
        out = FrameRecord(
            request_id=record.request_id,
            session_id=session_id,
            direction=direction,
            ts=p.get("timestamp", 0.0),
            opcode=frame.get("opcode"),
            size=len(payload),
            payload=payload[: self.frame_payload_cap],
            truncated=len(payload) > self.frame_payload_cap,
        )
        for sink in self.frame_sinks:
            _call(sink, out)

    def on_ws_frame_error(self, p: dict[str, Any], session_id: str | None) -> None:
        record = self._sockets.get(p.get("requestId", ""))
        if record is not None:
            record.error_text = p.get("errorMessage")
            self.counters["websocket_frame_error"] += 1

    def on_ws_closed(self, p: dict[str, Any], session_id: str | None) -> None:
        record = self._sockets.pop(p.get("requestId", ""), None)
        if record is None:
            return
        record.outcome = WS_CLOSED
        record.end_ts = p.get("timestamp")
        self._emit_record(record)

    # -- internals --------------------------------------------------------------------

    def _new_record(self, rid: str, hop: int, session_id: str | None) -> RequestRecord:
        seq = self._next_seq.get(rid, 0)
        self._next_seq[rid] = seq + 1
        return RequestRecord(request_id=rid, seq=seq, hop=hop, session_id=session_id)

    def _classify(self, record: RequestRecord) -> None:
        match = self.classifier.classify(record.url)
        if match is not None:
            record.vendor, record.category = match.vendor, match.category
        if self.ad_context is not None:
            record.ad_context = self.ad_context(record)

    def _open_partial(
        self, rid: str, url: str, resource_type: str | None, session_id: str | None
    ) -> _Open | None:
        """A response for a request we never saw (it started before we attached)."""
        if urlsplit(url).scheme.lower() not in WEB_SCHEMES:
            self._ignored.add(rid)
            self.non_web[url.split(":", 1)[0].lower() or "?"] += 1
            return None
        self.counters["partial"] += 1
        record = self._new_record(rid, 0, session_id)
        record.url = url
        record.partial = True
        record.resource_type = resource_type
        self._classify(record)
        entry = _Open(request_id=rid, hops=[record], last_session=session_id)
        early = self._early.pop(rid, None)
        if early is not None:
            entry.req_extra.extend(early.req)
            entry.resp_extra.extend(early.resp)
        self._open[rid] = entry
        return entry

    def _apply_response(
        self, record: RequestRecord, response: dict[str, Any], session_id: str | None
    ) -> None:
        record.response_session_id = session_id
        record.status = response.get("status")
        record.status_text = response.get("statusText")
        record.mime_type = response.get("mimeType")
        record.protocol = response.get("protocol")
        record.remote_ip = response.get("remoteIPAddress")
        record.remote_port = response.get("remotePort")
        record.response_headers = response.get("headers")
        record.timing = response.get("timing")
        record.from_disk_cache = bool(response.get("fromDiskCache"))
        record.from_service_worker = bool(response.get("fromServiceWorker"))
        record.from_prefetch_cache = bool(response.get("fromPrefetchCache"))
        details = response.get("securityDetails")
        if isinstance(details, dict):
            record.security = {k: details[k] for k in SECURITY_FIELDS if k in details}
        if record.wall_time is None and self._wall_offset is not None:
            ts = (record.timing or {}).get("requestTime")
            if isinstance(ts, int | float):
                record.wall_time = ts + self._wall_offset

    def _ready(self, entry: _Open) -> bool:
        if not entry.terminal or entry.holds > 0:
            return False
        return self._has_promised(entry) and not self._status_may_follow(entry)

    @staticmethod
    def _has_promised(entry: _Open) -> bool:
        expected = sum(1 for h in entry.hops if h.expects_extra_info)
        return len(entry.resp_extra) >= expected and len(entry.req_extra) >= expected

    @staticmethod
    def _status_may_follow(entry: _Open) -> bool:
        """The last hop went to the network (it has request ExtraInfo) and failed without a
        response: ORB blocks and aborts can send the real status just after loadingFailed."""
        last = entry.current
        if last.outcome != FAILED or last.status is not None:
            return False
        expected = sum(1 for h in entry.hops if h.expects_extra_info)
        return len(entry.req_extra) > expected and len(entry.resp_extra) <= expected

    def _try_emit(self, entry: _Open) -> None:
        if not entry.terminal:
            return
        if self._ready(entry):
            self._emit(entry)
        elif entry.holds == 0 and entry.deadline is None:
            promised = self._has_promised(entry)
            grace = FAILED_STATUS_GRACE if promised else self.extra_info_grace
            entry.deadline = self._clock() + grace

    def _close_incomplete(self, entry: _Open, reason: str) -> None:
        record = entry.current
        if not entry.terminal:
            record.outcome = INCOMPLETE
            record.error_text = record.error_text or reason
            self.counters["incomplete"] += 1
        self._emit(entry)

    def _emit(self, entry: _Open) -> None:
        self._open.pop(entry.request_id, None)
        self._pair_extra(entry)
        for record in entry.hops:
            self._emit_record(record)

    def _pair_extra(self, entry: _Open) -> None:
        hops = entry.hops
        # Request ExtraInfo: match on connectTiming.requestTime (same value as the hop's
        # response timing.requestTime), then in order. A hop served from cache has none,
        # so plain order alone could shift every later hop by one.
        unmatched = list(hops)
        leftovers: list[dict[str, Any]] = []
        for extra in entry.req_extra:
            rt = (extra.get("connectTiming") or {}).get("requestTime")
            hop = next(
                (
                    h
                    for h in unmatched
                    if rt is not None and (h.timing or {}).get("requestTime") == rt
                ),
                None,
            )
            if hop is None:
                leftovers.append(extra)
            else:
                unmatched.remove(hop)
                self._apply_request_extra(hop, extra)
        for hop, extra in zip(unmatched, leftovers, strict=False):
            self._apply_request_extra(hop, extra)
        if len(leftovers) > len(unmatched):
            self.counters["extra_info_surplus"] += 1

        # Response ExtraInfo: hops that said to expect it, plus a failed last hop (CORS or
        # ORB failures send the raw response but no responseReceived: the real status).
        queue = list(entry.resp_extra)
        last = hops[-1]
        for hop in hops:
            if not queue:
                break
            if hop.expects_extra_info or (hop is last and hop.outcome in (FAILED, INCOMPLETE)):
                index = next(
                    (
                        i
                        for i, x in enumerate(queue)
                        if _same_status(hop.status, x.get("statusCode"))
                    ),
                    0,
                )
                self._apply_response_extra(hop, queue.pop(index))
        if queue:
            self.counters["extra_info_surplus"] += 1

    def _apply_request_extra(self, record: RequestRecord, extra: dict[str, Any]) -> None:
        record.request_headers_raw = extra.get("headers")
        record.request_extra = {k: v for k, v in extra.items() if k not in ("requestId", "headers")}

    def _apply_response_extra(self, record: RequestRecord, extra: dict[str, Any]) -> None:
        status = extra.get("statusCode")
        if record.status is None:
            record.status = status  # a failed request's real network status
        elif status == 304 and record.status == 200:
            self.counters["revalidated_304"] += 1
        elif status is not None and status != record.status:
            self.counters["extra_info_status_mismatch"] += 1
        record.response_headers_raw = extra.get("headers")
        record.response_extra = {
            k: v for k, v in extra.items() if k not in ("requestId", "headers", "headersText")
        }

    def _emit_record(self, record: RequestRecord) -> None:
        self.counters[f"records_{record.outcome}"] += 1
        for sink in self.record_sinks:
            _call(sink, record)


def _same_status(status: int | None, extra_status: int | None) -> bool:
    return status is None or status == extra_status or (status == 200 and extra_status == 304)


def compact_initiator(
    initiator: dict[str, Any] | None, max_frames: int = 5
) -> dict[str, Any] | None:
    """Keep what explains who made a request; full stacks are the largest field CDP sends."""
    if not initiator:
        return None
    out: dict[str, Any] = {"type": initiator.get("type")}
    for key in ("url", "lineNumber", "columnNumber", "requestId"):
        if key in initiator:
            out[key] = initiator[key]
    frames: list[dict[str, Any]] = []
    stack = initiator.get("stack")
    while isinstance(stack, dict) and len(frames) < max_frames:
        for frame in stack.get("callFrames") or []:
            frames.append(
                {k: frame.get(k) for k in ("functionName", "url", "lineNumber", "columnNumber")}
            )
            if len(frames) >= max_frames:
                break
        stack = stack.get("parent")
    if frames:
        out["stack"] = frames
    return out


def _call(sink: Callable[[Any], None], item: Any) -> None:
    try:
        sink(item)
    except Exception:
        log.exception("Record sink failed")
