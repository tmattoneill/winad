"""The live event bus (U2): publish/subscribe rules, pipeline publish points, the bidder model."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

from fakes import FakeConn, attach_event, settle

from winad.capture.bus import BidderBoard, LiveBus, request_event
from winad.capture.pipeline import Pipeline
from winad.capture.records import RequestRecord
from winad.capture.session import DURATION, CaptureSession
from winad.core.classifier import Classifier
from winad.profiles import ExeSpec, Profile
from winad.storage.db import Store

PUBMATIC = "https://hbopenbid.pubmatic.com/translator?source=prebid-client"
GAM = "https://securepubads.g.doubleclick.net/gampad/ads?iu=x"
PLAIN = "https://medal.tv/api/feed"
PROFILE = Profile(name="medal", display_name="Medal", exe=ExeSpec(root="x", name="Medal.exe"))
CLASSIFIER = Classifier.load_default()


# -- the bus -------------------------------------------------------------------------------


def test_publish_without_subscribers_is_a_no_op() -> None:
    bus = LiveBus()
    built: list[int] = []

    def build() -> dict[str, Any]:
        built.append(1)
        return {}

    bus._emit("x", build)
    bus.publish("x", {"a": 1})
    assert built == [] and bus.published == 0 and not bus.active


def test_subscribers_get_events_in_order() -> None:
    async def main() -> None:
        bus = LiveBus()
        with bus.subscribe() as a, bus.subscribe() as b:
            for i in range(3):
                bus.publish("tick", {"i": i})
            got_a = await a.get(timeout=1)
            got_b = await b.get(timeout=1)
            assert [e.data["i"] for e in got_a] == [0, 1, 2]
            assert [e.seq for e in got_b] == [e.seq for e in got_a]
            assert await a.get(timeout=0.01) == []  # nothing more: times out empty
        assert not bus.active  # closing unsubscribes

    asyncio.run(main())


def test_full_queue_drops_oldest_and_counts() -> None:
    async def main() -> None:
        bus = LiveBus()
        sub = bus.subscribe(maxsize=3)
        for i in range(10):
            bus.publish("tick", {"i": i})  # never blocks, however slow the subscriber
        events = await sub.get(timeout=0)
        assert [e.data["i"] for e in events] == [7, 8, 9]
        assert sub.dropped == 7
        sub.close()

    asyncio.run(main())


def test_a_failing_subscriber_never_reaches_the_publisher() -> None:
    async def main() -> None:
        bus = LiveBus()
        good = bus.subscribe()
        bad = bus.subscribe()

        def boom(event: Any) -> None:
            raise RuntimeError("boom")

        bad._put = boom  # type: ignore[method-assign]
        bus.publish("tick", {})
        bus._emit("x", lambda: 1 / 0)  # type: ignore[arg-type,return-value]  # a bad payload builder
        assert bus.errors == 2
        assert len(await good.get(timeout=0)) == 1

    asyncio.run(main())


def test_publishing_from_another_thread_wakes_the_subscriber() -> None:
    async def main() -> None:
        bus = LiveBus()
        sub = bus.subscribe()
        threading.Thread(target=lambda: bus.publish("tick", {"x": 1})).start()
        events = await sub.get(timeout=2)
        assert [e.kind for e in events] == ["tick"]

    asyncio.run(main())


def test_request_events_are_built_only_for_ad_traffic() -> None:
    plain = RequestRecord(request_id="1", seq=0, hop=0, session_id="S1", url=PLAIN)
    assert request_event(plain, 1) is None
    ad = RequestRecord(
        request_id="2", seq=0, hop=0, session_id="S1", url=PUBMATIC, vendor="PubMatic",
        category="ssp", method="POST", resource_type="XHR", start_ts=1.0, end_ts=1.25,
        status=500, outcome="finished",
    )  # fmt: skip
    ev = request_event(ad, 3)
    assert ev is not None
    assert ev["host"] == "hbopenbid.pubmatic.com" and ev["ms"] == 250.0 and ev["failed"]
    assert ev["run_id"] == 3 and ev["row"] is None


# -- publish points in the pipeline --------------------------------------------------------


def _binding(payload: dict[str, Any]) -> dict[str, Any]:
    return {"name": "__winad", "payload": json.dumps(payload)}


def _traffic(conn: FakeConn) -> None:
    conn.emit("Target.attachedToTarget", attach_event(session="S1", type_="page"))
    for rid, url in (("1", PUBMATIC), ("2", PLAIN)):
        conn.emit(
            "Network.requestWillBeSent",
            {
                "requestId": rid,
                "request": {"url": url, "method": "POST"},
                "type": "XHR",
                "timestamp": 1.0,
                "wallTime": 1.7e9,
            },
            "S1",
        )
    for rid in ("1", "2"):
        conn.emit(
            "Network.loadingFailed",
            {"requestId": rid, "errorText": "net::ERR_FAILED", "type": "XHR", "timestamp": 1.3},
            "S1",
        )
    conn.emit(
        "Runtime.bindingCalled",
        _binding(
            {
                "lib": "prebid",
                "type": "bidResponse",
                "t": 1.7e12,
                "data": {"auctionId": "A1", "bidder": "pubmatic", "cpm": 1.84, "adUnitCode": "u"},
            }
        ),
        "S1",
    )
    conn.emit(
        "Runtime.consoleAPICalled",
        {"type": "error", "args": [{"type": "string", "value": "boom"}], "timestamp": 1.7e12},
        "S1",
    )


def test_pipeline_publishes_what_it_records_without_changing_it() -> None:
    async def main() -> tuple[list[Any], list[Any]]:
        bus = LiveBus()
        sub = bus.subscribe()
        conn = FakeConn()
        stored: list[tuple[str, Any]] = []

        class Writer:
            def submit(self, kind: str, run_id: int, record: Any) -> None:
                stored.append((kind, record))

        pipeline = Pipeline(conn, CLASSIFIER, Writer(), 5, bus=bus)  # type: ignore[arg-type]
        await pipeline.start()
        _traffic(conn)
        await settle()
        pipeline._last_bus_tick = 0.0
        pipeline.tick()
        await pipeline.finish("test", connected=False)
        return await sub.get(timeout=0), stored

    events, stored = asyncio.run(main())
    kinds = [e.kind for e in events]
    assert kinds[0] == "run" and events[0].data["event"] == "begin"
    assert "target" in kinds
    # The ad request starts (in flight) and completes; the plain one is not published.
    [start] = [e.data for e in events if e.kind == "request_start"]
    assert start["vendor"] == "PubMatic" and start["request_id"] == "1"
    [done] = [e.data for e in events if e.kind == "request"]
    assert done["outcome"] == "failed" and done["failed"] and done["run_id"] == 5
    [bid] = [e.data for e in events if e.kind == "ad_event"]
    assert (bid["type"], bid["vendor"], bid["cpm"]) == ("bidResponse", "PubMatic", 1.84)
    [con] = [e.data for e in events if e.kind == "console"]
    assert con["level"] == "error" and con["text"] == "boom"
    [tick] = [e.data for e in events if e.kind == "tick"]
    assert tick["records"] == 2 and tick["ad_events"] == 1
    assert events[-1].kind == "run" and events[-1].data["event"] == "end"
    # Everything was stored exactly as without a bus.
    assert sorted(k for k, _ in stored if k != "target") == [
        "ad_event",
        "console",
        "request",
        "request",
    ]


def test_pipeline_without_subscribers_or_bus_still_records() -> None:
    async def main(bus: LiveBus | None) -> int:
        conn = FakeConn()
        pipeline = Pipeline(conn, CLASSIFIER, None, 1, bus=bus)
        _traffic(conn)
        await settle()
        await pipeline.finish("test", connected=False)
        return pipeline.records

    assert asyncio.run(main(LiveBus())) == asyncio.run(main(None)) == 2


class _App:
    exe: Path | None = None

    @property
    def can_relaunch(self) -> bool:
        return True

    async def start(self, first: bool) -> dict[str, Any]:
        return {"webSocketDebuggerUrl": "ws://x", "Browser": "Chrome/152"}

    async def after_exit(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def app_version(self) -> str | None:
        return None


class _Conn(FakeConn):
    async def close(self) -> None:
        self.closed.set()


def test_capture_session_passes_the_bus_to_each_run(tmp_path: Path) -> None:
    async def main() -> tuple[list[Any], Any]:
        bus = LiveBus()
        sub = bus.subscribe()

        async def connect(url: str, recorder: Any) -> _Conn:
            conn = _Conn()
            asyncio.get_running_loop().call_later(0.02, _traffic, conn)
            return conn

        session = CaptureSession(
            PROFILE, _App(), tmp_path / "w.db", connect=connect, duration=0.2,
            tick_every=0.01, bus=bus,
        )  # fmt: skip
        result = await session.run()
        assert session.session_id == result.session_id == bus.session_id
        return await sub.get(timeout=0), result

    events, result = asyncio.run(main())
    assert result.reason == DURATION
    kinds = [e.kind for e in events]
    assert kinds[0] == "session" and "request" in kinds and "ad_event" in kinds
    store = Store(tmp_path / "w.db")
    assert store.sessions()[0]["requests"] == 2  # stored as usual
    store.close()


# -- the bidder model ----------------------------------------------------------------------


def _ad(type_: str, **kw: Any) -> dict[str, Any]:
    base = {"kind": "ad_event", "library": "prebid", "type": type_, "t": 100.0, "auction_id": "A"}
    return {**base, **kw}


def _req(**kw: Any) -> dict[str, Any]:
    base = {
        "kind": "request", "t": 100.0, "row": 1, "run_id": 1, "request_id": "r", "vendor": "PubMatic",
        "category": "ssp", "type": "XHR", "method": "POST", "outcome": "finished", "failed": False,
        "canceled": False, "ms": 200.0,
    }  # fmt: skip
    return {**base, **kw}


def test_board_counts_bids_wins_and_observed_value() -> None:
    board = BidderBoard(CLASSIFIER)
    for e in [
        _ad("auctionInit", t=100.0),
        _ad("bidRequested", bidder="pubmatic", slots=2, timeout=1500),
        _ad("bidRequested", bidder="rubicon_s2s", source="s2s", slots=2),
        _ad("bidRequested", bidder="openx", slots=2),
        _ad("bidResponse", bidder="pubmatic", cpm=1.84, currency="USD", ttr=212, t=100.2),
        _ad("noBid", bidder="rubicon_s2s"),
        _ad("bidTimeout", bidder="openx"),
        _ad("bidWon", bidder="pubmatic", cpm=1.84, currency="USD", ad_id="ad1"),
        _ad("adRenderSucceeded", ad_id="ad1"),
        _ad("auctionEnd"),
    ]:
        board.add(e)
    board.add(_req(row=7, ms=180.0))
    board.add(_req(row=8, ms=420.0, failed=True))
    board.add(_req(vendor="PubMatic", category="ssp", type="Image", row=9))  # a pixel, not a bid
    rows = {r["bidder"]: r for r in board.rows(101.0, live=False)}
    pm = rows["PubMatic"]
    assert (pm["req"], pm["slots"], pm["bids"], pm["bid_rate"], pm["won"]) == (1, 2, 1, 50.0, 1)
    assert pm["net_req"] == 2 and pm["errors"] == 1 and pm["last_row"] == 8
    assert pm["median_ms"] == 300.0 and pm["latency_source"] == "network"
    assert pm["obs_value"] == 0.00184 and pm["obs_currency"] == "USD" and pm["state"] == "healthy"
    assert rows["Magnite"]["path"] == "s2s" and rows["Magnite"]["state"] == "silent"
    assert rows["OpenX"]["timeouts"] == 1
    assert list(rows)[0] == "PubMatic"  # sorted by observed value
    m = board.meters(101.0, started_at=40.0, live=False)
    assert m["auctions"] == 1 and m["bids"] == 1 and m["slots"] == 6 and m["timeouts"] == 1
    assert m["observed"][0]["value"] == 0.00184 and m["observed"][0]["per_hour"] is not None
    assert m["rendered_wins"] == 1 and m["auctions_per_min"] == round(1 / (61 / 60), 1)


def test_board_in_flight_from_network_starts_and_from_hooks() -> None:
    board = BidderBoard(CLASSIFIER)
    start = {"kind": "request_start", "run_id": 1, "request_id": "r1", "vendor": "PubMatic",
             "category": "ssp", "type": "XHR", "method": "POST"}  # fmt: skip
    board.add(start)
    board.add({**start, "request_id": "r2"})
    assert board.rows(100.0)[0]["open"] == 2
    board.add(_req(request_id="r1"))
    assert board.rows(100.0)[0]["open"] == 1
    assert board.rows(100.0, live=False)[0]["open"] == 0  # an ended session has nothing open

    hooks = BidderBoard(CLASSIFIER)
    hooks.add(_ad("auctionInit", t=100.0))
    hooks.add(_ad("bidRequested", bidder="pubmatic"))
    hooks.add(_ad("bidRequested", bidder="openx"))
    hooks.add(_ad("noBid", bidder="openx"))
    rows = {r["bidder"]: r for r in hooks.rows(101.0)}
    assert rows["PubMatic"]["open"] == 1 and rows["OpenX"]["open"] == 0
    meters = hooks.meters(101.0, live=True)
    assert meters["in_flight"] == 1 and meters["in_flight_source"] == "hooks"
    assert meters["running_auction"]["asked"] == 2 and meters["running_auction"]["answered"] == 1
    assert hooks.rows(200.0)[0]["open"] == 0  # an auction without auctionEnd stops counting


def test_board_sparkline_and_network_only_bidders() -> None:
    board = BidderBoard(CLASSIFIER)
    for t in (41.5, 99.2, 99.8):
        board.add(_ad("bidResponse", bidder="pubmatic", t=t, cpm=0.5))
    board.add(_ad("bidRequested", bidder="pubmatic", t=40.0))
    spark = board.rows(100.0)[0]["spark"]
    assert len(spark) == 60 and sum(spark) == 3 and spark[-1] == 2
    board.add(_req(vendor="Criteo", category="ssp", request_id="c1"))
    criteo = next(r for r in board.rows(100.0) if r["bidder"] == "Criteo")
    assert criteo["state"] == "unknown" and criteo["bids"] is None and criteo["req"] == 1
    board.add_buyers(["Amazon DSP"])
    assert (
        next(r for r in board.rows(100.0) if r["bidder"] == "Amazon DSP")["state"] == "buyer_only"
    )


def test_board_flags_bidder_codes_no_rule_maps() -> None:
    board = BidderBoard(CLASSIFIER)
    for e in [
        _ad("auctionInit", t=100.0),
        _ad("bidRequested", bidder="zzunknownco", slots=1),
        _ad("bidRequested", bidder="pubmatic", slots=1),
        _ad("bidResponse", bidder="zzunknownco", cpm=0.5, currency="USD", ttr=100),
    ]:
        board.add(e)
    rows = {r["bidder"]: r for r in board.rows(101.0, live=False)}
    assert rows["zzunknownco"]["unmapped"] is True
    assert rows["PubMatic"]["unmapped"] is False
