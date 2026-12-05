"""Creatives API (U3): images joined to bids, markup as text, grouping, detail."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from winad.analysis.run import analyse_session
from winad.api.app import create_app
from winad.capture.records import BodyRecord, RequestRecord
from winad.storage.db import Item, Store

TOKEN = "test-token"
H = {"X-WinAd-Token": TOKEN}


def png(width: int, height: int, salt: int = 0) -> bytes:
    """A PNG header with the given size (enough for image_size); salt makes the hash unique."""
    return (
        bytes.fromhex("89504e470d0a1a0a0000000d49484452")
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + bytes([8, 6, 0, 0, 0, salt, 0, 0, 0])
        + b"IEND"
    )


IMG_DIRECT = png(300, 250, 1)  # its URL is in the markup
IMG_FRAMED = png(300, 250, 2)  # drawn by a script whose URL is in the markup
IMG_LONE = png(160, 600, 3)  # no join
ICON = png(16, 16, 4)
MARKUP = (
    '<div><a href="https://adclick.g.doubleclick.net/pcs/click?x=1"><img '
    'src="https://s0.2mdn.net/simgad/111?cb=9" width="300" height="250"></a>'
    '<script src="https://cdn.flashtalking.com/tag/ad.js"></script>'
    '<img src="https://insight.adsrvr.org/track/imp" onload="alert(\'x\')"></div>'
)
VAST = '<VAST version="4.0"><Ad><InLine><AdSystem>DSP</AdSystem></InLine></Ad></VAST>'


def _req(rid: str, url: str, t: float, frame: str, bodies: list[BodyRecord]) -> RequestRecord:
    r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="s")
    r.url, r.method, r.status, r.wall_time, r.frame_id = url, "GET", 200, t, frame
    r.bodies = bodies
    return r


def _blob(data: bytes) -> BodyRecord:
    sha = hashlib.sha256(data).hexdigest()
    return BodyRecord("response", "image/png", len(data), sha, data, base64=True, to_blob=True)


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("dist")
    (d / "index.html").write_text("<!doctype html><title>WinAd</title>", encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def syn(tmp_path_factory: pytest.TempPathFactory, dist: Path) -> tuple[TestClient, int, int]:
    path = tmp_path_factory.mktemp("creatives") / "winad.db"
    store = Store(path)
    empty = store.begin_session("test", "empty")
    store.end_session(empty, "test")
    sid = store.begin_session("test", "creatives")
    run = store.begin_run(sid)
    response = json.dumps(
        {
            "seatbid": [
                {
                    "seat": "pubmatic",
                    "bid": [
                        {"price": 1.5, "adm": MARKUP, "w": 300, "h": 250, "crid": "c-1", "impid": "bid-1",
                         "adomain": ["ticketmaster.com"]},
                        {"price": 0.8, "adm": VAST, "crid": "c-2", "adomain": ["chase.com"]},
                    ],
                }
            ]
        }
    ).encode()  # fmt: skip
    store.write_batch(
        [
            Item("request", run, _req("b1", "https://ssp.example/openrtb2/auction", 10.0, "main", [
                BodyRecord("response", "application/json", len(response), None, response),
            ])),
            Item("request", run, _req("i1", "https://s0.2mdn.net/simgad/111?cb=1", 11.0, "f1",
                                      [_blob(IMG_DIRECT)])),
            Item("request", run, _req("i1b", "https://s0.2mdn.net/simgad/111?cb=2", 41.0, "f1",
                                      [_blob(IMG_DIRECT)])),
            Item("request", run, _req("s2", "https://cdn.flashtalking.com/tag/ad.js", 11.5, "f2", [])),
            Item("request", run, _req("i2", "https://cdn.flashtalking.com/img/banner.png", 12.0,
                                      "f2", [_blob(IMG_FRAMED)])),
            Item("request", run, _req("i3", "https://cdn.other.example/house.png", 13.0, "f3",
                                      [_blob(IMG_LONE)])),
            Item("request", run, _req("i4", "https://cdn.other.example/adchoices.png", 13.0, "f3",
                                      [_blob(ICON)])),
        ]
    )  # fmt: skip
    db = store.db
    bid_row = db.execute("SELECT id FROM requests WHERE request_id = 'b1'").fetchone()[0]
    db.execute(
        "INSERT INTO parsed (request_row, parser, version, data) VALUES (?, 'bid_response', 1, ?)",
        (bid_row, json.dumps({"bids": [{"price": 1.5}, {"price": 0.8}]})),
    )
    for type_, cpm in (("bidResponse", 1.4), ("bidWon", 1.4)):
        db.execute(
            "INSERT INTO ad_events (run_id, library, type, bidder, cpm, currency, payload,"
            " wall_time) VALUES (?, 'prebid', ?, 'pubmatic', ?, 'USD', ?, 10.5)",
            (
                run,
                type_,
                cpm,
                json.dumps({"data": {"creativeId": "c-1", "adId": "a", "requestId": "bid-1"}}),
            ),
        )
    db.commit()
    store.end_session(sid, "test")
    store.close()
    return TestClient(create_app(path, TOKEN, ui_dist=dist)), sid, empty


def get(c: TestClient, sid: int, **params) -> dict:
    r = c.get(f"/api/sessions/{sid}/creatives", params=params, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def by_sha(items: list[dict], data: bytes) -> dict:
    sha = hashlib.sha256(data).hexdigest()
    return next(i for i in items if i["id"] == sha)


def test_counts_and_icons(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    d = get(c, sid)
    assert d["counts"] == {"image": 3, "video": 0, "html": 1, "vast": 1, "icons_hidden": 1}
    assert d["total"] == 5
    assert get(c, sid, all="1")["counts"]["image"] == 4
    assert get(c, sid, kind="image")["total"] == 3
    assert get(c, sid, kind="html,vast")["total"] == 2


def test_image_joined_by_its_url_in_markup(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    img = by_sha(get(c, sid)["items"], IMG_DIRECT)
    assert img["kind"] == "image" and img["size"] == "300x250" and img["mime_type"] == "image/png"
    assert img["served"] == 2 and len(img["request_rows"]) == 2
    assert img["join"] == "markup"
    assert img["bidder"] == "pubmatic" and img["bidder_vendor"] == "PubMatic"
    assert img["advertiser"] == "ticketmaster.com" and img["crid"] == "c-1"
    # The hook bidWon has the same creative id: its CPM wins over the parsed price. The win
    # itself is matched by bid id (requestId = impid).
    assert (img["price"], img["currency"], img["price_source"]) == (1.4, "USD", "hook")
    assert img["won"] == 1
    assert img["buyers"] == ["The Trade Desk"]  # adsrvr.org in the markup


def test_image_joined_through_its_frame(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    img = by_sha(get(c, sid)["items"], IMG_FRAMED)
    assert img["join"] == "frame" and img["advertiser"] == "ticketmaster.com"


def test_unjoined_image_is_not_guessed(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    img = by_sha(get(c, sid)["items"], IMG_LONE)
    assert img["join"] is None
    assert (img["bidder"], img["advertiser"], img["price"]) == (None, None, None)


def test_markup_items(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    items = get(c, sid)["items"]
    html = next(i for i in items if i["kind"] == "html")
    vast = next(i for i in items if i["kind"] == "vast")
    assert html["size"] == "300x250" and html["bytes"] == len(MARKUP)
    assert html["price_source"] == "hook" and html["advertiser"] == "ticketmaster.com"
    assert (vast["price"], vast["price_source"], vast["advertiser"]) == (
        0.8,
        "bid response",
        "chase.com",
    )
    assert "markup" not in html  # the list never carries markup text


def test_grouping(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    d = get(c, sid, group="advertiser")
    keys = [g["key"] for g in d["groups"]]
    assert keys == ["ticketmaster.com", "chase.com", "unknown advertiser"]
    assert d["groups"][0] == {"key": "ticketmaster.com", "count": 3, "served": 4, "unknown": False}
    assert [i["group"] for i in d["items"]][:3] == ["ticketmaster.com"] * 3
    assert d["items"][0]["served"] == 2  # most served first within a group
    sizes = {g["key"] for g in get(c, sid, group="size")["groups"]}
    assert {"300x250", "160x600", "unknown size"} <= sizes
    assert [g["key"] for g in get(c, sid, group="bidder")["groups"]][0] == "PubMatic"
    assert get(c, sid, group="none")["groups"] == []
    assert c.get(f"/api/sessions/{sid}/creatives?group=x", headers=H).status_code == 400
    assert c.get(f"/api/sessions/{sid}/creatives?kind=gif", headers=H).status_code == 400


def test_detail_returns_markup_as_text(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    sha = hashlib.sha256(IMG_DIRECT).hexdigest()
    r = c.get(f"/api/creatives/{sha}", params={"session": sid}, headers=H)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    d = r.json()
    assert d["item"]["id"] == sha
    assert d["markup"]["kind"] == "html" and d["markup"]["text"] == MARKUP
    assert len(d["requests"]) == 2 and d["requests"][0]["host"] == "s0.2mdn.net"
    assert [b["type"] for b in d["bids"]] == ["bidResponse", "bidWon"]
    html_id = d["item"]["markup_id"]
    m = c.get(f"/api/creatives/{html_id}", params={"session": sid}, headers=H).json()
    assert m["item"]["kind"] == "html"
    assert {i["id"] for i in m["images"]} == {sha, hashlib.sha256(IMG_FRAMED).hexdigest()}


def test_detail_errors(syn: tuple[TestClient, int, int]) -> None:
    c, sid, _ = syn
    assert c.get("/api/creatives/nothex", headers=H).status_code == 400
    r = c.get(f"/api/creatives/{'0' * 64}", params={"session": sid}, headers=H)
    assert r.status_code == 404
    assert c.get(f"/api/creatives/{'0' * 64}").status_code == 401


def test_empty_session(syn: tuple[TestClient, int, int]) -> None:
    c, _, empty = syn
    d = get(c, empty)
    assert d["total"] == 0 and d["items"] == [] and d["groups"] == []
    assert d["counts"] == {"image": 0, "video": 0, "html": 0, "vast": 0, "icons_hidden": 0}


def test_ix_client_bid_is_index_exchange_with_buyer_seat(tmp_path: Path, dist: Path) -> None:
    """Invented IX client bid: price in cents, numeric seat is IX's buyer seat, not a bidder."""
    path = tmp_path / "winad.db"
    store = Store(path)
    sid = store.begin_session("test", "ix")
    run = store.begin_run(sid)
    req = json.dumps({"imp": [{"id": "iv", "video": {"w": 640, "h": 480}}]}).encode()
    resp = json.dumps({"cur": "USD", "seatbid": [{"seat": "1234567", "bid": [
        {"impid": "iv", "price": 9, "mtype": 2, "crid": "900001", "adm": VAST}]}]}).encode()  # fmt: skip
    r = _req("x1", "https://htlb.casalemedia.com/openrtb/pbjs?s=1000001", 10.0, "main", [
        BodyRecord("request", None, len(req), None, req),
        BodyRecord("response", "application/json", len(resp), None, resp),
    ])  # fmt: skip
    r.method, r.post_data = "POST", req.decode()
    store.write_batch([Item("request", run, r)])
    analyse_session(store, sid)
    store.end_session(sid, "test")
    store.close()
    c = TestClient(create_app(path, TOKEN, ui_dist=dist))
    [item] = get(c, sid)["items"]
    assert (item["kind"], item["price"], item["currency"], item["size"]) == (
        "vast", 0.09, "USD", "640x480",
    )  # fmt: skip
    assert (item["bidder"], item["buyer_seat"], item["bidder_vendor"]) == (
        None, "1234567", "Index Exchange",
    )  # fmt: skip
    assert [g["key"] for g in get(c, sid, group="bidder")["groups"]] == ["Index Exchange"]


def test_won_is_matched_to_the_exact_bid(tmp_path: Path, dist: Path) -> None:
    """Invented session: a client win by bid id beside a losing bid with the same creative id,
    a Prebid Server win by (seat, ad unit, creative id), and a video win whose only markup is
    the VAST its Prebid cache URL returned."""
    path = tmp_path / "winad.db"
    store = Store(path)
    sid = store.begin_session("test", "wins")
    run = store.begin_run(sid)
    won_html, lost_html, pbs_html = "<div>won</div>", "<div>lost</div>", "<div>pbs</div>"
    client = json.dumps({"seatbid": [{"seat": "pubmatic", "bid": [
        {"impid": "b-1", "price": 1.0, "adm": won_html, "crid": "c-1", "w": 300, "h": 250},
        {"impid": "b-2", "price": 0.9, "adm": lost_html, "crid": "c-1", "w": 300, "h": 250},
    ]}]}).encode()  # fmt: skip
    pbs = json.dumps({"seatbid": [{"seat": "ix_s2s", "bid": [
        {"impid": "ad-1", "price": 0.5, "adm": pbs_html, "crid": "c-9", "w": 728, "h": 90},
    ]}]}).encode()  # fmt: skip
    cache_url = "https://pbs.example/cache?uuid=v1"
    cached = VAST.encode()
    store.write_batch(
        [
            Item("request", run, _req("c", "https://ssp.example/openrtb2/auction", 10.0, "main", [
                BodyRecord("response", "application/json", len(client), None, client)])),
            Item("request", run, _req("p", "https://pbs.example/openrtb2/auction", 11.0, "main", [
                BodyRecord("response", "application/json", len(pbs), None, pbs)])),
            Item("request", run, _req("v", cache_url, 13.0, "main", [
                BodyRecord("response", "text/xml", len(cached), None, cached)])),
        ]
    )  # fmt: skip
    db = store.db
    for rid in ("c", "p"):
        row = db.execute("SELECT id FROM requests WHERE request_id = ?", (rid,)).fetchone()[0]
        db.execute(
            "INSERT INTO parsed (request_row, parser, version, data)"
            " VALUES (?, 'bid_response', 1, '{\"bids\": [{\"price\": 1}]}')",
            (row,),
        )
    wins = [
        ("pubmatic", {"requestId": "b-1", "adId": "x1", "creativeId": "c-1", "adUnitCode": "u"}),
        ("ix_s2s", {"requestId": "r-9", "adId": "x2", "creativeId": "c-9", "adUnitCode": "ad-1",
                    "bidder": "ix_s2s", "source": "s2s"}),
        ("rubicon", {"requestId": "r-7", "adId": "x3", "creativeId": "v-1", "adUnitCode": "ad-2",
                     "bidder": "rubicon", "cpm": 2.5, "currency": "USD", "vastUrl": cache_url,
                     "meta": {"advertiserDomains": ["video.example"]}}),
    ]  # fmt: skip
    for bidder, data in wins:
        db.execute(
            "INSERT INTO ad_events (run_id, library, type, bidder, payload, wall_time)"
            " VALUES (?, 'prebid', 'bidWon', ?, ?, 14.0)",
            (run, bidder, json.dumps({"data": data})),
        )
    db.commit()
    store.end_session(sid, "test")
    store.close()
    c = TestClient(create_app(path, TOKEN, ui_dist=dist))
    items = {i["id"]: i for i in get(c, sid)["items"]}

    def item(text: str) -> dict:
        return items[hashlib.sha256(text.encode()).hexdigest()]

    assert item(won_html)["won"] == 1
    assert item(lost_html)["won"] == 0  # same creative id, but not the bid that won
    assert item(pbs_html)["won"] == 1
    video = item(VAST)
    assert (video["kind"], video["mime_type"], video["won"]) == ("vast", "text/xml", 1)
    assert (video["price"], video["advertiser"]) == (2.5, "video.example")
    assert sum(i["won"] for i in items.values()) == 3
