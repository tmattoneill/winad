"""Ads Google filled itself: matched to their own GAM response, shown as creatives (invented data)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from winad.analysis.google_fill import destination
from winad.api.app import create_app
from winad.capture.records import BodyRecord, RequestRecord
from winad.core.classifier import Classifier
from winad.storage.db import Item, Store

H = {"X-WinAd-Token": "t"}
UNIT = "/1/app_336x280"
GOOGLE, OTHER = (111, 222), (333, 444)  # advertiser, order
AD_A = '<a href="https://adclick.example/c?x=1&amp;adurl=https://shop-a.example/p">A</a>'
AD_B = r"var u='https:\/\/adclick.example\/c\x26adurl\x3dhttps%3A%2F%2Fshop-b.example%2Fp';"
PREBID = "<script>window.top.pbjs.renderAd(document, 'id')</script>"


def _gam(rid: str, end: float, ids: tuple[int, int], markup: str) -> RequestRecord:
    r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="s")
    r.url = "https://securepubads.g.doubleclick.net/gampad/ads?iu=x"
    r.method, r.status, r.wall_time, r.frame_id = "GET", 200, end, "main"
    body = (json.dumps({UNIT: ["html", 0, None, [ids[0]], [ids[1]]]}) + "\n" + markup).encode()
    r.bodies = [BodyRecord("response", "text/plain", len(body), None, body)]
    return r


def _items(tmp_path: Path, responses: list[RequestRecord], renders: list[tuple]) -> list[dict]:
    path = tmp_path / "winad.db"
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    store = Store(path)
    sid = store.begin_session("test", "google")
    run = store.begin_run(sid)
    store.write_batch([Item("request", run, r) for r in responses])
    session = store.db.execute("SELECT cdp_session_id FROM requests").fetchone()
    for t, ids, backfill in renders:
        data = {"isBackfill": backfill, "advertiserId": ids[0], "campaignId": ids[1]}
        store.db.execute(
            "INSERT INTO ad_events (run_id, cdp_session_id, library, type, ad_unit, size, status,"
            " payload, wall_time) VALUES (?, ?, 'gpt', 'slotRenderEnded', ?, '336x280', 'filled',"
            " ?, ?)",
            (run, session[0] if session else None, UNIT, json.dumps({"data": data}), t),
        )
    store.db.commit()
    store.end_session(sid, "test")
    store.close()
    client = TestClient(create_app(path, "t", ui_dist=dist))
    r = client.get(f"/api/sessions/{sid}/creatives", headers=H)
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    for item in items:
        d = client.get(f"/api/creatives/{item['id']}", params={"session": sid}, headers=H)
        assert d.status_code == 200, d.text
        item["markup"] = (d.json()["markup"] or {}).get("text")
    return sorted(items, key=lambda i: i["first_seen"])


def test_slots_loading_together_get_their_own_ad(tmp_path: Path) -> None:
    items = _items(
        tmp_path,
        [
            _gam("a", 10.0, GOOGLE, AD_A),
            _gam("line", 10.2, OTHER, PREBID),  # a Prebid line item between them
            _gam("b", 10.4, GOOGLE, AD_B),
        ],
        [(10.1, GOOGLE, True), (10.35, OTHER, False), (10.5, GOOGLE, True)],
    )
    assert [i["markup"] for i in items] == [AD_A, AD_B]
    assert [i["destination"] for i in items] == ["shop-a.example", "shop-b.example"]
    assert all(i["filled"] == "google" and i["join"] == "gam" for i in items)
    assert all(i["adomain"] == [] and i["price"] is None and i["won"] == 0 for i in items)


def test_a_response_that_ends_after_the_render_is_never_used(tmp_path: Path) -> None:
    items = _items(
        tmp_path,
        [_gam("a", 10.0, GOOGLE, AD_A), _gam("b", 10.3, GOOGLE, AD_B)],
        [(10.1, GOOGLE, True)],
    )
    assert [i["markup"] for i in items] == [AD_A]


def test_backfill_showing_a_prebid_bid_is_not_google_filled(tmp_path: Path) -> None:
    assert _items(tmp_path, [_gam("a", 10.0, GOOGLE, PREBID)], [(10.1, GOOGLE, True)]) == []


def test_slot_without_a_saved_response_is_still_listed(tmp_path: Path) -> None:
    items = _items(tmp_path, [_gam("line", 10.0, OTHER, AD_A)], [(10.1, GOOGLE, True)])
    (item,) = items
    assert (item["filled"], item["ad_unit"], item["size"]) == ("google", UNIT, "336x280")
    assert (item["markup"], item["join"], item["request_rows"]) == (None, None, [])


def test_identical_ads_are_one_creative_served_twice(tmp_path: Path) -> None:
    items = _items(
        tmp_path,
        [_gam("a", 10.0, GOOGLE, AD_A), _gam("b", 20.0, GOOGLE, AD_A)],
        [(10.1, GOOGLE, True), (20.1, GOOGLE, True)],
    )
    assert [(i["served"], i["first_seen"]) for i in items] == [(2, 10.1)]


def test_an_image_two_advertisers_ads_drew_names_neither(tmp_path: Path) -> None:
    def png(width: int, salt: int) -> bytes:
        head = bytes.fromhex("89504e470d0a1a0a0000000d49484452")
        return (
            head
            + width.to_bytes(4, "big")
            + (90).to_bytes(4, "big")
            + bytes([8, 6, 0, 0, 0, salt, 0, 0, 0])
            + b"IEND"
        )

    def image(rid: str, frame: str, host: str, t: float, data: bytes) -> RequestRecord:
        r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="s")
        r.url, r.method, r.status, r.wall_time, r.frame_id = host, "GET", 200, t, frame
        sha = hashlib.sha256(data).hexdigest()
        r.bodies = [
            BodyRecord("response", "image/png", len(data), sha, data, base64=True, to_blob=True)
        ]
        return r

    def beacon(rid: str, frame: str, url: str, t: float) -> RequestRecord:
        r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="s")
        r.url, r.method, r.status, r.wall_time, r.frame_id = url, "GET", 200, t, frame
        return r

    one, two = "https://view.example/adview/one", "https://view.example/adview/two"
    shared, own = png(150, 1), png(300, 2)
    items = _items(
        tmp_path,
        [
            _gam("a", 10.0, GOOGLE, AD_A + one),
            _gam("b", 20.0, GOOGLE, AD_B + two),
            beacon("v1", "f1", one, 10.1),
            beacon("v2", "f2", two, 20.1),
            image("i1", "f1", "https://img.example/badge.png", 10.1, shared),
            image("i2", "f2", "https://img.example/badge.png", 20.1, shared),
            image("i3", "f1", "https://img.example/advert.png", 10.1, own),
        ],
        [(10.1, GOOGLE, True), (20.1, GOOGLE, True)],
    )
    by_width = {i["width"]: i for i in items if i["kind"] == "image"}
    assert (by_width[150]["filled"], by_width[150]["advertiser"]) == ("google", None)
    assert by_width[300]["advertiser"] == "shop-a.example"


@pytest.mark.parametrize(
    "markup",
    ["<div>no link</div>", "adurl=https://servedby.flashtalking.com/x", "adurl=https://[bad"],
)
def test_no_destination_is_guessed(markup: str) -> None:
    assert destination(markup, Classifier.load_default()) is None
