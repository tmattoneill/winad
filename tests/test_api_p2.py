"""API fixes from the 2026-12-05 code review (P2 findings 12, 13 and 24 to 26): caches that
follow analysis, polls that stay cheap, a broken profile file, internal errors in findings,
and the bidder snapshot's thread."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient
from test_api_live import _controller
from test_auctions import A1, build_auction_store
from test_findings import build_session

from winad.analysis.run import analyse_session
from winad.api.app import create_app
from winad.api.freshness import analysis_stamp, clear_app_caches
from winad.api.routes import auctions, live, sessions
from winad.api.store import connect
from winad.paths import data_dir
from winad.storage.db import Store

TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("p2dist")
    (d / "index.html").write_text("<!doctype html><title>WinAd</title>", encoding="utf-8")
    return d


def raw(db: Path) -> sqlite3.Connection:
    """Another process: its own connection that writes behind the API's back."""
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    return con


def synthetic_db(tmp_path: Path, *, sessions_: int = 1) -> tuple[Path, list[int]]:
    db = tmp_path / "winad.db"
    store = Store(db)
    ids = [build_session(store, label=f"s{i}", lean=True) for i in range(sessions_)]
    store.close()
    return db, ids


# -- 12: caches follow analysis ----------------------------------------------------------------


def test_stamp_moves_when_analysis_rewrites_a_session(tmp_path: Path) -> None:
    db, [first, second] = synthetic_db(tmp_path, sessions_=2)
    con = raw(db)
    before = analysis_stamp(con, first)
    assert analysis_stamp(con, first) == before
    other = analysis_stamp(con, second)
    # a vendor re-labelled in place (a rules edit then `winad analyse`): no id moves
    con.execute(
        "UPDATE requests SET vendor = 'Renamed' WHERE vendor = 'Kueez'"
        " AND run_id IN (SELECT id FROM runs WHERE session_id = ?)",
        (first,),
    )
    con.commit()
    renamed = analysis_stamp(con, first)
    assert renamed != before
    assert analysis_stamp(con, second) == other  # other sessions are not touched
    con.execute("UPDATE ad_events SET vendor = 'Renamed' WHERE vendor IS NOT NULL")
    con.commit()
    assert analysis_stamp(con, first) != renamed
    after_events = analysis_stamp(con, first)
    con.execute("DELETE FROM parsed")  # the parsed rows replaced
    con.commit()
    assert analysis_stamp(con, first) != after_events


def test_findings_show_a_terminal_analysis(tmp_path: Path, dist: Path) -> None:
    db, [sid] = synthetic_db(tmp_path)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    first = client.get(f"/api/sessions/{sid}/findings", headers=H).text
    con = raw(db)  # `winad analyse` in a terminal, after a rules edit
    con.execute("UPDATE requests SET vendor = 'Renamed' WHERE vendor = 'Kueez'")
    con.execute("UPDATE ad_events SET vendor = 'Renamed' WHERE vendor = 'Kueez'")
    con.commit()
    con.close()
    after = client.get(f"/api/sessions/{sid}/findings", headers=H).text
    assert after != first


def test_findings_cached_before_analysis_are_recomputed_after_it(
    tmp_path: Path, dist: Path
) -> None:
    db, [sid] = synthetic_db(tmp_path)
    con = raw(db)
    con.execute("DELETE FROM parsed")  # the capture has ended but analysis has not run yet
    con.commit()
    app = create_app(db, TOKEN, ui_dist=dist)
    client = TestClient(app)
    client.get(f"/api/sessions/{sid}/findings", headers=H)
    store = Store(db)
    analyse_session(store, sid)
    store.close()
    client.get(f"/api/sessions/{sid}/findings", headers=H)
    assert len(app.state.findings_cache) == 2  # a new key, not the stale entry again


def test_findings_baseline_reanalysis_is_seen(tmp_path: Path, dist: Path) -> None:
    db, [base, sid] = synthetic_db(tmp_path, sessions_=2)
    app = create_app(db, TOKEN, ui_dist=dist)
    client = TestClient(app)
    client.get(f"/api/sessions/{sid}/findings", headers=H)
    con = raw(db)  # only the baseline session is re-analysed
    con.execute(
        "UPDATE requests SET vendor = 'Renamed' WHERE vendor = 'Kueez'"
        " AND run_id IN (SELECT id FROM runs WHERE session_id = ?)",
        (base,),
    )
    con.commit()
    client.get(f"/api/sessions/{sid}/findings", headers=H)
    assert len(app.state.findings_cache) == 2


def test_auctions_show_a_terminal_analysis(tmp_path: Path, dist: Path) -> None:
    db = tmp_path / "winad.db"
    build_auction_store(db)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    before = client.get(f"/api/sessions/latest/auctions/{A1}", headers=H).text
    con = raw(db)
    con.execute("UPDATE ad_events SET vendor = 'Renamed' WHERE vendor = 'PubMatic'")
    con.execute("UPDATE requests SET vendor = 'Renamed' WHERE vendor = 'PubMatic'")
    con.commit()
    con.close()
    after = client.get(f"/api/sessions/latest/auctions/{A1}", headers=H).text
    assert after != before


def test_capture_analysis_clears_the_caches(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    ctl, _, _, analysed = _controller(db)
    app = create_app(db, TOKEN, live=ctl)
    app.state.findings_cache = {"stale": {"findings": []}}
    auctions._cache[("stale",)] = []
    sessions._closed_stats.put(("stale",), 1, {})
    with TestClient(app) as client:
        client.post("/api/capture/start", headers=H, json={"profile": "medal"})
        # the caches are filled while analysis runs, like a Brief opened on the ended session
        app.state.findings_cache["during"] = {}
        client.post("/api/capture/stop", headers=H)
    assert analysed
    assert app.state.findings_cache == {}
    assert ("stale",) not in auctions._cache
    assert sessions._closed_stats.get(("stale",), 1) is None


# -- 13: polls stay cheap ----------------------------------------------------------------------


class Counting:
    """The SQL statements a route module runs through `connect`, to compare calls without
    timing them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, module: Any):
        self.statements: list[str] = []
        real = module.connect

        @contextlib.contextmanager
        def counting(db_path: Path) -> Iterator[sqlite3.Connection]:
            with real(db_path) as db:
                db.set_trace_callback(self.statements.append)
                yield db

        monkeypatch.setattr(module, "connect", counting)

    def take(self) -> list[str]:
        taken = list(self.statements)
        self.statements.clear()
        return taken


def test_closed_sessions_are_not_counted_again(
    tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, ids = synthetic_db(tmp_path, sessions_=3)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    sessions._closed_stats.clear()
    counter = Counting(monkeypatch, sessions)
    first = client.get("/api/sessions", headers=H).json()
    cold = counter.take()
    second = client.get("/api/sessions", headers=H).json()
    warm = counter.take()
    assert second == first
    # one grouped query over all the sessions, then none: a poll reads no request rows
    assert sum("requests" in sql for sql in cold) <= 3
    assert not any("requests" in sql for sql in warm)
    # a live session is counted on every call, and a closed one is left alone
    con = raw(db)
    con.execute("UPDATE sessions SET ended_at = NULL WHERE id = ?", (ids[-1],))
    con.commit()
    run = con.execute("SELECT id FROM runs WHERE session_id = ?", (ids[-1],)).fetchone()[0]
    before = {i["id"]: i for i in client.get("/api/sessions", headers=H).json()["items"]}
    con.execute(
        "INSERT INTO requests (run_id, request_id, seq, hop, kind, url, wall_time)"
        " VALUES (?, 'new', 0, 0, 'http', 'https://x.example/', 1.0)",
        (run,),
    )
    con.commit()
    counter.take()
    after = {i["id"]: i for i in client.get("/api/sessions", headers=H).json()["items"]}
    assert after[ids[-1]]["requests"] == before[ids[-1]]["requests"] + 1
    assert after[ids[0]] == before[ids[0]]
    live_sql = counter.take()
    assert any("requests" in sql for sql in live_sql)


def test_session_list_numbers(tmp_path: Path, dist: Path) -> None:
    db, [first, second] = synthetic_db(tmp_path, sessions_=2)
    con = raw(db)

    def expect(session_id: int) -> dict[str, Any]:
        n = lambda sql: con.execute(sql, (session_id,)).fetchone()[0]  # noqa: E731
        base = "FROM requests q JOIN runs r ON r.id = q.run_id WHERE r.session_id = ?"
        return {
            "requests": n(f"SELECT COUNT(*) {base}"),
            "ad_requests": n(f"SELECT COUNT(*) {base} AND q.category IS NOT NULL"),
            "ad_context_requests": n(f"SELECT COUNT(*) {base} AND q.ad_context = 1"),
            "runs": n("SELECT COUNT(*) FROM runs WHERE session_id = ?"),
        }

    items = TestClient(create_app(db, TOKEN, ui_dist=dist)).get("/api/sessions", headers=H).json()
    assert [i["id"] for i in items["items"]] == [second, first]  # newest first
    for item in items["items"]:
        want = expect(item["id"])
        assert {k: item[k] for k in want} == want
        assert item["requests"] > 0 and item["prebid_versions"] == ["9.19.0"]
        assert item["live"] is False and item["minutes"] == 10.0
        assert set(item) >= {"app", "browser", "sites", "label", "profile", "end_reason"}


def test_closed_summary_is_cached_and_cleared(
    tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, [sid] = synthetic_db(tmp_path)
    app = create_app(db, TOKEN, ui_dist=dist)
    client = TestClient(app)
    sessions._closed_summaries.clear()
    calls: list[int] = []
    real = sessions._summary

    def counting(*args: Any) -> dict[str, Any]:
        calls.append(1)
        return real(*args)

    monkeypatch.setattr(sessions, "_summary", counting)
    first = client.get(f"/api/sessions/{sid}/summary", headers=H).json()
    assert client.get(f"/api/sessions/{sid}/summary", headers=H).json() == first
    assert len(calls) == 1
    clear_app_caches(app)
    client.get(f"/api/sessions/{sid}/summary", headers=H)
    assert len(calls) == 2


def test_closed_numbers_expire_so_a_terminal_analysis_shows(
    tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _ = synthetic_db(tmp_path)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    sessions._closed_stats.clear()
    clock = [1000.0]
    monkeypatch.setattr(sessions._closed_stats, "clock", lambda: clock[0])

    def ad_requests() -> int:
        return client.get("/api/sessions", headers=H).json()["items"][0]["ad_requests"]

    before = ad_requests()
    assert before > 0
    con = raw(db)  # `winad analyse` after the vendor rules changed
    con.execute("UPDATE requests SET category = NULL, vendor = NULL")
    con.commit()
    con.close()
    assert ad_requests() == before  # inside the minute, the cached numbers stand
    clock[0] += 61
    assert ad_requests() == 0


def test_first_read_of_the_store_feed_matches_a_full_read(tmp_path: Path) -> None:
    """The bounded first read gives the board and tail a full read would."""
    from winad.core.classifier import Classifier
    from winad.core.query import compile_query

    db, [sid] = synthetic_db(tmp_path)
    con = raw(db)
    run = con.execute("SELECT id FROM runs WHERE session_id = ?", (sid,)).fetchone()[0]
    # traffic before the first ad row: it must still set the session's span
    con.executemany(
        "INSERT INTO requests (run_id, request_id, seq, hop, kind, url, host, wall_time)"
        " VALUES (?, ?, 0, 0, 'http', 'https://cdn.example/a.js', 'cdn.example', ?)",
        [(run, f"early{i}", 1.0 + i) for i in range(5)],
    )
    con.commit()
    con.close()
    classifier = Classifier.load_default()

    def feed(keep: int | None, bounded: bool) -> tuple[live.StoreFeed, list[dict[str, Any]]]:
        compiled = compile_query("", classifier.resolve)
        f = live.StoreFeed(db, sid, classifier, compiled, live.LiveFilter(compiled))
        if not bounded:
            f.polls = 1  # not the first read, so every row is decoded
            tail = f.poll(keep)
            with connect(db) as con:
                f._buyers(con)
            return f, tail
        return f, f.poll(keep)

    full, full_tail = feed(None, bounded=False)
    bounded, bounded_tail = feed(None, bounded=True)
    assert bounded.board.rows(1e9, live=False) == full.board.rows(1e9, live=False)
    assert bounded.board.first_t == full.board.first_t and bounded.board.last_t == full.board.last_t
    assert bounded.last_row_at == full.last_row_at
    assert bounded_tail == full_tail
    assert len(full_tail) > 3
    _, last_two = feed(2, bounded=True)
    assert last_two == full_tail[-2:]
    _, none = feed(0, bounded=True)
    assert none == []


# -- 24: a broken profile file -----------------------------------------------------------------


def profile_db(tmp_path: Path, profile: str, count: int = 1) -> Path:
    db = tmp_path / "winad.db"
    store = Store(db)
    for i in range(count):
        sid = store.begin_session(profile, f"s{i}")
        store.begin_run(sid)
        store.end_session(sid, "test")
    store.close()
    return db


@pytest.mark.parametrize("text", ["name: [unclosed\n", "- a\n- b\n", "exe: just text\nname: x\n"])
def test_a_broken_profile_file_does_not_break_the_session_list(
    tmp_path: Path, dist: Path, text: str
) -> None:
    folder = data_dir() / "profiles"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "broken.yaml").write_text(text, encoding="utf-8")
    db = profile_db(tmp_path, "broken", count=2)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    items = client.get("/api/sessions", headers=H).json()["items"]
    assert [i["app"] for i in items] == ["broken", "broken"]
    summary = client.get("/api/sessions/latest/summary", headers=H)
    assert summary.status_code == 200 and summary.json()["session"]["app"] == "broken"


def test_profile_names_are_read_once_per_request(
    tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = profile_db(tmp_path, "medal", count=4)
    loaded: list[str] = []
    real = sessions.load_profile

    def counting(name: str) -> Any:
        loaded.append(name)
        return real(name)

    monkeypatch.setattr(sessions, "load_profile", counting)
    items = TestClient(create_app(db, TOKEN, ui_dist=dist)).get("/api/sessions", headers=H)
    assert {i["app"] for i in items.json()["items"]} == {"Medal"}
    assert loaded == ["medal"]


# -- 25: internal errors in findings are not 404 or 400 ------------------------------------------


@pytest.mark.parametrize("error", [KeyError("k"), IndexError("i"), ValueError("v")])
def test_internal_errors_in_findings_are_500(
    tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    from winad.api.routes import findings

    db, [sid] = synthetic_db(tmp_path)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(findings, "brief", broken)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist), raise_server_exceptions=False)
    r = client.get(f"/api/sessions/{sid}/findings", headers=H)
    assert r.status_code == 500 and r.json()["error"] == "server_error"


def test_findings_input_errors_stay_400_and_404(tmp_path: Path, dist: Path) -> None:
    db, [sid] = synthetic_db(tmp_path)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist), raise_server_exceptions=False)
    assert client.get(f"/api/sessions/{sid}/findings?baseline=x", headers=H).status_code == 400
    assert client.get(f"/api/sessions/{sid}/findings?baseline=99", headers=H).status_code == 404
    assert client.get("/api/sessions/99/findings", headers=H).status_code == 404
    assert client.get("/api/sessions/abc/findings", headers=H).status_code == 400
    assert client.get(f"/api/sessions/{sid}/findings?baseline=none", headers=H).status_code == 200


# -- 26: /live/bidders and the event loop ------------------------------------------------------


def test_bidder_snapshot_of_a_running_capture_reads_the_board_on_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "winad.db"
    ctl, *_ = _controller(db)
    app = create_app(db, TOKEN, live=ctl)
    seen: list[int] = []
    real = live._board_view

    def spy(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seen.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(live, "_board_view", spy)

    async def main() -> int:
        await ctl.start("medal", "bus", 0)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                r = await client.get(f"/api/sessions/{ctl.session_id}/live/bidders", headers=H)
            assert r.status_code == 200 and r.json()["source"] == "bus"
        finally:
            await ctl.stop()
        return threading.get_ident()

    loop_thread = asyncio.run(main())
    assert seen == [loop_thread]


def test_bidder_snapshot_of_a_stored_session_does_not_block_the_loop(
    tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, [sid] = synthetic_db(tmp_path)
    app = create_app(db, TOKEN, ui_dist=dist)
    polled: list[int] = []
    real = live.StoreFeed.poll

    def spy(self: live.StoreFeed, keep: int | None = None) -> list[dict[str, Any]]:
        polled.append(threading.get_ident())
        return real(self, keep)

    monkeypatch.setattr(live.StoreFeed, "poll", spy)

    async def main() -> tuple[int, dict[str, Any]]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            r = await client.get(f"/api/sessions/{sid}/live/bidders", headers=H)
        return threading.get_ident(), r.json()

    loop_thread, body = asyncio.run(main())
    assert body["source"] == "store" and body["rows"]
    assert polled and loop_thread not in polled
