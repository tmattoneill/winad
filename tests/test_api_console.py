"""Console API (U3): levels, grouping, vendor attribution, request links, the console filter."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from winad.analysis.run import analyse_session
from winad.api.app import create_app
from winad.api.console_queries import bucket, compile_console_query, message_url, normalise
from winad.capture.offline import replay_recording
from winad.storage.db import Store

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}
ENVELOPE = "https://api.rlcdn.com/api/identity/envelope?pid=13310&gdpr=1&ts={n}"


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("dist")
    (d / "index.html").write_text("<!doctype html><title>WinAd</title>", encoding="utf-8")
    return d


# -- pure helpers ------------------------------------------------------------------------------


def test_levels_bucket() -> None:
    assert bucket("exception", None) == "error"
    assert bucket("console", "error") == "error"
    assert bucket("console", "assert") == "error"
    assert bucket("log", "warning") == "warning"
    assert bucket("console", "debug") == "verbose"
    assert bucket("console", "endGroup") == "verbose"
    assert bucket("log", "verbose") == "verbose"
    assert bucket("console", "log") == "info"
    assert bucket("console", "timeEnd") == "info"


def test_normalise_groups_repeats() -> None:
    a = normalise(
        "Access to fetch at 'https://api.rlcdn.com/api/identity/envelope?pid=1&x=abc' from "
        "origin 'https://medal.tv' has been blocked by CORS policy: No header\nmore"
    )
    b = normalise(
        "Access to fetch at 'https://api.rlcdn.com/api/identity/envelope?pid=2&x=def' from "
        "origin 'https://medal.tv' has been blocked by CORS policy: No header"
    )
    assert a == b
    assert "?…'" in a and "more" not in a
    assert normalise("slot 12 took 340.5 ms") == normalise("slot 7 took 12 ms")
    assert normalise("id 3f2a9c1be0d4 done") == normalise("id 9e8d7c6b5a41 done")
    assert normalise("id 123e4567-e89b-12d3-a456-426614174000") == "id <id>"


def test_message_url() -> None:
    assert message_url("Access to fetch at 'https://a.example/x?y=1' from origin 'https://b'") == (
        "https://a.example/x?y=1"
    )
    assert message_url("GET https://c.example/p 404") == "https://c.example/p"
    assert message_url("no url here") is None
    assert message_url(None) is None


def test_console_query_errors_and_terms() -> None:
    f = compile_console_query("vendor:liveramp level:warn,error is:linked -cors bogus:1 is:nope")
    assert f.terms == ["vendor:liveramp", "level:warn,error", "is:linked", "-cors"]
    assert [e.term for e in f.errors] == ["bogus:1", "is:nope"]
    bad = compile_console_query("level:loud")
    assert bad.errors and "level takes" in bad.errors[0].reason


# -- synthetic store ---------------------------------------------------------------------------


def _request(db: sqlite3.Connection, run: int, rid: str, seq: int, url: str, t: float, **kw) -> int:
    cols = {
        "run_id": run, "request_id": rid, "seq": seq, "hop": 0, "kind": "http",
        "cdp_session_id": kw.pop("sid", "ad"), "method": "GET", "url": url,
        "host": url.split("/")[2], "wall_time": t, **kw,
    }  # fmt: skip
    cur = db.execute(
        f"INSERT INTO requests ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        list(cols.values()),
    )
    return int(cur.lastrowid or 0)


def _console(db: sqlite3.Connection, run: int, t: float, **kw) -> None:
    cols = {"run_id": run, "cdp_session_id": "ad", "kind": "log", "level": "error",
            "wall_time": t, **kw}  # fmt: skip
    db.execute(
        f"INSERT INTO console ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        list(cols.values()),
    )


@pytest.fixture(scope="module")
def syn(tmp_path_factory: pytest.TempPathFactory, dist: Path) -> tuple[TestClient, int, dict]:
    path = tmp_path_factory.mktemp("console") / "winad.db"
    store = Store(path)
    sid = store.begin_session("test", "console")
    run = store.begin_run(sid)
    db = store.db
    db.execute(
        "INSERT INTO targets (run_id, cdp_session_id, target_id, type, url) VALUES"
        " (?, 'ad', 't1', 'page', 'https://medal.tv/ads/x'),"
        " (?, 'app', 't2', 'page', 'https://medal.tv/app')",
        (run, run),
    )
    cors = json.dumps({"corsError": "MissingAllowOriginHeader"})
    rows: dict[str, int] = {}
    # Two LiveRamp envelope calls blocked by CORS, each with a CORS message (no network id,
    # links by URL) and a "Failed to load resource" (links by network request id).
    for i, t in enumerate((100.0, 130.0)):
        url = ENVELOPE.format(n=i)
        rows[f"env{i}"] = _request(
            db, run, f"7024.{i}", i, url, t, vendor="LiveRamp", category="identity",
            status=401, outcome="failed", cors_error=cors, error_text="net::ERR_FAILED",
            ad_context=1,
        )  # fmt: skip
        _console(
            db, run, t + 0.5, source="javascript",
            text=f"Access to fetch at '{url}' from origin 'https://medal.tv' has been blocked "
            "by CORS policy: No 'Access-Control-Allow-Origin' header is present.",
            url="https://medal.tv/ads/x",
        )  # fmt: skip
        _console(db, run, t + 0.6, source="network", url=url, network_request_id=f"7024.{i}",
                 text="Failed to load resource: net::ERR_FAILED")  # fmt: skip
    # A reused request id: the console line belongs to the later request.
    rows["early"] = _request(db, run, "9.1", 10, "https://ads.pubmatic.com/a", 50.0,
                             vendor="PubMatic", status=200)  # fmt: skip
    rows["late"] = _request(db, run, "9.1", 11, "https://ads.pubmatic.com/b", 200.0,
                            vendor="PubMatic", status=404, outcome="finished")  # fmt: skip
    _console(db, run, 200.2, source="network", url="https://ads.pubmatic.com/b",
             network_request_id="9.1",
             text="Failed to load resource: the server responded with a status of 404 ()")  # fmt: skip
    # App noise: info messages that differ only by numbers, a warning, an exception.
    for n in (1, 2, 3):
        _console(db, run, 150.0 + n, cdp_session_id="app", kind="console", level="log",
                 source="console-api", text=f"render took {n * 11} ms")  # fmt: skip
    _console(db, run, 160.0, cdp_session_id="app", kind="console", level="warning",
             source="console-api", text="deprecated api")  # fmt: skip
    _console(db, run, 161.0, cdp_session_id="app", kind="exception", level="error",
             source="javascript", text="TypeError: x is undefined\n    at f (app.js:1:2)",
             stack=json.dumps([{"url": "https://medal.tv/app.js", "lineNumber": 1}]))  # fmt: skip
    _console(db, run, 162.0, cdp_session_id="app", kind="console", level="debug",
             source="console-api", text="dbg")  # fmt: skip
    db.commit()
    store.end_session(sid, "test")
    store.close()
    return TestClient(create_app(path, TOKEN, ui_dist=dist)), sid, rows


def get(c: TestClient, sid: int, **params) -> dict:
    r = c.get(f"/api/sessions/{sid}/console", params=params, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_grouped_counts_and_order(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, _ = syn
    d = get(c, sid)
    assert d["group"] == "message"
    assert d["counts"] == {"error": 6, "warning": 1, "info": 3, "verbose": 1}
    assert d["total"] == 11
    groups = d["groups"]
    # Ad-vendor errors first (LiveRamp twice, PubMatic), then the rest by count.
    assert [g["vendor"] for g in groups[:3]] == ["LiveRamp", "LiveRamp", "PubMatic"]
    assert groups[3]["count"] == 3 and groups[3]["level"] == "info"
    assert groups[3]["message"].startswith("render took")
    cors = next(g for g in groups if "CORS policy" in g["message"])
    assert cors["count"] == 2 and cors["linked"] == 2
    assert cors["failed_linked"] == 2  # a CORS block is a failed request
    assert cors["target"] == "ad page" and cors["ad_context"]
    assert cors["requests"][0]["host"] == "api.rlcdn.com"
    assert cors["requests"][0]["state"] == "CORS MissingAllowOriginHeader"
    assert cors["requests"][0]["count"] == 2
    assert sum(cors["histogram"]) == 2
    assert cors["first_seen"] == 100.5 and cors["last_seen"] == 130.5
    assert sum(d["timeline"]["errors"]) == 6


def test_cors_entries_open_their_requests(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, rows = syn
    groups = get(c, sid)["groups"]
    cors = next(g for g in groups if "CORS policy" in g["message"])
    d = get(c, sid, group="none", key=cors["key"])
    assert d["total"] == 2
    assert [e["request"]["row"] for e in d["items"]] == [rows["env0"], rows["env1"]]
    assert {e["link"] for e in d["items"]} == {"url"}
    assert d["items"][0]["request"]["failed"] is True
    assert d["items"][0]["request"]["cors_error"] == "MissingAllowOriginHeader"
    failed = next(g for g in groups if g["vendor"] == "LiveRamp" and g is not cors)
    d2 = get(c, sid, group="none", key=failed["key"])
    assert [e["link"] for e in d2["items"]] == ["network_request_id"] * 2
    assert [e["request"]["row"] for e in d2["items"]] == [rows["env0"], rows["env1"]]


def test_reused_request_id_links_the_later_request(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, rows = syn
    d = get(c, sid, group="none", q="vendor:pubmatic")
    assert d["total"] == 1
    assert d["items"][0]["request"]["row"] == rows["late"]
    assert d["items"][0]["request"]["status"] == 404


def test_level_filter_keeps_counts(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, _ = syn
    d = get(c, sid, level="warning,error")
    assert d["total"] == 7
    assert d["counts"]["info"] == 3  # chips still show what the level filter hides
    assert d["hidden"]["level"] == 4
    assert c.get(f"/api/sessions/{sid}/console?level=loud", headers=H).status_code == 400
    assert c.get(f"/api/sessions/{sid}/console?group=x", headers=H).status_code == 400


def test_app_messages_can_be_hidden(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, _ = syn
    d = get(c, sid, app="0")
    assert d["total"] == 5 and d["hidden"]["app"] == 6
    assert all(g["ad_context"] for g in d["groups"])


def test_console_query_fields(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, _ = syn
    assert get(c, sid, group="none", q="is:linked")["total"] == 5
    assert get(c, sid, group="none", q="is:exception")["total"] == 1
    assert get(c, sid, group="none", q="level:warn")["total"] == 1
    assert get(c, sid, group="none", q="host:rlcdn")["total"] == 4
    assert get(c, sid, group="none", q="source:network")["total"] == 3
    assert get(c, sid, group="none", q="render -took")["total"] == 0
    assert get(c, sid, group="none", q="is:error -vendor:liveramp")["total"] == 2
    d = get(c, sid, q="bogus:1 cors")
    assert d["query"]["errors"] == [
        {"term": "bogus:1", "reason": "unknown field 'bogus' for the console"}
    ]
    assert d["query"]["terms"] == ["cors"]


def test_entries_page_with_cursor(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, _ = syn
    first = get(c, sid, group="none", limit=4)
    assert len(first["items"]) == 4 and first["next_cursor"]
    times = [e["wall_time"] for e in first["items"]]
    assert times == sorted(times)
    rest = get(c, sid, group="none", limit=100, cursor=first["next_cursor"])
    assert len(rest["items"]) == 7 and rest["next_cursor"] is None
    exc = next(e for e in rest["items"] if e["kind"] == "exception")
    assert exc["stack"][0]["url"] == "https://medal.tv/app.js"
    assert exc["target"]["type"] == "page" and exc["target"]["ad_context"] is False


def test_console_needs_token_and_session(syn: tuple[TestClient, int, dict]) -> None:
    c, sid, _ = syn
    assert c.get(f"/api/sessions/{sid}/console").status_code == 401
    assert c.get("/api/sessions/999/console", headers=H).status_code == 404
    assert c.get("/api/sessions/latest/console", headers=H).json()["session_id"] == sid


# -- the redacted recording --------------------------------------------------------------------


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_fixture_console(tmp_path: Path, dist: Path) -> None:
    db = tmp_path / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db, label="startup"))
    store = Store(db)
    analyse_session(store, session_id)
    stored = store.db.execute("SELECT COUNT(*) FROM console").fetchone()[0]
    linked = store.db.execute(
        "SELECT COUNT(*) FROM console WHERE network_request_id IS NOT NULL"
    ).fetchone()[0]
    store.close()
    assert stored > 0 and linked > 0
    c = TestClient(create_app(db, TOKEN, ui_dist=dist))
    d = get(c, session_id)
    assert d["total"] == stored
    assert sum(d["counts"].values()) == stored
    assert sum(g["count"] for g in d["groups"]) == stored
    entries = get(c, session_id, group="none", limit=1000)
    assert len(entries["items"]) == stored
    with_id = [e for e in entries["items"] if e["network_request_id"]]
    assert len(with_id) == linked
    # Every network-id line that has a stored request resolves to a row of this session.
    for e in with_id:
        if e["request"] is not None:
            assert e["link"] == "network_request_id"
            r = c.get(f"/api/requests/{e['request']['row']}", headers=H)
            assert r.status_code == 200
