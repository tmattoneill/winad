"""The live event bus, and the live bidder model built from its events (UI step U2).

The store is insert-only and a request is written only when it completes, so in-flight
requests and running auctions exist only inside the capture process. Collectors publish
typed events here; the UI server (`api/routes/live.py`) streams them over SSE.

Rules (principle 1, observe never modify):

- Publishing is a pure observer: it reads the records the pipeline already built, never
  changes them, and never raises into the capture (errors are logged and counted).
- Publishing never blocks or slows the capture. With no subscriber it returns at once (no
  event is even built). Each subscriber has a bounded queue; when it is full the oldest event
  is dropped and counted, so a slow browser can never back up the pipeline.
- All publishing happens on the capture's event loop thread (CDP handlers run there). A
  subscriber on another loop or thread is woken thread-safely.

Event kinds and payloads (plain JSON-ready dicts; the same shapes are built from stored rows
by the store-polling fallback, with `row` set to the stored row id):

    request_start  {kind, t, run_id, request_id, vendor, category, host, method, url, type,
                    ad_context}                         ad-relevant requests only
    request        {kind, t, row, run_id, request_id, seq, vendor, category, host, method,
                    url, type, status, outcome, failed, canceled, ms, size, ad_context, error}
                                                        ad-relevant requests only
    ad_event       {kind, t, row, run_id, library, type, auction_id, ad_unit, bidder, vendor,
                    cpm, currency, size, media_type, source, ttr, status, ad_id, slots,
                    timeout, backfill}
    console        {kind, t, row, run_id, level, source, text, url}
    run            {kind, t, event: begin|end, run_id, session_id, reason}
    session        {kind, t, event: begin, session_id}
    target         {kind, t, event: attached|detached|changed, type, url, late}
    tick           {kind, t, records, console, ad_events, open_requests, live_targets}

"Ad-relevant" means classified by the vendor rules (category set) or made from the app's ad
page (ad context), the same traffic `winad tail` follows.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import statistics
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from winad.capture.records import AdEventRecord, ConsoleRecord, RequestRecord
from winad.cdp.sessions import TargetListener, TargetState
from winad.core import outcome as _outcome
from winad.core.classifier import Classifier

log = logging.getLogger(__name__)

DEFAULT_QUEUE = 5000
TEXT_CAP = 500  # console text sent live (the store keeps the full text)


@dataclass(frozen=True, slots=True)
class LiveEvent:
    seq: int
    kind: str
    data: dict[str, Any]


class Subscription:
    """One subscriber's bounded queue. Drop-oldest when full; `dropped` counts losses."""

    def __init__(self, bus: LiveBus, maxsize: int):
        self.bus = bus
        self.maxsize = maxsize
        self.dropped = 0
        self.closed = False
        self._events: deque[LiveEvent] = deque()
        self._wake = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._thread = threading.get_ident()

    def _put(self, event: LiveEvent) -> None:
        if len(self._events) >= self.maxsize:
            self._events.popleft()
            self.dropped += 1
        self._events.append(event)
        if threading.get_ident() == self._thread:
            self._wake.set()
        else:
            with contextlib.suppress(RuntimeError):  # loop already closed
                self._loop.call_soon_threadsafe(self._wake.set)

    def drain(self) -> list[LiveEvent]:
        events = list(self._events)
        self._events.clear()
        self._wake.clear()
        return events

    async def get(self, timeout: float | None = None) -> list[LiveEvent]:
        """Every queued event (oldest first), waiting up to `timeout` for the first one.
        Returns [] on timeout or once closed."""
        if not self._events and not self.closed:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)
        return self.drain()

    def close(self) -> None:
        self.closed = True
        self.bus.unsubscribe(self)
        self._wake.set()

    def __enter__(self) -> Subscription:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class LiveBus:
    """In-memory publish/subscribe. Cheap no-op without subscribers."""

    def __init__(self, *, clock: Callable[[], float] = time.time):
        self._subs: list[Subscription] = []
        self._seq = 0
        self._clock = clock
        self.published = 0
        self.errors = 0
        self.session_id: int | None = None
        self.run_id: int | None = None

    @property
    def active(self) -> bool:
        return bool(self._subs)

    def subscribe(self, maxsize: int = DEFAULT_QUEUE) -> Subscription:
        """Must be called from a running event loop (the subscriber's)."""
        sub = Subscription(self, max(1, maxsize))
        self._subs = [*self._subs, sub]
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subs = [s for s in self._subs if s is not sub]

    def publish(self, kind: str, data: dict[str, Any]) -> None:
        subs = self._subs
        if not subs:
            return
        self._seq += 1
        event = LiveEvent(self._seq, kind, data)
        self.published += 1
        for sub in subs:
            try:
                sub._put(event)
            except Exception:  # never let a subscriber break the capture
                self.errors += 1
                log.exception("Live bus subscriber failed")

    def _emit(self, kind: str, build: Callable[[], dict[str, Any] | None]) -> None:
        """Build the payload only when someone listens, and never raise into the caller."""
        if not self._subs:
            return
        try:
            data = build()
        except Exception:
            self.errors += 1
            log.exception("Live bus could not build a %s event", kind)
            return
        if data is not None:
            self.publish(kind, data)

    # -- typed publishers (called by the capture pipeline) ---------------------------------

    def request_started(self, record: RequestRecord | None, run_id: int) -> None:
        if record is None:
            return
        self._emit("request_start", lambda: request_start_event(record, run_id))

    def request_done(self, record: RequestRecord, run_id: int) -> None:
        self._emit("request", lambda: request_event(record, run_id))

    def ad_event(self, record: AdEventRecord, run_id: int) -> None:
        self._emit("ad_event", lambda: ad_event_event(record, run_id))

    def console(self, record: ConsoleRecord, run_id: int) -> None:
        self._emit("console", lambda: console_event(record, run_id))

    def run(self, event: str, run_id: int, reason: str | None = None) -> None:
        if event == "begin":
            self.run_id = run_id
        self._emit(
            "run",
            lambda: {
                "kind": "run",
                "t": self._clock(),
                "event": event,
                "run_id": run_id,
                "session_id": self.session_id,
                "reason": reason,
            },
        )

    def session(self, session_id: int) -> None:
        self.session_id = session_id
        self._emit(
            "session",
            lambda: {
                "kind": "session",
                "t": self._clock(),
                "event": "begin",
                "session_id": session_id,
            },
        )

    def tick(self, counters: dict[str, Any]) -> None:
        self._emit("tick", lambda: {"kind": "tick", "t": self._clock(), **counters})


class BusTargets(TargetListener):
    """Publishes target attach, detach and navigation to the bus."""

    def __init__(self, bus: LiveBus, clock: Callable[[], float] = time.time):
        self.bus = bus
        self._clock = clock

    def _target(self, event: str, state: TargetState) -> None:
        self.bus._emit(
            "target",
            lambda: {
                "kind": "target",
                "t": self._clock(),
                "event": event,
                "type": state.type,
                "url": state.url,
                "late": state.attached_late,
            },
        )

    def target_attached(self, state: TargetState) -> None:
        self._target("attached", state)

    def target_detached(self, state: TargetState) -> None:
        self._target("detached", state)

    def target_changed(self, state: TargetState, old_url: str) -> None:
        self._target("changed", state)


# -- event payloads ----------------------------------------------------------------------


def ad_relevant(category: str | None, ad_context: bool | int | None) -> bool:
    return category is not None or bool(ad_context)


def is_failed(outcome: str | None, status: int | None, canceled: bool | int | None) -> bool:
    """A real failure (see winad.core.outcome): not cancelled, not a legal decline."""
    return _outcome.is_failed(outcome, status, canceled)


def _host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def request_start_event(record: RequestRecord, run_id: int) -> dict[str, Any] | None:
    if not ad_relevant(record.category, record.ad_context):
        return None
    return {
        "kind": "request_start",
        "t": record.wall_time if record.wall_time is not None else time.time(),
        "run_id": run_id,
        "request_id": record.request_id,
        "vendor": record.vendor,
        "category": record.category,
        "host": _host(record.url),
        "method": record.method,
        "url": record.url,
        "type": record.resource_type,
        "ad_context": record.ad_context,
    }


def request_event(record: RequestRecord, run_id: int) -> dict[str, Any] | None:
    if not ad_relevant(record.category, record.ad_context):
        return None
    ms = None
    if record.start_ts is not None and record.end_ts is not None:
        ms = round((record.end_ts - record.start_ts) * 1000, 1)
    return {
        "kind": "request",
        "t": record.wall_time,
        "row": None,
        "run_id": run_id,
        "request_id": record.request_id,
        "seq": record.seq,
        "vendor": record.vendor,
        "category": record.category,
        "host": _host(record.url),
        "method": record.method,
        "url": record.url,
        "type": record.resource_type,
        "status": record.status,
        "outcome": record.outcome,
        "failed": is_failed(record.outcome, record.status, record.canceled),
        "canceled": record.canceled,
        "ms": ms,
        "size": record.encoded_data_length,
        "ad_context": record.ad_context,
        "error": record.blocked_reason or record.error_text,
    }


def _payload_data(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            return data
    return {}


def ad_id_of(payload: Any) -> str | None:
    """The Prebid adId of a hook event (adRenderSucceeded carries it as data.bid.adId)."""
    data = _payload_data(payload)
    ad_id = data.get("adId")
    bid = data.get("bid")
    if not ad_id and isinstance(bid, dict):
        ad_id = bid.get("adId")
    return str(ad_id) if ad_id else None


def ad_event_payload(
    *,
    row: int | None,
    run_id: int,
    t: float | None,
    library: str,
    type_: str,
    auction_id: str | None,
    ad_unit: str | None,
    bidder: str | None,
    vendor: str | None,
    cpm: float | None,
    currency: str | None,
    size: str | None,
    media_type: str | None,
    source: str | None,
    ttr: float | None,
    status: str | None,
    payload: Any,
) -> dict[str, Any]:
    data = _payload_data(payload)
    bids = data.get("bids")
    slots = len(bids) if isinstance(bids, list) and bids else 1
    timeout = data.get("timeout")
    return {
        "kind": "ad_event",
        "t": t,
        "row": row,
        "run_id": run_id,
        "library": library,
        "type": type_,
        "auction_id": auction_id,
        "ad_unit": ad_unit,
        "bidder": bidder,
        "vendor": vendor,
        "cpm": cpm,
        "currency": currency,
        "size": size,
        "media_type": media_type,
        "source": source,
        "ttr": ttr,
        "status": status,
        "ad_id": ad_id_of(payload),
        "slots": slots if type_ == "bidRequested" else None,
        "timeout": timeout if isinstance(timeout, int | float) else None,
        "backfill": bool(payload.get("backfill")) if isinstance(payload, dict) else False,
        **_hook_notes(library, type_, payload),
    }


def _hook_notes(library: str, type_: str, payload: Any) -> dict[str, Any]:
    """What the Live tail needs to show a hook event capture could not keep whole: a dropped
    stub's reason and size, or what was cut from an oversized event (see capture/adevents.py).
    Only present when there is something to say, so ordinary events stay the same size."""
    if not isinstance(payload, dict):
        return {}
    if library == "winad" and type_ == "hookDropped":
        keys = ("reason", "bytes", "lib", "type")
        return {"dropped": {k: payload[k] for k in keys if k in payload}}
    cut = payload.get("truncated")
    if isinstance(cut, dict):
        keys = ("original_bytes", "limit_bytes", "fields")
        return {"truncated": {k: cut[k] for k in keys if k in cut}}
    return {}


def ad_event_event(record: AdEventRecord, run_id: int) -> dict[str, Any]:
    return ad_event_payload(
        row=None,
        run_id=run_id,
        t=record.wall_time,
        library=record.library,
        type_=record.type,
        auction_id=record.auction_id,
        ad_unit=record.ad_unit,
        bidder=record.bidder,
        vendor=record.vendor,
        cpm=record.cpm,
        currency=record.currency,
        size=record.size,
        media_type=record.media_type,
        source=record.source,
        ttr=record.time_to_respond,
        status=record.status,
        payload=record.payload,
    )


def console_event(record: ConsoleRecord, run_id: int) -> dict[str, Any]:
    return {
        "kind": "console",
        "t": record.wall_time,
        "row": None,
        "run_id": run_id,
        "level": "error" if record.kind == "exception" else record.level,
        "source": record.source,
        "text": (record.text or "")[:TEXT_CAP],
        "url": record.url,
    }


def is_console_error(event: dict[str, Any]) -> bool:
    return event.get("level") == "error"


# -- the live bidder model ---------------------------------------------------------------

BID_CATEGORIES = ("ssp", "prebid_server")
NETWORK_BID_TYPES = ("XHR", "Fetch")
SPARK_SECONDS = 60
SLOW_P95_MS = 1000.0
SLOW_TIMEOUT_SHARE = 0.2
OPEN_AUCTION_S = 30.0


def _by_value(totals: dict[str, float]) -> list[tuple[str, float]]:
    return sorted(totals.items(), key=lambda kv: -kv[1])


def strip_s2s(code: str) -> str:
    return code[:-4] if code.endswith("_s2s") else code


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 1)


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def is_network_bid(event: dict[str, Any]) -> bool:
    """A bid request seen on the network: an XHR/fetch (or untyped POST) to an SSP or Prebid
    Server. Pixels, scripts and syncs on the same hosts are left out."""
    if event.get("category") not in BID_CATEGORIES:
        return False
    kind = event.get("type")
    return kind in NETWORK_BID_TYPES or (kind is None and event.get("method") == "POST")


@dataclass
class _Bidder:
    name: str
    category: str | None = None
    paths: set[str] = field(default_factory=set)
    requested: int = 0  # Prebid bidRequested events
    slots: int = 0  # bids asked for (ad units x media types in those requests)
    net_requests: int = 0  # bid requests seen on the network
    bids: int = 0
    no_bids: int = 0
    won: int = 0
    timeouts: int = 0
    errors: int = 0
    hook_events: int = 0
    last_cpm: float | None = None
    max_cpm: float | None = None
    currency: str | None = None
    latencies: list[float] = field(default_factory=list)  # network bid request durations
    ttr: list[float] = field(default_factory=list)  # Prebid timeToRespond
    obs: dict[str, float] = field(default_factory=dict)  # rendered win CPM sums by currency
    rendered: int = 0
    bid_times: deque[float] = field(default_factory=lambda: deque(maxlen=5000))
    open_net: set[tuple[int, str]] = field(default_factory=set)
    last_row: int | None = None  # newest stored bid request row (for "open the latest")
    last_t: float | None = None
    bought: int = 0  # times seen as the buyer of another bidder's bid (parsed responses)
    unmapped: bool = False  # named by a raw bidder code that no rule maps to a vendor


@dataclass
class _Auction:
    auction_id: str
    t0: float | None
    timeout: float | None = None
    asked: set[str] = field(default_factory=set)
    answered: set[str] = field(default_factory=set)
    ended: bool = False


class BidderBoard:
    """Per-bidder counters folded from live events (bus or stored rows), plus the header
    meters. One model for the live stream, the store-polling fallback and the after-the-fact
    snapshot, so the three always agree.

    Definitions (Phase I, documented in the UI):
      req       Prebid bidRequested events (one per bidder per auction); without hook
                events, the bidder's bid requests seen on the network
      bid %     bidResponse events / bid slots asked (ad unit x media type), so it can't
                exceed 100%
      open      bid requests in flight: network requests started and not finished (live
                bus only), else Prebid requests not yet answered in an unfinished auction
      t/o       bidTimeout events; err: failed network bid requests (not cancelled)
      med/p95   network bid request durations; Prebid timeToRespond when none were seen
      obs $     sum of bidWon CPM / 1000 for wins that rendered (observed Prebid value,
                not revenue), in the bid's currency
    """

    def __init__(self, classifier: Classifier | None = None):
        self.classifier = classifier
        self.bidders: dict[str, _Bidder] = {}
        self.auctions: dict[str, _Auction] = {}
        self.auction_times: list[float] = []
        self.wins: dict[str, tuple[str, float | None, str | None]] = {}  # adId -> win
        self.rendered_ids: set[str] = set()
        self.counted_renders: set[str] = set()
        self.has_starts = False  # live bus: network in-flight is known
        self.first_t: float | None = None
        self.last_t: float | None = None
        self.events = 0
        self.gam_renders = 0

    # -- input -------------------------------------------------------------------------

    def _seen(self, t: float | None) -> None:
        self.events += 1
        if t is None:
            return
        self.first_t = t if self.first_t is None else min(self.first_t, t)
        self.last_t = t if self.last_t is None else max(self.last_t, t)

    def _bidder(self, name: str) -> _Bidder:
        b = self.bidders.get(name)
        if b is None:
            b = self.bidders[name] = _Bidder(name)
        return b

    def vendor_of(self, bidder: str | None, vendor: str | None) -> str | None:
        if not bidder:
            return vendor
        base = strip_s2s(bidder)
        if self.classifier is not None:
            found = self.classifier.vendor_for_code(base) or self.classifier.vendor_for_code(bidder)
            if found:
                return found
        return vendor or base

    def is_unmapped(self, bidder: str | None, vendor: str | None) -> bool:
        """A bidder code that resolves to no vendor (shown under its raw code)."""
        if not bidder or vendor:
            return False
        if self.classifier is None:
            return True
        base = strip_s2s(bidder)
        return not (
            self.classifier.vendor_for_code(base) or self.classifier.vendor_for_code(bidder)
        )

    def add(self, event: dict[str, Any]) -> None:
        kind = event.get("kind")
        if kind == "request":
            self.add_request(event)
        elif kind == "request_start":
            self.add_start(event)
        elif kind == "ad_event":
            self.add_ad_event(event)

    def add_start(self, event: dict[str, Any]) -> None:
        self.has_starts = True
        if not event.get("vendor") or not is_network_bid(event):
            return
        b = self._bidder(event["vendor"])
        b.category = b.category or event.get("category")
        b.open_net.add((event.get("run_id") or 0, str(event.get("request_id"))))

    def add_request(self, event: dict[str, Any]) -> None:
        self._seen(event.get("t"))
        vendor = event.get("vendor")
        if not vendor:
            return
        key = (event.get("run_id") or 0, str(event.get("request_id")))
        if event.get("outcome") == "redirected":
            return  # the request carries on as the next hop
        existing = self.bidders.get(vendor)
        if existing is not None:
            existing.open_net.discard(key)
        if not is_network_bid(event):
            return
        b = self._bidder(vendor)
        b.category = b.category or event.get("category")
        b.net_requests += 1
        b.paths.add("s2s" if event.get("category") == "prebid_server" else "client")
        if event.get("failed"):
            b.errors += 1
        if event.get("ms") is not None and not event.get("canceled"):
            b.latencies.append(float(event["ms"]))
        if event.get("row") is not None:
            b.last_row = event["row"]
        b.last_t = event.get("t") or b.last_t

    def add_ad_event(self, event: dict[str, Any]) -> None:
        t = event.get("t")
        self._seen(t)
        etype = event.get("type")
        auction_id = event.get("auction_id")
        if event.get("library") == "gpt":
            if etype == "slotRenderEnded" and event.get("status") == "filled":
                self.gam_renders += 1
            return
        if event.get("library") != "prebid":
            return
        if etype == "auctionInit" and auction_id:
            self.auctions[auction_id] = _Auction(auction_id, t)
            if t is not None:
                self.auction_times.append(t)
            return
        if etype == "auctionEnd" and auction_id:
            auction = self.auctions.get(auction_id)
            if auction is not None:
                auction.ended = True
            return
        if etype == "adRenderSucceeded":
            ad_id = event.get("ad_id")
            if ad_id:
                self.rendered_ids.add(ad_id)
                self._count_render(ad_id)
            return
        bidder = event.get("bidder")
        name = self.vendor_of(bidder, event.get("vendor"))
        if not name:
            return
        b = self._bidder(name)
        if self.is_unmapped(bidder, event.get("vendor")):
            b.unmapped = True
        b.hook_events += 1
        b.last_t = t or b.last_t
        s2s = event.get("source") == "s2s" or (bidder or "").endswith("_s2s")
        b.paths.add("s2s" if s2s else "client")
        auction = self.auctions.get(auction_id) if auction_id else None
        if etype == "bidRequested":
            b.requested += 1
            b.slots += int(event.get("slots") or 1)
            if auction is not None:
                auction.asked.add(bidder or name)
                if event.get("timeout") is not None:
                    auction.timeout = float(event["timeout"])
        elif etype == "bidResponse":
            b.bids += 1
            cpm = event.get("cpm")
            if cpm is not None:
                b.last_cpm = round(float(cpm), 4)
                b.max_cpm = b.last_cpm if b.max_cpm is None else max(b.max_cpm, b.last_cpm)
            b.currency = event.get("currency") or b.currency
            if event.get("ttr") is not None:
                b.ttr.append(float(event["ttr"]))
            if t is not None:
                b.bid_times.append(t)
            if auction is not None:
                auction.answered.add(bidder or name)
        elif etype == "noBid":
            b.no_bids += 1
            if auction is not None:
                auction.answered.add(bidder or name)
        elif etype == "bidTimeout":
            b.timeouts += 1
        elif etype == "bidWon":
            b.won += 1
            ad_id = event.get("ad_id")
            if ad_id:
                self.wins[ad_id] = (name, event.get("cpm"), event.get("currency"))
                self._count_render(ad_id)

    def _count_render(self, ad_id: str) -> None:
        if ad_id in self.counted_renders or ad_id not in self.rendered_ids:
            return
        win = self.wins.get(ad_id)
        if win is None:
            return
        self.counted_renders.add(ad_id)
        name, cpm, currency = win
        b = self._bidder(name)
        b.rendered += 1
        if cpm is not None:
            key = currency or "?"
            b.obs[key] = b.obs.get(key, 0.0) + float(cpm)

    def add_buyers(self, buyers: Iterable[str]) -> None:
        """Vendors seen as buyers in parsed bid responses (after analysis)."""
        for buyer in buyers:
            self._bidder(buyer).bought += 1

    # -- output ------------------------------------------------------------------------

    def _hook_open(self, name: str, now: float) -> int:
        n = 0
        for auction in self.auctions.values():
            # An auction without auctionEnd (page reloaded mid-auction) stops counting after
            # OPEN_AUCTION_S.
            if auction.ended or auction.t0 is None or now - auction.t0 > OPEN_AUCTION_S:
                continue
            for code in auction.asked - auction.answered:
                if self.vendor_of(code, None) == name:
                    n += 1
        return n

    def _open(self, b: _Bidder, now: float, live: bool) -> int:
        if not live:
            return 0
        return len(b.open_net) if self.has_starts else self._hook_open(b.name, now)

    def spark_span(self, now: float, live: bool) -> float:
        """Seconds the sparkline covers: the last minute while live; the whole session after
        the fact (a minute-long window at the end of a finished session is mostly empty)."""
        if live or self.first_t is None:
            return float(SPARK_SECONDS)
        return max(float(SPARK_SECONDS), now - self.first_t)

    @staticmethod
    def _spark(times: deque[float], now: float, span: float) -> list[int]:
        """Bids per bucket, SPARK_SECONDS buckets over the `span` seconds before `now`."""
        buckets = [0] * SPARK_SECONDS
        start = now - span
        width = span / SPARK_SECONDS
        for t in reversed(times):
            if t <= start:
                break
            i = int((t - start) / width)
            if 0 <= i < SPARK_SECONDS:
                buckets[i] += 1
            elif i == SPARK_SECONDS:
                buckets[-1] += 1
        return buckets

    def row(self, b: _Bidder, now: float, live: bool = True) -> dict[str, Any] | None:
        hooks = b.hook_events > 0
        req = b.requested if b.requested else b.net_requests
        if not (req or b.bids or b.won or b.bought or (live and b.open_net)):
            return None  # not bidding: ad server, identity, measurement ...
        slots = b.slots if b.requested else 0
        latency = b.latencies or b.ttr
        p95 = _p95(latency)
        obs = [
            {"currency": cur, "value": round(total / 1000, 6)} for cur, total in _by_value(b.obs)
        ]
        if not req and b.bought:
            state = "buyer_only"
        elif not hooks:
            state = "unknown"  # network only: bids are parsed after the capture
        elif b.bids == 0:
            state = "silent"
        elif (p95 is not None and p95 > SLOW_P95_MS) or (
            slots and b.timeouts / slots >= SLOW_TIMEOUT_SHARE
        ):
            state = "slow"
        else:
            state = "healthy"
        paths = sorted(b.paths)
        return {
            "bidder": b.name,
            "category": b.category,
            "path": "both" if len(paths) > 1 else (paths[0] if paths else None),
            "req": req,
            "net_req": b.net_requests,
            "slots": slots,
            "open": self._open(b, now, live),
            "bids": b.bids if hooks else None,
            "no_bids": b.no_bids if hooks else None,
            "bid_rate": _pct(b.bids, slots) if hooks and slots else None,
            "won": b.won if hooks else None,
            "timeouts": b.timeouts if hooks else None,
            "errors": b.errors,
            "median_ms": _median(latency),
            "p95_ms": p95,
            "latency_source": "network" if b.latencies else ("hook" if b.ttr else None),
            "last_cpm": b.last_cpm,
            "max_cpm": b.max_cpm,
            "currency": b.currency,
            "obs": obs,
            "obs_value": obs[0]["value"] if obs else None,
            "obs_currency": obs[0]["currency"] if obs else None,
            "rendered": b.rendered,
            "bought": b.bought,
            "spark": self._spark(b.bid_times, now, self.spark_span(now, live)),
            "state": state,
            "last_row": b.last_row,
            "last_t": b.last_t,
            "unmapped": b.unmapped,
        }

    def rows(self, now: float | None = None, *, live: bool = True) -> list[dict[str, Any]]:
        now = now if now is not None else (self.last_t or time.time())
        out = [r for b in self.bidders.values() if (r := self.row(b, now, live)) is not None]
        out.sort(key=lambda r: (-(r["obs_value"] or 0), -(r["bids"] or 0), -r["req"], r["bidder"]))
        return out

    def meters(
        self,
        now: float | None = None,
        *,
        started_at: float | None = None,
        live: bool = False,
        rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        now = now if now is not None else (self.last_t or time.time())
        rows = rows if rows is not None else self.rows(now, live=live)
        start = started_at if started_at is not None else self.first_t
        duration_s = max(0.0, now - start) if start is not None else 0.0
        times = sorted(self.auction_times)
        if live:
            window = min(60.0, duration_s) or 60.0
            recent = sum(1 for t in times if t > now - 60.0)
            per_min = round(recent * 60.0 / window, 1) if times else 0.0
        else:
            per_min = round(len(times) / (duration_s / 60.0), 1) if duration_s > 0 else None
        gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
        bids = sum(r["bids"] or 0 for r in rows)
        slots = sum(r["slots"] or 0 for r in rows)
        requests = sum(r["req"] or 0 for r in rows)
        timeouts = sum(r["timeouts"] or 0 for r in rows)
        top_timeout = max(rows, key=lambda r: r["timeouts"] or 0, default=None)
        in_flight = sum(r["open"] for r in rows)
        values: dict[str, float] = {}
        rendered = 0
        for b in self.bidders.values():
            for cur, total in b.obs.items():
                values[cur] = values.get(cur, 0.0) + total
            rendered += b.rendered
        hours = duration_s / 3600.0
        running = None
        for auction in reversed(list(self.auctions.values())):
            if live and not auction.ended and auction.t0 and now - auction.t0 <= OPEN_AUCTION_S:
                running = {
                    "auction_id": auction.auction_id,
                    "asked": len(auction.asked),
                    "answered": len(auction.answered),
                    "elapsed_ms": round((now - auction.t0) * 1000) if auction.t0 else None,
                    "timeout_ms": auction.timeout,
                }
            break
        return {
            "duration_s": round(duration_s, 1),
            "auctions": len(times),
            "auctions_per_min": per_min,
            "refresh_gap_median_s": _median(gaps),
            "bids": bids,
            "slots": slots,
            "requests": requests,
            "bid_rate": _pct(bids, slots),
            "in_flight": in_flight,
            "in_flight_source": "network" if self.has_starts else "hooks",
            "timeouts": timeouts,
            "timeout_rate": _pct(timeouts, slots),
            "top_timeout": (
                {"bidder": top_timeout["bidder"], "timeouts": top_timeout["timeouts"]}
                if top_timeout is not None and top_timeout["timeouts"]
                else None
            ),
            "observed": [
                {
                    "currency": cur,
                    "value": round(total / 1000, 6),
                    "per_hour": round(total / 1000 / hours, 4) if hours > 0 else None,
                }
                for cur, total in _by_value(values)
            ],
            "rendered_wins": rendered,
            "gam_renders": self.gam_renders,
            "running_auction": running,
            "spark_span_s": round(self.spark_span(now, live), 1),
            "hooks": any(b.hook_events for b in self.bidders.values()),
        }
