"""The UI server core (U0): auth, sessions, summary, requests, request detail, blobs, SPA."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from winad.analysis.run import analyse_session
from winad.api.app import create_app
from winad.api.store import decode_cursor, encode_cursor
from winad.capture.offline import replay_recording
from winad.storage.db import Store

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}

pytestmark = pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")


@pytest.fixture(scope="module")
def store_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("api") / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db, label="startup"))
    store = Store(db)
    analyse_session(store, session_id)
    store.close()
    return db


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("dist")
    (d / "index.html").write_text("<!doctype html><title>WinAd</title>", encoding="utf-8")
    (d / "assets").mkdir()
    (d / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def client(store_path: Path, dist: Path) -> TestClient:
    return TestClient(create_app(store_path, TOKEN, ui_dist=dist))


def raw(store_path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(store_path)
    db.row_factory = sqlite3.Row
    return db


# -- auth --------------------------------------------------------------------------------


def test_api_needs_the_token(client: TestClient) -> None:
    r = client.get("/api/sessions")
    assert r.status_code == 401
    assert r.json()["error"] == "unauthorized"
    assert client.get("/api/sessions", headers={"X-WinAd-Token": "wrong"}).status_code == 401
    assert client.get("/api/sessions", headers=H).status_code == 200


def test_token_link_sets_cookie_and_redirects(store_path: Path, dist: Path) -> None:
    c = TestClient(create_app(store_path, TOKEN, ui_dist=dist))
    r = c.get(f"/?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    cookie = r.headers["set-cookie"].lower()
    assert "winad_token=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert c.get("/api/sessions").status_code == 200  # cookie jar now carries it


def test_wrong_token_link_sets_no_cookie(store_path: Path, dist: Path) -> None:
    c = TestClient(create_app(store_path, TOKEN, ui_dist=dist))
    r = c.get("/?token=nope", follow_redirects=False)
    assert r.status_code == 303
    assert "set-cookie" not in r.headers
    assert c.get("/api/sessions").status_code == 401


def test_static_needs_no_token_and_has_a_strict_csp(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "<title>WinAd</title>" in r.text
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-src 'none'" in csp
    # ad videos play from their CDN on a click; nothing else remote is allowed
    assert [d.strip() for d in csp.split(";") if "https:" in d] == ["media-src 'self' https:"]
    assert client.get("/assets/app.js").text == "console.log(1)"


def test_spa_fallback_and_missing_assets(client: TestClient) -> None:
    assert "<title>WinAd</title>" in client.get("/s/1/brief").text
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/../pyproject.toml").status_code in (200, 404)
    assert "[project]" not in client.get("/..%2F..%2Fpyproject.toml").text


def test_unbuilt_ui_says_how_to_build(store_path: Path, tmp_path: Path) -> None:
    c = TestClient(create_app(store_path, TOKEN, ui_dist=tmp_path / "nope"))
    r = c.get("/")
    assert r.status_code == 503
    assert "npm run build" in r.text


def test_unknown_api_route_is_json_404(client: TestClient) -> None:
    r = client.get("/api/nope", headers=H)
    assert r.status_code == 404
    assert r.json()["error"] == "not_found"


def test_missing_database_is_503(tmp_path: Path, dist: Path) -> None:
    c = TestClient(create_app(tmp_path / "none.db", TOKEN, ui_dist=dist))
    r = c.get("/api/sessions", headers=H)
    assert r.status_code == 503
    assert r.json()["error"] == "no_database"


def test_old_schema_is_409(tmp_path: Path, dist: Path) -> None:
    db = tmp_path / "v1.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY)")
    con.execute("PRAGMA user_version=1")
    con.commit()
    con.close()
    r = TestClient(create_app(db, TOKEN, ui_dist=dist)).get("/api/sessions", headers=H)
    assert r.status_code == 409
    assert "winad sessions" in r.json()["message"]


# -- sessions ----------------------------------------------------------------------------


def test_sessions_list(client: TestClient) -> None:
    items = client.get("/api/sessions", headers=H).json()["items"]
    assert len(items) == 1
    s = items[0]
    assert s["label"] == "startup"
    assert s["requests"] > 0 and s["runs"] == 1
    assert s["live"] is False
    assert isinstance(s["prebid_versions"], list)
    assert s["minutes"] is not None
    assert s["app"] == "replay"  # no such profile: falls back to the name
    assert "browser" in s  # replays record none
    # Medal's ad page loads in its own top-level target: the only site "visited".
    assert s["sites"] == ["medal.tv"]


def test_summary(client: TestClient, store_path: Path) -> None:
    r = client.get("/api/sessions/latest/summary", headers=H)
    assert r.status_code == 200
    s = r.json()
    db = raw(store_path)
    total = db.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
    ad = db.execute("SELECT COUNT(*) FROM requests WHERE category IS NOT NULL").fetchone()[0]
    # The Auctions screen's count: the fixture has no hooks, so every auction is inferred.
    listed = client.get("/api/sessions/latest/auctions", headers=H).json()["counts"]
    assert s["requests"] == total
    assert s["ad_requests"] == ad
    assert s["ad_share"] == round(100 * ad / total, 1)
    assert s["auctions"] == listed["auctions"] > 0
    assert (s["auctions_hook"], s["auctions_inferred"]) == (0, listed["inferred"])
    assert s["session"]["id"] == 1 and len(s["session"]["runs"]) == 1
    assert s["duration_s"] > 0
    assert [v["host"] for v in s["sites"]] == ["medal.tv"]
    assert s["sites"][0]["visits"] >= 1 and s["sites"][0]["first_url"].startswith(
        "https://medal.tv/"
    )
    ov = s["observed_value"]
    assert "Not revenue" in ov["note"]
    for v in ov["values"]:
        assert v["currency"] and v["value"] >= 0
    assert client.get("/api/sessions/1/summary", headers=H).json() == s


def test_summary_unknown_session(client: TestClient) -> None:
    assert client.get("/api/sessions/99/summary", headers=H).status_code == 404
    assert client.get("/api/sessions/abc/summary", headers=H).status_code == 400


# -- requests ----------------------------------------------------------------------------


def test_requests_list_pages(client: TestClient, store_path: Path) -> None:
    total = raw(store_path).execute("SELECT COUNT(*) FROM requests").fetchone()[0]
    r = client.get("/api/sessions/1/requests", params={"limit": 10}, headers=H).json()
    assert r["total"] == total
    assert len(r["items"]) == min(10, total)
    first = r["items"][0]
    for key in ("id", "method", "url", "host", "path", "status", "vendor", "category", "failed"):
        assert key in first
    seen = [i["id"] for i in r["items"]]
    cursor = r["next_cursor"]
    while cursor:
        page = client.get(
            "/api/sessions/1/requests", params={"limit": 50, "cursor": cursor}, headers=H
        ).json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
    assert len(seen) == total == len(set(seen))
    times = [i["wall_time"] for i in r["items"]]
    assert times == sorted(times)


def test_requests_filter_and_sort(client: TestClient, store_path: Path) -> None:
    db = raw(store_path)
    ssp = db.execute("SELECT COUNT(*) FROM requests WHERE category = 'ssp'").fetchone()[0]
    r = client.get(
        "/api/sessions/1/requests", params={"q": "cat:ssp", "sort": "-ms"}, headers=H
    ).json()
    assert r["total"] == ssp
    assert all(i["category"] == "ssp" for i in r["items"])
    durations = [i["duration_ms"] for i in r["items"] if i["duration_ms"] is not None]
    assert durations == sorted(durations, reverse=True)
    assert r["query"]["terms"] == ["cat:ssp"]


def test_requests_reports_unknown_terms(client: TestClient) -> None:
    r = client.get("/api/sessions/1/requests", params={"q": "cpm>1 is:adctx"}, headers=H).json()
    assert r["query"]["errors"] == [{"term": "cpm>1", "reason": "unknown field 'cpm'"}]
    assert r["query"]["terms"] == ["is:adctx"]
    assert all(i["ad_context"] for i in r["items"])


def test_requests_bad_params(client: TestClient) -> None:
    for params in ({"sort": "nope"}, {"cursor": "!!"}, {"limit": "x"}, {"run": "x"}):
        assert client.get("/api/sessions/1/requests", params=params, headers=H).status_code == 400


def test_cursor_round_trip() -> None:
    assert decode_cursor(encode_cursor(250)) == 250
    assert decode_cursor(None) == 0


# -- request detail ----------------------------------------------------------------------


def test_request_detail(client: TestClient, store_path: Path) -> None:
    db = raw(store_path)
    row = db.execute(
        """SELECT q.id FROM requests q JOIN bodies b ON b.request_row = q.id
           JOIN parsed p ON p.request_row = q.id
           WHERE b.direction = 'request' AND b.data IS NOT NULL LIMIT 1"""
    ).fetchone()
    assert row is not None, "fixture should have a parsed bid request with a body"
    d = client.get(f"/api/requests/{row['id']}", headers=H).json()
    assert d["request"]["id"] == row["id"]
    assert d["request"]["session_id"] == 1
    assert "path" in d["request"] and isinstance(d["request"]["failed"], bool)
    assert d["headers"]["request"].get("main") or d["headers"]["request"].get("raw")
    body = d["bodies"]["request"]
    assert body["encoding"] == "text"
    assert body["text"].startswith("{")
    assert d["parsed"] and {"parser", "version", "data"} <= set(d["parsed"][0])
    assert isinstance(d["console"], list) and isinstance(d["redirects"], list)


def test_request_detail_redirect_chain(client: TestClient, store_path: Path) -> None:
    row = raw(store_path).execute("SELECT id, hop FROM requests WHERE hop > 0 LIMIT 1").fetchone()
    if row is None:
        pytest.skip("no redirects in the fixture")
    chain = client.get(f"/api/requests/{row['id']}", headers=H).json()["redirects"]
    assert len(chain) >= 2
    assert chain[0]["hop"] == 0
    assert row["id"] in [h["id"] for h in chain]


def test_request_detail_console_link(client: TestClient, store_path: Path) -> None:
    row = (
        raw(store_path)
        .execute(
            """SELECT q.id FROM requests q JOIN console c
           ON c.run_id = q.run_id AND c.network_request_id = q.request_id LIMIT 1"""
        )
        .fetchone()
    )
    if row is None:
        pytest.skip("no console lines linked to requests in the fixture")
    assert client.get(f"/api/requests/{row['id']}", headers=H).json()["console"]


def test_request_detail_missing(client: TestClient) -> None:
    assert client.get("/api/requests/999999", headers=H).status_code == 404
    assert client.get("/api/requests/abc", headers=H).status_code == 400


# -- bodies and blobs (synthetic store: the redacted fixture keeps no response bodies) ----

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000000000200010be7020000000049454e44ae426082"
)


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory: pytest.TempPathFactory, dist: Path) -> tuple[TestClient, dict]:
    import hashlib

    from winad.capture.records import BodyRecord, RequestRecord
    from winad.storage.db import Item

    db = tmp_path_factory.mktemp("syn") / "winad.db"
    store = Store(db)
    sid = store.begin_session("test", "synthetic")
    run = store.begin_run(sid)
    html = b"<html><script>alert(1)</script><img src=https://x.example/p.gif></html>"
    png_sha = hashlib.sha256(PNG).hexdigest()
    txt_sha = hashlib.sha256(b"<svg onload=alert(1)>").hexdigest()

    def req(rid: str, url: str, bodies: list[BodyRecord]) -> RequestRecord:
        r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="s")
        r.url, r.method, r.status, r.wall_time = url, "GET", 200, 1.0
        r.bodies = bodies
        return r

    store.write_batch(
        [
            Item("request", run, req("1", "https://a.example/ad.html", [
                BodyRecord("response", "text/html", len(html), None, html),
            ])),
            Item("request", run, req("2", "https://a.example/c.png", [
                BodyRecord("response", "image/png", len(PNG), png_sha, PNG, base64=True, to_blob=True),
            ])),
            Item("request", run, req("3", "https://a.example/x.svg", [
                BodyRecord("response", "image/svg+xml", 21, txt_sha, b"<svg onload=alert(1)>", to_blob=True),
            ])),
        ]
    )  # fmt: skip
    rows = {r["url"]: r["id"] for r in store.db.execute("SELECT id, url FROM requests")}
    store.close()
    ids = {"html": rows["https://a.example/ad.html"], "png": rows["https://a.example/c.png"],
           "png_sha": png_sha, "svg_sha": txt_sha}  # fmt: skip
    return TestClient(create_app(db, TOKEN, ui_dist=dist)), ids


def test_html_body_is_returned_as_text(synthetic: tuple[TestClient, dict]) -> None:
    c, ids = synthetic
    body = c.get(f"/api/requests/{ids['html']}", headers=H).json()["bodies"]["response"]
    assert body["encoding"] == "text"
    assert body["text"].startswith("<html><script>")
    assert body["is_image"] is False


def test_binary_body_is_base64(synthetic: tuple[TestClient, dict]) -> None:
    import base64

    c, ids = synthetic
    body = c.get(f"/api/requests/{ids['png']}", headers=H).json()["bodies"]["response"]
    assert body["encoding"] == "base64"
    assert base64.b64decode(body["base64"]) == PNG
    assert body["is_image"] and body["blob_sha256"] == ids["png_sha"]


def test_blob(synthetic: tuple[TestClient, dict]) -> None:
    c, ids = synthetic
    r = c.get(f"/api/blobs/{ids['png_sha']}", headers=H)
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert "sandbox" in r.headers["content-security-policy"]


def test_svg_blob_is_a_sandboxed_image_for_img(synthetic: tuple[TestClient, dict]) -> None:
    c, ids = synthetic
    r = c.get(f"/api/blobs/{ids['svg_sha']}", headers={**H, "Sec-Fetch-Dest": "image"})
    assert r.status_code == 200
    assert r.content == b"<svg onload=alert(1)>"
    assert r.headers["content-type"] == "image/svg+xml"
    assert r.headers["content-disposition"] == f'inline; filename="{ids["svg_sha"]}.svg"'
    assert r.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
    )
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "private, max-age=86400, immutable"
    assert r.headers["vary"] == "Sec-Fetch-Dest"
    assert "x-winad-mime" not in r.headers


@pytest.mark.parametrize("dest", ["document", "iframe", "embed", "object", "empty"])
def test_svg_blob_is_an_inert_download_otherwise(
    synthetic: tuple[TestClient, dict], dest: str
) -> None:
    c, ids = synthetic
    r = c.get(f"/api/blobs/{ids['svg_sha']}", headers={**H, "Sec-Fetch-Dest": dest})
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-winad-mime"] == "image/svg+xml"
    assert "sandbox" in r.headers["content-security-policy"]
    assert r.headers["vary"] == "Sec-Fetch-Dest"


def test_svg_blob_needs_the_token(synthetic: tuple[TestClient, dict]) -> None:
    c, ids = synthetic
    r = c.get(f"/api/blobs/{ids['svg_sha']}", headers={"Sec-Fetch-Dest": "image"})
    assert r.status_code == 401


def test_blob_errors(client: TestClient) -> None:
    assert client.get("/api/blobs/xyz", headers=H).status_code == 400
    assert client.get(f"/api/blobs/{'0' * 64}", headers=H).status_code == 404
    assert client.get(f"/api/blobs/{'0' * 64}").status_code == 401


def test_placeholder_route_modules_are_mounted() -> None:
    from winad.api import app as app_module

    names = [m.__name__.rsplit(".", 1)[-1] for m in app_module.ROUTE_MODULES]
    assert names == [
        "sessions", "requests", "findings", "live", "capture", "console", "creatives", "auctions",
        "admin",
    ]  # fmt: skip


def test_observed_value_counts_rendered_wins_only(tmp_path: Path, dist: Path) -> None:
    import json

    db = tmp_path / "winad.db"
    store = Store(db)
    sid = store.begin_session("test", None)
    run = store.begin_run(sid)

    def event(type_: str, data: dict, cpm: float | None = None, cur: str | None = None) -> None:
        store.db.execute(
            "INSERT INTO ad_events (run_id, library, type, auction_id, cpm, currency, payload,"
            " wall_time) VALUES (?, 'prebid', ?, 'a1', ?, ?, ?, 1.0)",
            (run, type_, cpm, cur, json.dumps({"instance": "pbjs", "data": data})),
        )

    event("auctionInit", {"auctionId": "a1"})
    event("bidResponse", {"adId": "x"}, 2.0, "USD")
    event("bidWon", {"adId": "x"}, 2.0, "USD")  # rendered (id on data.bid)
    event("adRenderSucceeded", {"adId": None, "bid": {"adId": "x"}})
    event("bidWon", {"adId": "y"}, 4.0, "USD")  # rendered (id on data)
    event("adRenderSucceeded", {"adId": "y"})
    event("bidWon", {"adId": "z"}, 9.0, "USD")  # never rendered: not counted
    event("bidWon", {"adId": "e"}, 1.0, "EUR")  # other currency, kept apart
    event("adRenderSucceeded", {"adId": "e"})
    store.end_session(sid, "test", ended_at=store.db.execute(
        "SELECT started_at FROM sessions WHERE id = ?", (sid,)).fetchone()[0] + 1800)  # fmt: skip
    store.close()

    s = (
        TestClient(create_app(db, TOKEN, ui_dist=dist))
        .get(f"/api/sessions/{sid}/summary", headers=H)
        .json()
    )
    assert (s["auctions"], s["bids"], s["wins"], s["rendered"]) == (1, 1, 4, 3)
    assert (s["auctions_hook"], s["auctions_inferred"]) == (1, 0)
    ov = s["observed_value"]
    assert ov["rendered_wins"] == 3
    usd, eur = ov["values"]
    assert usd == {"currency": "USD", "value": 0.006, "wins": 2, "ecpm": 3.0, "per_hour": 0.012}
    assert eur["currency"] == "EUR" and eur["value"] == 0.001
