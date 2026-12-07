import asyncio
import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from winad.capture.offline import replay_recording, verify_run
from winad.capture.records import (
    AdEventRecord,
    BodyRecord,
    ConsoleRecord,
    FrameRecord,
    RequestRecord,
)
from winad.cdp.sessions import TargetState
from winad.storage.db import MIGRATIONS, SCHEMA_VERSION, Item, Store, StoreWriter, _statements

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"


def request(rid: str = "1", **kw) -> RequestRecord:
    base: dict[str, Any] = dict(
        request_id=rid, seq=0, hop=0, session_id="S1", url="https://securepubads.g.doubleclick.net/gampad/ads?x=1",
        method="GET", vendor="Google Ad Manager", category="ad_server", status=200, outcome="finished",
        wall_time=time.time(), start_ts=1.0, end_ts=1.25, encoded_data_length=2048,
    )  # fmt: skip
    base.update(kw)
    return RequestRecord(**base)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "w.db")
    yield s
    s.close()


def test_migrates_once_and_reopens(tmp_path: Path) -> None:
    path = tmp_path / "w.db"
    Store(path).close()
    s = Store(path)
    assert s.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert s.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    s.close()


def test_refuses_a_newer_schema(tmp_path: Path) -> None:
    path = tmp_path / "w.db"
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    db.close()
    with pytest.raises(RuntimeError, match="schema"):
        Store(path)


def test_request_with_headers_and_bodies_round_trip(store: Store) -> None:
    sid = store.begin_session("medal", "test")
    run = store.begin_run(sid, browser="Chrome/152", app_version="2648.669.1")
    r = request(
        request_headers={"Accept": "*/*"},
        request_headers_raw={"cookie": "a=1"},
        request_extra={"associatedCookies": []},
        response_headers={"content-type": "application/json"},
        post_data='{"id":"x"}',
        has_post_data=True,
    )
    r.bodies = [
        BodyRecord("request", None, 10, "abc", b'{"id":"x"}'),
        BodyRecord("response", "application/json", 5000, "def", b'{"seatbid":[]}' * 300),
        BodyRecord("response", "image/gif", 43, "ghi", None),
        BodyRecord(
            "response", None, 0, None, None, error="No resource with given identifier found"
        ),
    ]
    assert store.write_batch([Item("request", run, r)]) == 0
    [row] = store.requests(session_id=sid)
    assert row["host"] == "securepubads.g.doubleclick.net"
    assert row["duration_ms"] == 250.0 and row["request_body_size"] == 10
    assert row["bodies"] == 2  # bodies with data
    headers = store.db.execute(
        "SELECT direction, source FROM headers WHERE request_row = ?", (row["id"],)
    ).fetchall()
    assert {(h[0], h[1]) for h in headers} == {
        ("request", "main"),
        ("request", "raw"),
        ("response", "main"),
    }
    bodies = store.bodies(row["id"])
    assert bodies[1]["data"] == b'{"seatbid":[]}' * 300
    assert bodies[2]["data"] is None and bodies[2]["sha256"] == "ghi"
    assert bodies[3]["error"].startswith("No resource")
    stored = store.db.execute(
        "SELECT length(data) FROM bodies WHERE id = ?", (bodies[1]["id"],)
    ).fetchone()[0]
    assert stored < 5000 / 4  # compressed


def test_frames_console_and_targets(store: Store) -> None:
    sid = store.begin_session("medal", None)
    run = store.begin_run(sid)
    target = TargetState(
        "S1", "T1", "page", "https://medal.tv/ads/x", "", attached_at=10.0, paused_ms=12.5
    )
    items = [
        Item("frame", run, FrameRecord("W1", "S1", "received", 2.0, 1, 5, "hello")),
        Item(
            "console",
            run,
            ConsoleRecord("exception", "error", "SyntaxError: x", "S1", 3.0, url="u", line=1),
        ),
        Item("target", run, target),
        Item("target", run, target),  # written again at run end: replaced, not duplicated
    ]
    assert store.write_batch(items) == 0
    assert store.db.execute("SELECT COUNT(*) FROM websocket_frames").fetchone()[0] == 1
    assert store.db.execute("SELECT text FROM console").fetchone()[0] == "SyntaxError: x"
    assert [tuple(r) for r in store.db.execute("SELECT type, paused_ms FROM targets")] == [
        ("page", 12.5)
    ]
    [summary] = store.sessions()
    assert summary["console_errors"] == 1 and summary["runs"] == 1


def test_duplicate_request_key_is_a_counted_failure(store: Store) -> None:
    run = store.begin_run(store.begin_session("medal", None))
    assert (
        store.write_batch([Item("request", run, request()), Item("request", run, request())]) == 1
    )
    assert len(store.requests()) == 1


def test_request_filters(store: Store) -> None:
    sid = store.begin_session("medal", None)
    run = store.begin_run(sid)
    old = time.time() - 3600
    store.write_batch(
        [
            Item("request", run, request("1")),
            Item(
                "request",
                run,
                request("2", url="https://api.medal.tv/x", vendor=None, category=None),
            ),
            Item(
                "request",
                run,
                request(
                    "3",
                    url="https://ib.adnxs.com/ut",
                    vendor="Microsoft (Xandr)",
                    category="ssp",
                    status=204,
                    wall_time=old,
                ),
            ),
        ]
    )
    assert len(store.requests(session_id=sid)) == 3
    assert len(store.requests(ads_only=True)) == 2
    assert [r["request_id"] for r in store.requests(vendor="xandr")] == ["3"]
    assert [r["request_id"] for r in store.requests(category="ad_server")] == ["1"]
    assert [r["request_id"] for r in store.requests(host="medal")] == ["2"]
    assert [r["request_id"] for r in store.requests(status=204)] == ["3"]
    assert {r["request_id"] for r in store.requests(since=time.time() - 60)} == {"1", "2"}
    assert len(store.requests(limit=1)) == 1


def test_writer_batches_flushes_and_closes(tmp_path: Path) -> None:
    async def scenario():
        writer = StoreWriter(tmp_path / "w.db", batch_size=7, flush_interval=10.0)
        await writer.start()
        sid = await writer.call("begin_session", "medal", None)
        run = await writer.call("begin_run", sid)
        for i in range(20):
            writer.submit("request", run, request(str(i)))
        await writer.flush()  # long flush_interval: only the marker gets these written
        assert writer.written == 20
        for i in range(20, 25):
            writer.submit("request", run, request(str(i)))
        await writer.close()  # nothing queued may be lost
        return writer

    writer = asyncio.run(scenario())
    assert writer.written == 25 and writer.dropped == 0 and writer.failed == 0
    store = Store(tmp_path / "w.db")
    assert store.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 25
    store.close()


def test_writer_drops_and_counts_when_full(tmp_path: Path) -> None:
    async def scenario():
        writer = StoreWriter(tmp_path / "w.db", max_queue=3)
        await writer.start()
        run = await writer.call("begin_run", await writer.call("begin_session", "medal", None))
        for i in range(10):  # no await in between: the writer can't drain
            writer.submit("request", run, request(str(i)))
        await writer.close()
        return writer

    writer = asyncio.run(scenario())
    assert writer.dropped == 7 and writer.written == 3


def with_body(rid: str, size: int) -> RequestRecord:
    r = request(rid)
    r.bodies = [BodyRecord("response", "application/json", size, "h", b"x" * size)]
    return r


def test_writer_bounds_the_queue_by_bytes_as_well_as_count(tmp_path: Path) -> None:
    """Bodies dominate memory: 50,000 queued 2 MB bodies would be 100 GB."""

    async def scenario():
        writer = StoreWriter(tmp_path / "w.db", max_bytes=3_500_000)
        await writer.start()
        run = await writer.call("begin_run", await writer.call("begin_session", "medal", None))
        for i in range(5):  # no await in between: the writer can't drain
            writer.submit("request", run, with_body(str(i), 1_000_000))
        await writer.flush()
        assert writer.queued_bytes == 0  # released once written
        writer.submit("request", run, with_body("later", 1_000_000))  # room again
        await writer.close()
        return writer

    writer = asyncio.run(scenario())
    assert writer.dropped == 2 and writer.written == 4 and writer.failed == 0


def test_writer_takes_one_item_bigger_than_the_byte_bound(tmp_path: Path) -> None:
    async def scenario():
        writer = StoreWriter(tmp_path / "w.db", max_bytes=1000)
        await writer.start()
        run = await writer.call("begin_run", await writer.call("begin_session", "medal", None))
        writer.submit("request", run, with_body("big", 100_000))  # alone: kept, not lost for good
        writer.submit("request", run, request("small"))  # the queue is over its bound: dropped
        await writer.close()
        return writer

    writer = asyncio.run(scenario())
    assert writer.written == 1 and writer.dropped == 1


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_replay_into_store_verifies_against_the_recording(tmp_path: Path) -> None:
    db = tmp_path / "w.db"
    session_id, run_id, stats = asyncio.run(replay_recording(STARTUP, db))
    store = Store(db)
    checks = verify_run(store, run_id, STARTUP)
    assert [c.name for c in checks if not c.ok] == []
    [session] = store.sessions()
    assert session["id"] == session_id and session["end_reason"] == "replay ended"
    assert session["ended_at"] - session["started_at"] < 60  # recorded length, not wall time
    assert stats["records"] == session["requests"]
    assert (
        store.db.execute("SELECT COUNT(*) FROM targets WHERE run_id = ?", (run_id,)).fetchone()[0]
        == stats["targets"]
    )
    assert store.db.execute("SELECT COUNT(*) FROM console").fetchone()[0] == stats["console"]
    store.close()


def test_replay_verifies_with_a_reused_request_id(tmp_path: Path) -> None:
    """The tracker stores a reused requestId as two requests; run_counts must agree."""

    def line(t: float, method: str, params: dict, session: str | None = None) -> str:
        msg: dict[str, Any] = {"method": method, "params": params}
        if session:
            msg["sessionId"] = session
        return json.dumps({"t": t, "dir": "in", "msg": msg})

    def attach(t: float, session: str) -> str:
        info = {"sessionId": session, "targetInfo": {"targetId": "T" + session, "type": "iframe"}}
        return line(t, "Target.attachedToTarget", {**info, "waitingForDebugger": False})

    def rws(t: float, url: str, session: str) -> str:
        params = {"requestId": "7.2", "request": {"url": url, "method": "GET"}, "timestamp": t}
        return line(t, "Network.requestWillBeSent", params, session)

    recording = tmp_path / "cdp.jsonl"
    finished = {"requestId": "7.2", "encodedDataLength": 10}
    lines = [
        attach(1.0, "A"),
        rws(2.0, "https://a.example/x", "A"),
        line(2.1, "Network.loadingFinished", {**finished, "timestamp": 2.1}, "A"),
        attach(900.0, "B"),
        rws(901.0, "https://b.example/sync", "B"),
        line(901.2, "Network.loadingFinished", {**finished, "timestamp": 901.2}, "B"),
    ]
    recording.write_text("".join(f"{x}\n" for x in lines))
    db = tmp_path / "w.db"
    _, run_id, _ = asyncio.run(replay_recording(recording, db))
    store = Store(db)
    checks = {c.name: c for c in verify_run(store, run_id, recording)}
    assert [n for n, c in checks.items() if not c.ok] == []
    assert checks["requests"].actual == 2 and checks["finished"].actual == 2
    store.close()


def test_v1_database_migrates_to_v2_keeping_its_rows(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    for statement in _statements(MIGRATIONS[0]):
        db.execute(statement)
    db.execute("PRAGMA user_version=1")
    db.execute("INSERT INTO sessions (profile, started_at) VALUES ('medal', 1.0)")
    db.execute("INSERT INTO runs (session_id, started_at) VALUES (1, 1.0)")
    db.execute(
        "INSERT INTO requests (run_id, request_id, seq, hop, kind, url) VALUES (1, '1', 0, 0, 'http', 'https://a.example/')"
    )
    db.commit()
    db.close()

    store = Store(path)
    assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 2
    assert [tuple(r) for r in store.db.execute("SELECT url, ad_context FROM requests")] == [
        ("https://a.example/", 0)
    ]
    assert store.db.execute("SELECT COUNT(*) FROM ad_events").fetchone()[0] == 0
    store.close()


def test_creative_bodies_are_stored_once_in_blobs(store: Store) -> None:
    run = store.begin_run(store.begin_session("medal", None))
    png = b"\x89PNG\r\n\x1a\n" + b"pixels" * 100

    def served(rid: str) -> RequestRecord:
        r = request(rid, url=f"https://tpc.googlesyndication.com/simgad/{rid}", ad_context=True)
        r.bodies = [BodyRecord("response", "image/png", len(png), "abc123", png, to_blob=True)]
        return r

    assert (
        store.write_batch([Item("request", run, served("1")), Item("request", run, served("2"))])
        == 0
    )
    assert store.db.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 1
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM bodies WHERE data IS NULL AND blob_sha256 = 'abc123'"
        ).fetchone()[0]
        == 2
    )
    rows = store.requests()
    assert all(r["bodies"] == 1 and r["ad_context"] == 1 for r in rows)
    assert store.bodies(rows[0]["id"])[0]["data"] == png
    assert store.blob("abc123")["size"] == len(png)  # type: ignore[index]


def test_ad_events_round_trip_and_filter(store: Store) -> None:
    sid = store.begin_session("medal", None)
    run = store.begin_run(sid)
    events = [
        AdEventRecord("prebid", "bidRequested", "S1", 1.0, "9.19.0", "pbjs", "A1", "ad-1", "ttd", "The Trade Desk"),
        AdEventRecord("prebid", "noBid", "S1", 1.2, "9.19.0", "pbjs", "A1", "ad-1", "ttd", "The Trade Desk"),
        AdEventRecord(
            "prebid", "bidResponse", "S1", 1.3, "9.19.0", "pbjs", "A1", "ad-1", "kueezrtb", "Kueez",
            cpm=0.42, currency="USD", size="300x250", media_type="banner", time_to_respond=312.0,
            payload={"adId": "x"},
        ),
        AdEventRecord("gpt", "slotRenderEnded", "S1", 2.0, ad_unit="/1/medal", status="filled"),
    ]  # fmt: skip
    assert store.write_batch([Item("ad_event", run, e) for e in events]) == 0
    assert len(store.ad_events(sid)) == 4
    ttd = store.ad_events(sid, vendor="The Trade Desk")
    assert [e["type"] for e in ttd] == ["bidRequested", "noBid"]
    [bid] = store.ad_events(sid, types=["bidResponse"])
    assert bid["cpm"] == 0.42 and bid["payload"] == {"adId": "x"}
    assert [e["library"] for e in store.ad_events(sid, library="gpt")] == ["gpt"]


def test_parsed_rows_replace_and_clear(store: Store) -> None:
    sid = store.begin_session("medal", None)
    run = store.begin_run(sid)
    store.write_batch([Item("request", run, request("1"))])
    row = store.requests()[0]["id"]
    store.replace_parsed([(row, "openrtb", 1, {"bids": 0})])
    store.replace_parsed([(row, "openrtb", 2, {"bids": 1})])  # re-run replaces
    [parsed] = store.parsed(sid, "openrtb")
    assert parsed["version"] == 2 and parsed["data"] == {"bids": 1}
    assert parsed["vendor"] == "Google Ad Manager"
    store.clear_parsed(sid)
    assert store.parsed(sid) == []


LONE = "\ud83d"  # half an emoji, as Chromium sends a console string cut mid-character


def test_lone_surrogate_costs_nothing(store: Store) -> None:
    run = store.begin_run(store.begin_session("medal", None))
    items = [Item("request", run, request(str(i))) for i in range(20)]
    items.append(
        Item("console", run, ConsoleRecord("console", "log", f"cut {LONE}", "S1", wall_time=1.0))
    )
    items.append(Item("request", run, request("p", post_data=f"x{LONE}", has_post_data=True)))
    assert store.write_batch(items) == 0
    assert len(store.requests()) == 21
    assert store.db.execute("SELECT text FROM console").fetchone()[0] == "cut �"


def test_one_bad_record_costs_only_itself(store: Store) -> None:
    run = store.begin_run(store.begin_session("medal", None))
    items = [
        Item("request", run, request("1")),
        Item("nonsense", run, None),
        Item("request", run, request("2")),
    ]
    assert store.write_batch(items) == 1
    assert {r["request_id"] for r in store.requests()} == {"1", "2"}


def test_locked_database_fails_the_batch_once_not_per_row(tmp_path: Path) -> None:
    store = Store(tmp_path / "w.db")
    run = store.begin_run(store.begin_session("medal", None))
    store.db.execute("PRAGMA busy_timeout=100")
    other = sqlite3.connect(tmp_path / "w.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.write_batch([Item("request", run, request(str(i))) for i in range(50)])
        assert time.monotonic() - started < 2.0
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert store.requests() == []
    assert store.write_batch([Item("request", run, request("1"))]) == 0
    store.close()


def test_writer_retries_a_batch_the_database_refused(tmp_path: Path) -> None:
    async def scenario() -> StoreWriter:
        writer = StoreWriter(tmp_path / "w.db", retry_delays=(0.01, 0.01))
        await writer.start()
        run = await writer.call("begin_run", await writer.call("begin_session", "medal", None))
        assert writer._store is not None
        real = writer._store.write_batch
        refusals = iter([True, True])

        def flaky(items):
            if next(refusals, False):
                raise sqlite3.OperationalError("database is locked")
            return real(items)

        writer._store.write_batch = flaky  # type: ignore[method-assign]
        writer.submit("request", run, request("1"))
        await writer.flush()
        await writer.close()
        return writer

    writer = asyncio.run(scenario())
    assert writer.stats()["written"] == 1 and writer.stats()["failed"] == 0
    assert writer.stats()["retries"] == 2


def test_writer_gives_up_after_its_retries(tmp_path: Path) -> None:
    async def scenario() -> StoreWriter:
        writer = StoreWriter(tmp_path / "w.db", retry_delays=(0.01,))
        await writer.start()
        assert writer._store is not None

        def refuse(items):
            raise sqlite3.OperationalError("disk I/O error")

        writer._store.write_batch = refuse  # type: ignore[method-assign]
        writer.submit("request", 1, request("1"))
        writer.submit("request", 1, request("2"))
        await writer.flush()
        await writer.close()
        return writer

    writer = asyncio.run(scenario())
    assert writer.stats()["failed"] == 2 and writer.stats()["retries"] == 1
