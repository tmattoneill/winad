"""API fixes from the 2026-12-05 code review (P3): a cookie per port, a bad run id, the
creatives cache that follows analysis, and the live summary's auction count."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient
from test_api_p2 import raw, synthetic_db

from winad.api.app import create_app
from winad.api.freshness import clear_app_caches
from winad.api.routes import sessions
from winad.capture.records import RequestRecord
from winad.storage.db import Item, Store

TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("p3dist")
    (d / "index.html").write_text("<!doctype html><title>WinAd</title>", encoding="utf-8")
    return d


# -- the cookie name carries the port the browser used ---------------------------------------


def _client(app: Any, port: int | None = None) -> TestClient:
    """A client that reaches the app the way a browser on 127.0.0.1 does."""
    base = "http://testserver" if port is None else f"http://127.0.0.1:{port}"
    return TestClient(app, base_url=base)


def _bootstrap(client: TestClient, token: str) -> tuple[str, str]:
    """(cookie name, value) the server sets for its token link."""
    response = client.get(f"/?token={token}", follow_redirects=False)
    name, _, rest = response.headers["set-cookie"].partition("=")
    return name, rest.split(";", 1)[0]


def test_two_servers_do_not_log_each_other_out(tmp_path: Path, dist: Path) -> None:
    """Cookies ignore the port, so a browser holds one jar for every `winad ui` on 127.0.0.1."""
    db, _ = synthetic_db(tmp_path)
    first = _client(create_app(db, "token-a", ui_dist=dist), 8765)
    second = _client(create_app(db, "token-b", ui_dist=dist), 8766)
    name_a, value_a = _bootstrap(first, "token-a")
    name_b, value_b = _bootstrap(second, "token-b")
    assert name_a != name_b
    assert name_a.endswith("8765") and name_b.endswith("8766")
    # a valid cookie name: letters, digits and underscore only
    assert all(c.isalnum() or c == "_" for c in name_a + name_b)
    jar = {"cookie": f"{name_a}={value_a}; {name_b}={value_b}"}
    assert first.get("/api/sessions", headers=jar).status_code == 200
    assert second.get("/api/sessions", headers=jar).status_code == 200
    # the other server's cookie alone does not open this one
    assert first.get("/api/sessions", headers={"cookie": f"{name_b}={value_b}"}).status_code == 401
    assert second.get("/api/sessions", headers={"cookie": f"{name_a}={value_a}"}).status_code == 401


def test_a_host_without_a_port_keeps_the_plain_cookie_name(tmp_path: Path, dist: Path) -> None:
    db, _ = synthetic_db(tmp_path)
    name, _ = _bootstrap(_client(create_app(db, TOKEN, ui_dist=dist)), TOKEN)
    assert name == "winad_token"


def _cookie_set_for(tmp_path: Path, dist: Path, host: str) -> str:
    db, _ = synthetic_db(tmp_path)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    response = client.get(f"/?token={TOKEN}", headers={"host": host}, follow_redirects=False)
    return response.headers["set-cookie"]


@pytest.mark.parametrize("host", ["localhost:8765", "[::1]:8765", "10.0.0.5:8765"])
def test_cookie_name_follows_the_port_of_the_host_header(
    tmp_path: Path, dist: Path, host: str
) -> None:
    assert _cookie_set_for(tmp_path, dist, host).startswith("winad_token_8765=")


@pytest.mark.parametrize("host", ["x:99999999", "x:80a", "x:8 0", "[::1]", "x"])
def test_an_odd_host_header_never_makes_an_odd_cookie_name(
    tmp_path: Path, dist: Path, host: str
) -> None:
    assert _cookie_set_for(tmp_path, dist, host).startswith("winad_token=")


# -- run ids are ASCII digits ----------------------------------------------------------------


@pytest.mark.parametrize("bad", ["²", "1²", "x", "-1", "1.5", "٣"])
def test_run_must_be_ascii_digits(tmp_path: Path, dist: Path, bad: str) -> None:
    db, [sid] = synthetic_db(tmp_path)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    r = client.get(f"/api/sessions/{sid}/requests", params={"run": bad}, headers=H)
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "bad_request"


@pytest.mark.parametrize("bad", ["²", "٣"])
def test_console_run_must_be_ascii_digits(tmp_path: Path, dist: Path, bad: str) -> None:
    db, [sid] = synthetic_db(tmp_path)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    r = client.get(f"/api/sessions/{sid}/console", params={"run": bad}, headers=H)
    assert r.status_code == 400, r.text


def test_a_real_run_id_still_filters(tmp_path: Path, dist: Path) -> None:
    db, [sid] = synthetic_db(tmp_path)
    con = raw(db)
    run = con.execute("SELECT id FROM runs WHERE session_id = ?", (sid,)).fetchone()[0]
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))
    everything = client.get(f"/api/sessions/{sid}/requests", headers=H).json()["total"]
    r = client.get(f"/api/sessions/{sid}/requests", params={"run": str(run)}, headers=H)
    assert r.status_code == 200 and r.json()["total"] == everything
    none = client.get(f"/api/sessions/{sid}/requests", params={"run": "999999"}, headers=H)
    assert none.json()["total"] == 0


# -- the creatives cache follows analysis ----------------------------------------------------

PNG = (
    bytes.fromhex("89504e470d0a1a0a0000000d49484452")
    + (300).to_bytes(4, "big")
    + (250).to_bytes(4, "big")
    + bytes([8, 6, 0, 0, 0, 0, 0, 0, 0])
    + b"IEND"
)


def _image_session(tmp_path: Path) -> tuple[Path, int]:
    import hashlib

    from winad.capture.records import BodyRecord

    path = tmp_path / "creatives.db"
    store = Store(path)
    sid = store.begin_session("test", "creatives")
    run = store.begin_run(sid)
    record = RequestRecord(request_id="i1", seq=0, hop=0, session_id="s")
    record.url, record.method, record.status, record.wall_time = (
        "https://s0.2mdn.net/simgad/111",
        "GET",
        200,
        10.0,
    )
    record.vendor, record.category = "Old name", "ad_server"
    sha = hashlib.sha256(PNG).hexdigest()
    record.bodies = [
        BodyRecord("response", "image/png", len(PNG), sha, PNG, base64=True, to_blob=True)
    ]
    store.write_batch([Item("request", run, record)])
    store.end_session(sid, "test")
    store.close()
    return path, sid


def test_creatives_are_rebuilt_after_analysis_rewrites_a_vendor(tmp_path: Path, dist: Path) -> None:
    db, sid = _image_session(tmp_path)
    client = TestClient(create_app(db, TOKEN, ui_dist=dist))

    def vendors() -> list[Any]:
        items = client.get(f"/api/sessions/{sid}/creatives", headers=H).json()["items"]
        return [i["vendor"] for i in items]

    assert vendors() == ["Old name"]
    con = raw(db)  # `winad analyse` after a rules edit: values change, no id moves
    con.execute("UPDATE requests SET vendor = 'New name'")
    con.commit()
    assert vendors() == ["New name"]


def test_clearing_the_caches_drops_the_built_creatives(tmp_path: Path, dist: Path) -> None:
    db, sid = _image_session(tmp_path)
    app = create_app(db, TOKEN, ui_dist=dist)
    client = TestClient(app)
    assert client.get(f"/api/sessions/{sid}/creatives", headers=H).status_code == 200
    assert app.state.creatives_built is not None
    clear_app_caches(app)
    assert app.state.creatives_built is None
    assert client.get(f"/api/sessions/{sid}/creatives", headers=H).status_code == 200


# -- the live summary counts auctions only when the session changed --------------------------


@pytest.fixture
def live_summary(tmp_path: Path, dist: Path, monkeypatch: pytest.MonkeyPatch):
    db, [sid] = synthetic_db(tmp_path)
    con = raw(db)
    con.execute("UPDATE sessions SET ended_at = NULL WHERE id = ?", (sid,))
    con.commit()
    run = con.execute("SELECT id FROM runs WHERE session_id = ?", (sid,)).fetchone()[0]
    app = create_app(db, TOKEN, ui_dist=dist)
    client = TestClient(app)
    clear_app_caches(app)
    counted: list[int] = []
    real = sessions.count_auctions

    def counting(*args: Any) -> dict[str, int]:
        counted.append(1)
        return real(*args)

    monkeypatch.setattr(sessions, "count_auctions", counting)

    def get() -> dict[str, Any]:
        r = client.get(f"/api/sessions/{sid}/summary", headers=H)
        assert r.status_code == 200, r.text
        return r.json()

    return get, con, run, app, counted


def test_a_quiet_live_session_is_counted_once(live_summary) -> None:
    get, _, _, _, counted = live_summary
    first = get()
    assert first["session"]["live"] is True
    assert get() == first and get() == first
    assert len(counted) == 1


def test_a_new_request_or_hook_event_is_counted_again(live_summary) -> None:
    get, con, run, _, counted = live_summary
    get()
    con.execute(
        "INSERT INTO requests (run_id, request_id, seq, hop, kind, url, wall_time)"
        " VALUES (?, 'new', 0, 0, 'http', 'https://x.example/', 1.0)",
        (run,),
    )
    con.commit()
    get()
    assert len(counted) == 2
    con.execute(
        "INSERT INTO ad_events (run_id, library, type, bidder, wall_time)"
        " VALUES (?, 'prebid', 'bidResponse', 'x', 1.0)",
        (run,),
    )
    con.commit()
    get()
    assert len(counted) == 3
    get()
    assert len(counted) == 3


def test_new_rules_make_a_live_session_count_again(live_summary) -> None:
    get, _, _, app, counted = live_summary
    get()
    clear_app_caches(app)
    get()
    assert len(counted) == 2
