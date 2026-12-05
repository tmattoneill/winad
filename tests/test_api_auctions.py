"""Auctions API (U4): list, filters, sort, paging, detail."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_auctions import A1, A2, build_auction_store

from winad.api.app import create_app

TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    root = tmp_path_factory.mktemp("api-auctions")
    build_auction_store(root / "winad.db")
    dist = root / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return TestClient(create_app(root / "winad.db", TOKEN, ui_dist=dist))


def ids(r) -> list[str]:  # noqa: ANN001
    return [i["id"] for i in r.json()["items"]]


def test_list_needs_the_token(client: TestClient) -> None:
    assert client.get("/api/sessions/latest/auctions").status_code == 401


def test_list_newest_first_with_counts(client: TestClient) -> None:
    r = client.get("/api/sessions/latest/auctions", headers=H)
    assert r.status_code == 200
    body = r.json()
    assert ids(r) == [A2, A1]
    assert body["total"] == 2 and body["next_cursor"] is None
    assert body["counts"] == {"auctions": 2, "hook": 2, "inferred": 0, "wins": 1}
    row = body["items"][1]
    assert row["asked"] == 8 and row["bids"] == 3 and row["result"] == "viewable"
    assert row["top_bid"]["cpm"] == 1.84 and row["winner"]["bidder"] == "pubmatic"
    assert row["ad_units"][0]["gpt_path"] == "/123/sidebar"
    assert row["confidence"] == "hook" and row["duration_ms"] == 1505.0


def test_sort_and_paging(client: TestClient) -> None:
    assert ids(client.get("/api/sessions/latest/auctions?sort=time", headers=H)) == [A1, A2]
    assert ids(client.get("/api/sessions/latest/auctions?sort=-top", headers=H)) == [A1, A2]
    # No top bid sorts last either way.
    assert ids(client.get("/api/sessions/latest/auctions?sort=top", headers=H)) == [A1, A2]
    first = client.get("/api/sessions/latest/auctions?limit=1", headers=H).json()
    assert [i["id"] for i in first["items"]] == [A2] and first["next_cursor"]
    second = client.get(
        f"/api/sessions/latest/auctions?limit=1&cursor={first['next_cursor']}", headers=H
    ).json()
    assert [i["id"] for i in second["items"]] == [A1] and second["next_cursor"] is None
    bad = client.get("/api/sessions/latest/auctions?sort=nope", headers=H)
    assert bad.status_code == 400


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("is:won", [A1]),
        ("-is:won", [A2]),
        ("is:timeout", [A1]),
        ("is:late", [A1]),
        ("is:viewable", [A1]),
        ("is:gam", [A2, A1]),
        ("is:inferred", []),
        ("bidder:pubmatic", [A1]),
        ("bidder:ix", [A2, A1]),
        ("bidder:onetag,rubicon", [A1]),
        ("unit:sidebar", [A2, A1]),
        ("unit:div-1 is:won", [A1]),
        ("cpm>1.5", [A1]),
        ("cpm<1", []),
        ("a2a2", [A2]),
    ],
)
def test_filters(client: TestClient, q: str, expected: list[str]) -> None:
    r = client.get("/api/sessions/latest/auctions", params={"q": q}, headers=H)
    assert r.status_code == 200
    assert ids(r) == expected
    assert r.json()["query"]["errors"] == []


def test_bad_terms_are_reported(client: TestClient) -> None:
    r = client.get("/api/sessions/latest/auctions", params={"q": "host:x is:nope cpm:1 cpm>a"},
                   headers=H)  # fmt: skip
    errors = {e["term"]: e["reason"] for e in r.json()["query"]["errors"]}
    assert set(errors) == {"host:x", "is:nope", "cpm:1", "cpm>a"}
    assert ids(r) == [A2, A1]  # bad terms are left out, not applied


def test_detail(client: TestClient) -> None:
    r = client.get(f"/api/sessions/latest/auctions/{A1}", headers=H)
    assert r.status_code == 200
    body = r.json()
    a = body["auction"]
    assert a["id"] == A1 and body["previous"] is None
    assert a["timeout_ms"] == 1500
    assert a["bidders"][0]["code"] == "pubmatic" and a["bidders"][0]["requests"][0]["row"] > 0
    assert a["pbs"][0]["seats"][0]["seat"] == "ttd_s2s"
    assert a["ad_units"][0]["gam"]["join"] == "hb_adid"
    later = client.get(f"/api/sessions/latest/auctions/{A2}", headers=H).json()
    assert later["previous"]["id"] == A1


def test_detail_unknown_auction_and_session(client: TestClient) -> None:
    assert client.get("/api/sessions/latest/auctions/nope", headers=H).status_code == 404
    assert client.get("/api/sessions/99/auctions", headers=H).status_code == 404


def test_cache_follows_new_rows(tmp_path: Path) -> None:
    from winad.storage.db import Store

    db = tmp_path / "winad.db"
    build_auction_store(db)
    dist = tmp_path / "dist"
    dist.mkdir()
    c = TestClient(create_app(db, TOKEN, ui_dist=dist))
    assert c.get("/api/sessions/latest/auctions", headers=H).json()["total"] == 2
    store = Store(db)  # a live capture adds an auction
    store.db.execute(
        "INSERT INTO ad_events (run_id, library, type, auction_id, payload, wall_time)"
        " VALUES (1, 'prebid', 'auctionInit', 'a3', '{\"data\": {\"auctionId\": \"a3\"}}', 2000)"
    )
    store.db.commit()
    store.close()
    body = c.get("/api/sessions/latest/auctions", headers=H).json()
    assert body["total"] == 3 and body["items"][0]["id"] == "a3"
    assert body["items"][0]["result"] == "open"
