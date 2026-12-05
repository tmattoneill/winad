"""Video wins matched to their bid, and ad videos to the winning VAST (invented data)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from winad.analysis.run import analyse_session
from winad.analysis.video_links import _call, _same_call
from winad.api.app import create_app
from winad.api.creatives_queries import _BidTrail, _match_win
from winad.capture.records import BodyRecord, RequestRecord
from winad.storage.db import Item, Store

H = {"X-WinAd-Token": "t"}
IMP_A, IMP_B = "impression-aaaaaaaaaaaaaaaa", "impression-bbbbbbbbbbbbbbbb"


def _wrapper(imp: str) -> str:
    return (
        '<VAST version="4.0"><Ad><Wrapper><AdSystem>X</AdSystem><VASTAdTagURI><![CDATA['
        f"https://vast.example/v?id={imp}&t=[TIMESTAMP]]]></VASTAdTagURI></Wrapper></Ad></VAST>"
    )


def _inline(file: str) -> str:
    return (
        '<VAST version="4.0"><Ad><InLine><AdTitle>Spot</AdTitle><Creatives><Creative><Linear>'
        '<Duration>00:00:15</Duration><MediaFiles><MediaFile type="video/mp4">'
        f"https://cdn.example/{file}</MediaFile></MediaFiles></Linear></Creative></Creatives>"
        "</InLine></Ad></VAST>"
    )


def _req(
    rid: str, url: str, t: float, body: str | None, mime: str, sent: Any = None
) -> RequestRecord:
    r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="s")
    r.url, r.method, r.status, r.wall_time = url, "POST" if sent else "GET", 200, t
    r.mime_type, r.frame_id, r.ad_context = mime, "main", True
    r.bodies = []
    if body is not None:
        data = body.encode()
        r.bodies.append(BodyRecord("response", mime, len(data), None, data))
    if sent is not None:
        data = json.dumps(sent).encode()
        r.bodies.append(BodyRecord("request", "application/json", len(data), None, data))
    return r


def _event(store: Store, run: int, type_: str, t: float, data: dict[str, Any]) -> None:
    store.db.execute(
        "INSERT INTO ad_events (run_id, library, type, bidder, payload, wall_time)"
        " VALUES (?, 'prebid', ?, ?, ?, ?)",
        (run, type_, data["bidder"], json.dumps({"data": data}), t),
    )


def _client_response(imp: str) -> str:
    """No bid id, and the advertiser in `metaData`, as Vidazoo and Kueez answer."""
    bid = {
        "ad": _wrapper(imp), "price": 0.2, "width": 640, "height": 480, "creativeId": "cr-1",
        "mediaType": "video", "metaData": {"advertiserDomains": ["brand.example"]},
    }  # fmt: skip
    return json.dumps({"results": [bid]})


def _pbs_response(imp: str) -> str:
    bid = {"impid": "ad-3-2", "price": 0.3, "adm": _wrapper(imp), "crid": "cr-9",
           "adomain": ["other.example"]}  # fmt: skip
    return json.dumps({"cur": "USD", "seatbid": [{"seat": "ix_s2s", "bid": [bid]}]})


def _items(tmp_path: Path) -> list[dict[str, Any]]:
    path, dist = tmp_path / "winad.db", tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    store = Store(path)
    sid = store.begin_session("test", "video")
    run = store.begin_run(sid)
    js, xml = "application/json", "text/xml"
    client = "https://prebid.cootlogix.com/prebid/multi/1"
    kueez = "https://exchange.kueezrtb.com/prebid/multi/1"
    reqs = [
        _req("a", client, 10.0, _client_response(IMP_A), js, [{"bidId": "bid-aaaaaaaa"}]),
        _req("b", kueez, 10.1, _client_response(IMP_B), js, [{"bidId": "bid-bbbbbbbb"}]),
        _req("p", "https://prebid-server.rubiconproject.com/openrtb2/auction", 10.2,
             _pbs_response("impression-cccccccccccccccc"), js, {"imp": [{"id": "ad-3"}]}),
        # The player fills in the macro and adds parameters of its own.
        _req("v", f"https://vast.example/v?id={IMP_B}&t=123&sdk=1", 12.5, _inline("b.mp4"), xml),
        _req("w", "https://vast.example/v?id=impression-zzzzzzzzzzzzzzzz&t=9", 12.6,
             _inline("lost.mp4"), xml),
        _req("m", "https://cdn.example/b.mp4", 13.0, None, "video/mp4"),
        _req("n", "https://cdn.example/lost.mp4", 13.1, None, "video/mp4"),
    ]  # fmt: skip
    store.write_batch([Item("request", run, r) for r in reqs])
    won = {"bidder": "kueezrtb", "requestId": "bid-bbbbbbbb", "adId": "x1", "creativeId": "cr-1",
           "adUnitCode": "ad", "cpm": 0.15, "currency": "USD"}  # fmt: skip
    # Vidazoo offered the same creative id first: it must not be named as the winner.
    _event(store, run, "bidResponse", 10.9, {**won, "bidder": "vidazoo", "adId": "x0", "cpm": 9})
    _event(store, run, "bidResponse", 11.0, won)
    _event(store, run, "bidWon", 12.0, won)
    moved = {"bidder": "ix_s2s", "requestId": "r9", "adId": "x9", "creativeId": "cr-9",
             "adUnitCode": "ad-3"}  # fmt: skip
    _event(store, run, "bidResponse", 11.0, moved)
    _event(store, run, "bidWon", 40.0, {**moved, "adUnitCode": "ad-1"})  # shown in another slot
    store.db.commit()
    analyse_session(store, sid)
    store.end_session(sid, "test")
    store.close()
    client_ = TestClient(create_app(path, "t", ui_dist=dist))
    r = client_.get(f"/api/sessions/{sid}/creatives", headers=H)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["counts"]["video"] == 2
    built = client_.app.state.creatives_built  # type: ignore[attr-defined]
    for item in data["items"]:
        d = client_.get(f"/api/creatives/{item['id']}", params={"session": sid}, headers=H)
        assert d.status_code == 200, d.text
    assert client_.app.state.creatives_built is built  # type: ignore[attr-defined]
    store = Store(path)
    store.clear_parsed(sid)
    store.db.commit()
    store.close()
    again = client_.get(f"/api/sessions/{sid}/creatives", headers=H).json()
    assert again["counts"]["vast"] == 0  # a changed session is read again
    return data["items"]


def test_video_wins_find_their_bid_and_their_video(tmp_path: Path) -> None:
    items = _items(tmp_path)
    vast = {(i["adomain"][0], i["first_seen"]): i for i in items if i["kind"] == "vast"}
    lost, won = vast["brand.example", 10.0], vast["brand.example", 10.1]
    assert (lost["won"], won["won"]) == (0, 1)  # the same creative id; the bid id decides
    assert (won["bidder"], won["price"], won["has_video"]) == ("kueezrtb", 0.15, True)
    assert vast["other.example", 10.2]["won"] == 1  # "ad-3-2", won in slot ad-1
    videos = {i["video"]["url"].rsplit("/", 1)[1]: i for i in items if i["kind"] == "video"}
    played = videos["b.mp4"]
    assert (played["join"], played["won"], played["advertiser"]) == ("vast", 1, "brand.example")
    assert (played["bidder"], played["price"]) == ("kueezrtb", 0.15)
    assert (played["video"]["title"], played["markup_ids"]) == ("Spot", [won["id"]])
    other = videos["lost.mp4"]  # another impression's VAST: listed, linked to nothing
    assert (other["join"], other["won"], other["bidder"]) == (None, 0, None)


def test_two_bids_for_one_bid_id_are_told_apart_by_creative_id() -> None:
    def bid(sha: str, crid: str) -> dict[str, Any]:
        one = {"bid_id": "ad-1", "crid": crid, "seat": "x", "row": 1, "t": 1.0}
        return {"sha256": sha, "bids": [one]}

    trail = _BidTrail.__new__(_BidTrail)
    trail.by_bid_id, trail.by_auction, trail.answered = {}, {}, {}
    marks = [bid("other", "c1"), bid("won", "c2")]
    win = {"requestId": "ad-1", "creativeId": "c2", "bidder": "x", "adUnitCode": "u", "_t": 2.0}
    assert _match_win(win, marks, trail) is marks[1]
    assert _match_win({**win, "creativeId": None}, marks, trail) is marks[0]


def test_same_call_needs_every_fixed_parameter_and_a_long_shared_value() -> None:
    def same(a: str, b: str) -> bool:
        x, y = _call("https://h.example" + a), _call("https://h.example" + b)
        return x is not None and y is not None and _same_call(x[1], y[1])

    assert same(f"/v?id={IMP_A}&t=[TS]", f"/v?t=1&id={IMP_A}&extra=2")
    assert same(f"/pfadx/N1;u={IMP_A};ord=[TS]?", f"/pfadx/N1;u={IMP_A};ord=77?x=1")
    assert not same(f"/v?id={IMP_A}", f"/v?id={IMP_B}")
    assert not same(f"/v?id={IMP_A}&c=1", f"/v?id={IMP_A}&c=2")
    assert not same("/v?pub=12", "/v?pub=12")  # too short to mean one impression
