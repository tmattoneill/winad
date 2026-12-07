"""The Live API (U2): bidder snapshot, SSE stream (store, polling fallback, in-process bus),
the live filter predicate, and capture control with a fake app and DevTools connection."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeConn, attach_event
from starlette.testclient import TestClient

from winad.analysis.run import analyse_session
from winad.api.app import create_app
from winad.api.routes import live as live_routes
from winad.api.routes.capture import CaptureController
from winad.api.routes.live import LiveFilter, live_events
from winad.capture.bus import ad_event_payload
from winad.capture.offline import replay_recording
from winad.core.classifier import Classifier
from winad.core.query import compile_query
from winad.profiles import ExeSpec, Profile
from winad.storage.db import Store

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}
CLASSIFIER = Classifier.load_default()
PROFILE = Profile(name="medal", display_name="Medal", exe=ExeSpec(root="x", name="Medal.exe"))
PUBMATIC = "https://hbopenbid.pubmatic.com/translator?source=prebid-client"

needs_fixture = pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")


@pytest.fixture(scope="module")
def replayed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("live") / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db, label="startup"))
    store = Store(db)
    analyse_session(store, session_id)
    store.close()
    return db


@pytest.fixture
def store_path(replayed: Path, tmp_path: Path) -> Path:
    """A private copy per test (some tests add a live session)."""
    db = tmp_path / "winad.db"
    shutil.copy(replayed, db)
    return db


def raw(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    return con


def sse_events(text: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for block in text.split("\n\n"):
        name = data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if name:
            out.append((name, data))
    return out


async def take(gen: AsyncIterator[Any], until: str, limit: int = 200) -> list[tuple[str, Any]]:
    """Events from the stream up to and including the first `until` event."""
    got: list[tuple[str, Any]] = []
    for _ in range(limit):
        name, data = await asyncio.wait_for(gen.__anext__(), timeout=10)
        if name is None:
            continue
        got.append((name, data))
        if name == until:
            return got
    raise AssertionError(f"no {until!r} in {[n for n, _ in got]}")


async def never() -> bool:
    return False


# -- the live filter -----------------------------------------------------------------------


def _filter(q: str) -> LiveFilter:
    return LiveFilter(compile_query(q, CLASSIFIER.resolve), CLASSIFIER.resolve)


REQ = {
    "kind": "request", "vendor": "PubMatic", "category": "ssp", "host": "hbopenbid.pubmatic.com",
    "url": PUBMATIC, "method": "POST", "type": "XHR", "status": 503, "failed": True, "ms": 812.0,
    "ad_context": True,
}  # fmt: skip
BID = {"kind": "ad_event", "type": "bidResponse", "bidder": "pubmatic", "vendor": "PubMatic"}
ERR = {"kind": "console", "level": "error", "text": "CORS blocked rlcdn", "url": "https://x/"}


@pytest.mark.parametrize(
    ("q", "req", "bid", "err"),
    [
        ("", True, True, True),
        ("vendor:pubmatic", True, True, False),
        ("bidder:pubmatic", True, True, False),
        ("-vendor:pubmatic", False, False, True),
        ("cat:ssp", True, False, False),
        ("-cat:ssp", False, True, True),
        ("host:*.pubmatic.com", True, False, False),
        ("path:/translator", True, False, False),
        ("method:post status:5xx type:xhr", True, False, False),
        ("ms>800", True, False, False),
        ("ms<800", False, False, False),
        ("is:failed", True, False, False),
        ("is:adctx", True, False, False),
        ("is:bid", True, False, False),
        ("rlcdn", False, False, True),
        ("vendor:magnite,pubmatic", True, True, False),
    ],
)
def test_live_filter(q: str, req: bool, bid: bool, err: bool) -> None:
    f = _filter(q)
    assert (f.match(REQ), f.match(BID), f.match(ERR)) == (req, bid, err)


def test_live_filter_rows_use_vendor_cat_and_text_only() -> None:
    row = {"bidder": "PubMatic", "category": "ssp"}
    assert _filter("vendor:pubmatic status:500").match_row(row)
    assert not _filter("vendor:magnite").match_row(row)
    assert _filter("cat:ssp").match_row(row) and not _filter("-cat:ssp").match_row(row)
    assert _filter("pubm").match_row(row)


# -- snapshot and the stream over an ended session ------------------------------------------


@needs_fixture
def test_bidder_snapshot_of_an_ended_session(store_path: Path) -> None:
    client = TestClient(create_app(store_path, TOKEN))
    r = client.get("/api/sessions/latest/live/bidders", headers=H)
    assert r.status_code == 200
    d = r.json()
    assert d["source"] == "store" and d["live"] is False
    assert d["rows"], "the startup recording has bid requests"
    assert {"bidder", "req", "open", "bids", "spark", "state"} <= d["rows"][0].keys()
    assert all(row["open"] == 0 for row in d["rows"])
    assert d["meters"]["in_flight"] == 0 and d["meters"]["duration_s"] > 0
    one = d["rows"][0]["bidder"]
    f = client.get("/api/sessions/latest/live/bidders", headers=H, params={"q": f'vendor:"{one}"'})
    assert [row["bidder"] for row in f.json()["rows"]] == [one]
    bad = client.get("/api/sessions/latest/live/bidders", headers=H, params={"q": "nope:1"})
    assert bad.json()["query"]["errors"][0]["term"] == "nope:1"
    assert client.get("/api/sessions/99/live/bidders", headers=H).status_code == 404
    assert client.get("/api/sessions/latest/live/bidders").status_code == 401


@needs_fixture
def test_stream_of_an_ended_session_sends_a_final_snapshot_and_ends(store_path: Path) -> None:
    client = TestClient(create_app(store_path, TOKEN))
    with client.stream("GET", "/api/live/stream", headers=H, params={"q": "cat:ssp"}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        text = r.read().decode()
    assert text.startswith("retry: 3000")
    events = sse_events(text)
    assert [n for n, _ in events] == ["hello", "snapshot", "end"]
    hello, snap, end = (d for _, d in events)
    assert hello["source"] == "store" and hello["live"] is False
    assert hello["query"]["terms"] == ["cat:ssp"]
    assert snap["final"] is True and snap["rows"] and snap["events"]
    assert all(e["category"] == "ssp" for e in snap["events"] if e["kind"] == "request")
    assert all(e["row"] for e in snap["events"])  # stored rows: the drawer can open them
    assert end["reason"] == "replay ended"


@needs_fixture
def test_stream_rejects_an_unknown_session_before_streaming(store_path: Path) -> None:
    client = TestClient(create_app(store_path, TOKEN))
    r = client.get("/api/live/stream", headers=H, params={"session": "42"})
    assert r.status_code == 404 and r.json()["error"] == "not_found"


# -- the polling fallback: a capture running in another process ------------------------------


def _open_live_session(db: Path) -> tuple[int, int, int]:
    """A live session (no end) with an empty run; returns (session, run, source run)."""
    con = raw(db)
    src_run = con.execute("SELECT MIN(id) FROM runs").fetchone()[0]
    now = time.time()
    cur = con.execute(
        "INSERT INTO sessions (profile, label, started_at) VALUES ('medal', 'live', ?)", (now,)
    )
    session_id = int(cur.lastrowid or 0)
    cur = con.execute("INSERT INTO runs (session_id, started_at) VALUES (?, ?)", (session_id, now))
    run_id = int(cur.lastrowid or 0)
    con.commit()
    con.close()
    return session_id, run_id, src_run


def _copy_requests(db: Path, src_run: int, run_id: int, after: int, n: int) -> int:
    """Copy n stored ad requests into the live run, as a capture would write them."""
    con = raw(db)
    cols = [
        r[1] for r in con.execute("PRAGMA table_info(requests)") if r[1] not in ("id", "run_id")
    ]
    rows = con.execute(
        "SELECT id FROM requests WHERE run_id = ? AND id > ? AND category IN ('ssp',"
        " 'prebid_server') ORDER BY id LIMIT ?",
        (src_run, after, n),
    ).fetchall()
    for (row_id,) in rows:
        con.execute(
            f"INSERT INTO requests (run_id, {', '.join(cols)}) SELECT ?, {', '.join(cols)} "
            "FROM requests WHERE id = ?",
            (run_id, row_id),
        )
    con.commit()
    con.close()
    return rows[-1][0] if rows else after


def _add_hook_events(db: Path, run_id: int, t: float) -> None:
    con = raw(db)
    events = [
        ("auctionInit", None, None, {"data": {"auctionId": "A9"}}),
        ("bidRequested", "pubmatic", None, {"data": {"auctionId": "A9", "bids": [{}, {}]}}),
        ("bidResponse", "pubmatic", 2.5, {"data": {"auctionId": "A9", "adId": "x1"}}),
        ("bidWon", "pubmatic", 2.5, {"data": {"auctionId": "A9", "adId": "x1"}}),
        ("adRenderSucceeded", None, None, {"data": {"bid": {"adId": "x1"}}}),
    ]
    for i, (type_, bidder, cpm, payload) in enumerate(events):
        con.execute(
            "INSERT INTO ad_events (run_id, library, type, auction_id, bidder, vendor, cpm,"
            " currency, payload, wall_time) VALUES (?, 'prebid', ?, 'A9', ?, ?, ?, 'USD', ?, ?)",
            (run_id, type_, bidder, "PubMatic" if bidder else None, cpm, json.dumps(payload),
             t + i * 0.1),
        )  # fmt: skip
    con.execute(
        "INSERT INTO console (run_id, kind, level, text, wall_time) VALUES (?, 'console',"
        " 'error', 'CORS blocked', ?)",
        (run_id, t),
    )
    con.commit()
    con.close()


@needs_fixture
def test_polling_fallback_follows_a_session_written_by_another_process(store_path: Path) -> None:
    session_id, run_id, src_run = _open_live_session(store_path)
    app = create_app(store_path, TOKEN)

    async def main() -> None:
        gen = live_events(app, str(session_id), "", disconnected=never, interval=0.05)
        first = await take(gen, "snapshot")
        assert [n for n, _ in first] == ["hello", "snapshot"]
        assert first[0][1]["source"] == "poll" and first[0][1]["live"] is True
        assert first[1][1]["rows"] == [] and first[1][1]["final"] is False

        # The capture writes rows; they arrive within a poll or two.
        started = time.monotonic()
        last = _copy_requests(store_path, src_run, run_id, 0, 5)
        _add_hook_events(store_path, run_id, time.time())
        got = await take(gen, "tick")
        while not any(n == "ad_event" for n, _ in got):
            got += await take(gen, "tick")
        assert time.monotonic() - started < 2.0
        kinds = [n for n, _ in got]
        assert "request" in kinds and "console" in kinds
        tick = got[-1][1]
        pm = next(r for r in tick["rows"] if r["bidder"] == "PubMatic")
        assert pm["bids"] == 1 and pm["won"] == 1 and pm["obs_value"] == 0.0025
        assert tick["meters"]["auctions"] == 1 and tick["idle_s"] is not None

        # More rows, then the capture ends the session: final snapshot and end.
        _copy_requests(store_path, src_run, run_id, last, 3)
        con = raw(store_path)
        con.execute(
            "UPDATE sessions SET ended_at = ?, end_reason = 'stopped by user' WHERE id = ?",
            (time.time(), session_id),
        )
        con.commit()
        con.close()
        rest = await take(gen, "end")
        names = [n for n, _ in rest]
        assert names[-2:] == ["snapshot", "end"]
        final = rest[-2][1]
        assert final["final"] is True and final["live"] is False
        assert all(r["open"] == 0 for r in final["rows"])
        assert rest[-1][1]["reason"] == "stopped by user"
        with pytest.raises(StopAsyncIteration):
            await gen.__anext__()

    asyncio.run(main())


@needs_fixture
def test_stream_stops_when_the_client_disconnects(store_path: Path) -> None:
    session_id, _, _ = _open_live_session(store_path)
    app = create_app(store_path, TOKEN)
    gone = False

    async def disconnected() -> bool:
        return gone

    async def main() -> None:
        nonlocal gone
        gen = live_events(app, str(session_id), "", disconnected=disconnected, interval=0.02)
        await take(gen, "snapshot")
        gone = True
        with pytest.raises(StopAsyncIteration):
            for _ in range(10):
                await asyncio.wait_for(gen.__anext__(), timeout=5)

    asyncio.run(main())


# -- capture control and the in-process bus ---------------------------------------------------


class FakeApp:
    exe: Path | None = None

    def __init__(self) -> None:
        self.closes = 0

    @property
    def can_relaunch(self) -> bool:
        return True

    async def start(self, first: bool) -> dict[str, Any]:
        return {"webSocketDebuggerUrl": "ws://127.0.0.1:9222/x", "Browser": "Chrome/152"}

    async def after_exit(self) -> None:
        return None

    async def close(self) -> None:
        self.closes += 1

    def app_version(self) -> str | None:
        return "1.0"


class Conn(FakeConn):
    async def close(self) -> None:
        self.closed.set()


def _controller(db: Path) -> tuple[CaptureController, list[Conn], list[FakeApp], list[int]]:
    conns: list[Conn] = []
    apps: list[FakeApp] = []
    analysed: list[int] = []

    async def connect(url: str, recorder: Any) -> Conn:
        conn = Conn()
        conns.append(conn)
        return conn

    def app_factory(profile: Profile, out: Any) -> FakeApp:
        apps.append(FakeApp())
        return apps[-1]

    def analyse(db_path: Path, session_id: int, ad_pages: tuple[str, ...]) -> dict[str, int]:
        analysed.append(session_id)
        return {"bid_request": 0}

    ctl = CaptureController(
        db,
        CLASSIFIER,
        app_factory=app_factory,
        connect=connect,
        analyse=analyse,
        profile_loader=lambda name: PROFILE,
        session_options={"tick_every": 0.01},
    )
    return ctl, conns, apps, analysed


def _emit_traffic(conn: FakeConn) -> None:
    conn.emit("Target.attachedToTarget", attach_event(session="S1", type_="page"))
    conn.emit(
        "Network.requestWillBeSent",
        {
            "requestId": "7",
            "request": {"url": PUBMATIC, "method": "POST"},
            "type": "XHR",
            "timestamp": 1.0,
            "wallTime": time.time(),
        },
        "S1",
    )
    conn.emit(
        "Runtime.bindingCalled",
        {
            "name": "__winad",
            "payload": json.dumps(
                {
                    "lib": "prebid",
                    "type": "bidResponse",
                    "t": time.time() * 1000,
                    "data": {
                        "auctionId": "A1",
                        "bidder": "pubmatic",
                        "cpm": 1.2,
                        "currency": "USD",
                    },
                }
            ),
        },
        "S1",
    )


def test_capture_control_endpoints(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    ctl, conns, apps, analysed = _controller(db)
    with TestClient(create_app(db, TOKEN, live=ctl)) as client:
        assert client.get("/api/capture/status", headers=H).json()["state"] == "idle"
        assert (
            client.post("/api/capture/start", headers=H, json={"duration": -1}).status_code == 400
        )
        assert (
            client.post("/api/capture/start", headers=H, json={"profile": "../x"}).status_code
            == 400
        )
        r = client.post("/api/capture/start", headers=H, json={"profile": "medal", "label": "ui"})
        assert r.status_code == 200, r.text
        status = r.json()
        assert status["state"] == "running" and status["session_id"] is not None
        assert status["label"] == "ui" and status["profile"] == "medal"
        again = client.post("/api/capture/start", headers=H, json={})
        assert again.status_code == 409 and again.json()["error"] == "conflict"
        r = client.post("/api/capture/stop", headers=H)
        assert r.status_code == 200
        done = r.json()
        assert done["state"] == "ended" and done["result"]["reason"] == "stopped by user"
        assert done["analysis"] == {"bid_request": 0} and analysed == [done["session_id"]]
        assert apps[0].closes == 1  # close_app semantics: stopping quits the app
        assert client.post("/api/capture/stop", headers=H).status_code == 409
    store = Store(db)
    [s] = store.sessions()
    assert s["label"] == "ui" and s["end_reason"] == "stopped by user" and s["ended_at"]
    store.close()


def test_stream_from_the_in_process_bus(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    ctl, conns, _, _ = _controller(db)
    app = create_app(db, TOKEN, live=ctl)

    async def main() -> None:
        await ctl.start("medal", "bus", 0)
        sid = ctl.session_id
        assert sid is not None
        for _ in range(100):  # the run connects, then its pipeline starts listening
            await asyncio.sleep(0.01)
            if conns:
                break
        await asyncio.sleep(0.05)
        gen = live_events(app, None, "", disconnected=never, interval=0.05)
        first = await take(gen, "snapshot")
        assert first[0][1]["source"] == "bus" and first[0][1]["session"]["id"] == sid
        started = time.monotonic()
        _emit_traffic(conns[0])
        got = await take(gen, "tick")
        while not any(n == "ad_event" for n, _ in got):
            got += await take(gen, "tick")
        assert time.monotonic() - started < 1.0  # bids show within a second
        kinds = [n for n, _ in got]
        assert "request_start" in kinds  # the bid request is in flight: not yet stored
        tick = next(d for n, d in reversed(got) if n == "tick")
        pm = next(r for r in tick["rows"] if r["bidder"] == "PubMatic")
        assert pm["open"] == 1 and pm["bids"] == 1 and tick["meters"]["in_flight"] == 1
        assert tick["meters"]["in_flight_source"] == "network"
        snap = await asyncio.to_thread(
            TestClient(app).get, f"/api/sessions/{sid}/live/bidders", headers=H
        )
        assert snap.json()["source"] == "bus"

        stopper = asyncio.create_task(ctl.stop())
        rest = await take(gen, "end")
        await stopper
        assert [n for n, _ in rest][-2:] == ["snapshot", "end"]
        assert rest[-1][1]["reason"] == "stopped by user"
        assert rest[-2][1]["final"] is True
        assert not ctl.bus.active  # the stream unsubscribed

    asyncio.run(main())


def test_bus_stream_sends_an_event_once_when_it_arrives_while_connecting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An event published after the stream subscribed but before it copied the capture's recent
    tail reaches both the snapshot and the subscription queue. The browser saw it twice."""
    db = tmp_path / "winad.db"
    ctl, conns, _, _ = _controller(db)
    app = create_app(db, TOKEN, live=ctl)

    async def main() -> None:
        await ctl.start("medal", "bus", 0)
        for _ in range(100):
            await asyncio.sleep(0.01)
            if conns:
                break
        await asyncio.sleep(0.05)
        loop = asyncio.get_running_loop()
        racing = ad_event_payload(
            row=None, run_id=1, t=time.time(), library="prebid", type_="bidResponse",
            auction_id="RACE", ad_unit="slot", bidder="pubmatic", vendor="PubMatic", cpm=1.0,
            currency="USD", size="300x250", media_type="banner", source="client", ttr=100.0,
            status=None, payload={},
        )  # fmt: skip
        real_resolve = live_routes._resolve
        fired = False

        def resolve_while_traffic_arrives(db_path: Path, value: str | None) -> dict[str, Any]:
            nonlocal fired
            if not fired:
                fired = True
                loop.call_soon_threadsafe(ctl.bus.publish, "ad_event", racing)
                time.sleep(0.1)  # the controller's own consumer files it in `recent`
            return real_resolve(db_path, value)

        monkeypatch.setattr(live_routes, "_resolve", resolve_while_traffic_arrives)
        gen = live_events(app, None, "", disconnected=never, interval=0.05)
        first = await take(gen, "snapshot")
        after = await take(gen, "tick")
        sent = list(first[-1][1]["events"]) + [d for n, d in after if n == "ad_event"]
        assert [e["auction_id"] for e in sent] == ["RACE"]
        stopper = asyncio.create_task(ctl.stop())
        await take(gen, "end")
        await stopper

    asyncio.run(main())


def test_server_shutdown_stops_a_capture_started_from_the_ui(tmp_path: Path) -> None:
    """Ctrl+C on `winad ui` (the lifespan's shutdown) saves the session and closes the app,
    as Ctrl+C on `winad capture` does."""
    db = tmp_path / "winad.db"
    ctl, _, apps, analysed = _controller(db)
    with TestClient(create_app(db, TOKEN, live=ctl)) as client:
        r = client.post("/api/capture/start", headers=H, json={"profile": "medal", "label": "ui"})
        assert r.status_code == 200 and r.json()["state"] == "running"
        sid = r.json()["session_id"]
    # leaving the client shuts the app down without a stop request
    assert ctl.state == "ended" and ctl.result is not None
    assert ctl.result.reason == "stopped by user"
    assert apps[0].closes == 1 and analysed == [sid]
    store = Store(db)
    [s] = store.sessions()
    assert s["end_reason"] == "stopped by user" and s["ended_at"]
    store.close()


def test_server_shutdown_without_a_capture_is_a_no_op(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    ctl, _, apps, _ = _controller(db)
    with TestClient(create_app(db, TOKEN, live=ctl)) as client:
        assert client.get("/api/capture/status", headers=H).json()["state"] == "idle"
    assert ctl.state == "idle" and apps == []
