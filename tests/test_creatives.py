"""Creatives: image dimensions, the creative list, markup from bids, export."""

import json
import struct
import time
from pathlib import Path

import pytest

from winad.analysis import creatives as cr
from winad.analysis.run import analyse_session
from winad.capture.records import BodyRecord, RequestRecord
from winad.core.images import extension, image_size
from winad.storage.db import Item, Store

PNG_SIG = bytes.fromhex("89504e470d0a1a0a")


def png(w: int, h: int, pad: int = 400) -> bytes:
    return (
        PNG_SIG
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", w, h)
        + b"\x08\x02\x00\x00\x00"
        + b"x" * pad
    )


def gif(w: int, h: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", w, h) + b"x" * 300


def jpeg(w: int, h: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
    sof = b"\xff\xc0" + struct.pack(">HBHH", 17, 8, h, w) + b"\x03" + b"\x00" * 9
    return b"\xff\xd8" + app0 + sof + b"x" * 300


def webp_vp8x(w: int, h: int) -> bytes:
    body = (
        b"VP8X"
        + struct.pack("<I", 10)
        + b"\x00\x00\x00\x00"
        + (w - 1).to_bytes(3, "little")
        + (h - 1).to_bytes(3, "little")
    )
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


@pytest.mark.parametrize(
    ("data", "size"),
    [(png(300, 250), (300, 250)), (gif(728, 90), (728, 90)), (jpeg(970, 250), (970, 250)),
     (webp_vp8x(320, 50), (320, 50)), (b"not an image", None), (PNG_SIG, None)],
)  # fmt: skip
def test_image_size(data: bytes, size: tuple[int, int] | None) -> None:
    assert image_size(data) == size


@pytest.mark.parametrize(
    ("data", "size"),
    [
        (b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="250"></svg>', (300, 250)),
        (b"<svg width='19px' height='15px'/>", (19, 15)),
        (b'\xef\xbb\xbf<?xml version="1.0"?>\n<!-- AdChoices -->\n<svg viewBox="0 0 15 15">', (15, 15)),
        (b'<svg width="100%" height="100%" viewBox="0,0,77.5,15">', (78, 15)),
        (b'<svg width="30" viewBox="0 0 15 10">', (30, 20)),
        (b'<svg height="20" viewBox="0 0 15 10">', (30, 20)),
        (b'<svg:svg xmlns:svg="http://www.w3.org/2000/svg"\n  width="728" height="90">', (728, 90)),
        (b'<svg stroke-width="2" line-height="3">', None),  # no root size at all
        (b'<svg width="2em" height="1em">', None),  # relative units are unknown
        (b'<svg viewBox="0 0 0 0">', None),
        (b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///c:/windows/win.ini">]><svg width="&x;">', None),
        (b"<html><body>no svg</body></html>", None),
        (b" " * 5000 + b'<svg width="1" height="1">', None),  # past the read window
    ],
)  # fmt: skip
def test_image_size_svg(data: bytes, size: tuple[int, int] | None) -> None:
    assert image_size(data) == size


def test_extension() -> None:
    assert extension("image/png; charset=binary") == "png"
    assert extension(None, gif(1, 1)) == "gif"
    assert extension("application/octet-stream", b"??") == "bin"


def request(rid: str, url: str, **kw) -> RequestRecord:
    base = dict(request_id=rid, seq=0, hop=0, session_id="S1", url=url, method="GET",
                status=200, outcome="finished", wall_time=time.time())  # fmt: skip
    return RequestRecord(**{**base, **kw})


@pytest.fixture
def store(tmp_path: Path):
    s = Store(tmp_path / "w.db")
    sid = s.begin_session("medal", None)
    run = s.begin_run(sid)
    banner, logo = png(300, 250), png(16, 16)

    def image(rid: str, data: bytes, url: str) -> RequestRecord:
        r = request(rid, url, mime_type="image/png", ad_context=True)
        r.bodies = [
            BodyRecord(
                "response", "image/png", len(data), f"sha-{len(data)}-{rid[0]}", data, to_blob=True
            )
        ]
        return r

    adm = '<div><img src="https://insight.adsrvr.org/track/imp"></div>'
    vast = '<VAST version="4.0"><Ad><InLine><AdSystem>DBM</AdSystem><Creatives><Creative><Linear><MediaFiles><MediaFile type="video/mp4" width="640" height="360">https://media.example/v.mp4?cb=1</MediaFile><MediaFile type="video/webm">https://media.example/v.webm</MediaFile></MediaFiles></Linear></Creative></Creatives></InLine></Ad></VAST>'
    pbs = request(
        "p1", "https://pbs.example/openrtb2/auction", method="POST", mime_type="application/json"
    )
    pbs.post_data = json.dumps({"imp": [{"id": "1", "banner": {}}]})
    response = {
        "seatbid": [
            {
                "seat": "rubicon",
                "bid": [
                    {"price": 0.5, "w": 300, "h": 250, "adm": adm, "adomain": ["brand.example"]}
                ],
            }
        ]
    }
    pbs.bodies = [
        BodyRecord("request", None, 10, "r", pbs.post_data.encode()),
        BodyRecord("response", "application/json", 10, "s", json.dumps(response).encode()),
    ]
    vast_resp = request("v1", "https://ads.example/vast", mime_type="text/xml", category="video")
    vast_resp.bodies = [BodyRecord("response", "text/xml", len(vast), "v", vast.encode())]
    items = [
        image("i1", banner, "https://tpc.googlesyndication.com/simgad/1"),
        image("i2", banner, "https://tpc.googlesyndication.com/simgad/1?again"),  # same creative again
        image("l1", logo, "https://cdn.example/adchoices.png"),
        pbs, vast_resp,
        request("m1", "https://media.example/v.mp4?cb=2", mime_type="video/mp4"),  # played
    ]  # fmt: skip
    s.write_batch([Item("request", run, r) for r in items])
    analyse_session(s, sid)
    yield s, sid
    s.close()


def test_images_listed_once_with_sightings(store) -> None:
    s, sid = store
    [creative] = cr.images(s, sid)
    assert (creative["width"], creative["height"], creative["seen"]) == (300, 250, 2)
    assert creative["hosts"] == ["tpc.googlesyndication.com"]
    with_icons = cr.images(s, sid, include_icons=True)
    assert len(with_icons) == 2 and with_icons[1]["icon"]


def test_svg_images_get_sizes_and_icon_flags(tmp_path: Path) -> None:
    s = Store(tmp_path / "svg.db")
    sid = s.begin_session("medal", None)
    run = s.begin_run(sid)
    banner = b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="250"></svg>'
    mark = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 15 15"><path d="M0 0"/></svg>'
    old = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 19 15"><path d="M1 1"/></svg>'
    items = []
    for rid, data in (("s1", banner), ("s2", mark), ("s3", old)):
        r = request(rid, f"https://static.criteo.net/{rid}.svg", mime_type="image/svg+xml")
        r.bodies = [
            BodyRecord("response", "image/svg+xml", len(data), f"sha-{rid}", data, to_blob=True)
        ]
        items.append(r)
    s.write_batch([Item("request", run, r) for r in items])
    # a blob stored before SVG sizes were read: no width/height in its row
    s.db.execute("UPDATE blobs SET width = NULL, height = NULL WHERE sha256 = 'sha-s3'")
    s.db.commit()
    dims = {
        i["sha256"]: (i["width"], i["height"], i["icon"])
        for i in cr.images(s, sid, include_icons=True)
    }
    assert dims == {
        "sha-s1": (300, 250, False),
        "sha-s2": (15, 15, True),
        "sha-s3": (19, 15, True),
    }
    assert [i["sha256"] for i in cr.images(s, sid)] == ["sha-s1"]
    s.close()


def test_markup_from_bids(store) -> None:
    s, sid = store
    [m] = cr.markup(s, sid)
    assert (m["kind"], m["vendor"], m["seat"], m["price"], m["size"]) == (
        "html",
        "Prebid Server",
        "rubicon",
        0.5,
        "300x250",
    )
    assert m["adomain"] == ["brand.example"] and m["buyers"] == ["The Trade Desk"]


def test_video_media_matched_by_host_and_path(store) -> None:
    s, sid = store
    media = {m["type"]: m for m in cr.video_media(s, sid)}
    assert media["video/mp4"]["requested"] and media["video/mp4"]["size"] == "640x360"
    assert not media["video/webm"]["requested"]


def test_ad_videos_links_ads_only(tmp_path: Path) -> None:
    """Ad page, ad vendor or VAST videos, once each; never the app's own clips."""
    s = Store(tmp_path / "v.db")
    sid = s.begin_session("medal", None)
    run = s.begin_run(sid)
    edge = "https://rr3---sn-x.c.2mdn.net/videoplayback/id/abc/itag/342/file/file.mp4"
    stable = "https://gcdn.2mdn.net/videoplayback/id/abc/itag/342/file/file.mp4"
    cdn = "https://cdn.ads.example/a.mp4"

    def video(rid: str, url: str, **kw) -> RequestRecord:
        return request(rid, url, **{"mime_type": "video/mp4", "status": 206, **kw})

    items = [
        video("g0", edge, category="video", vendor="Google video media", encoded_data_length=900),
        request("g1", stable, status=302, outcome="redirected", mime_type="text/html"),
        video("g1", edge, seq=1, hop=1, category="video", vendor="Google video media"),
        # A tracker's redirect: link to the file, so opening it fires no tracking.
        request("t1", "https://track.example2.com/imp", status=302, outcome="redirected"),
        video("t1", cdn, seq=1, hop=1, ad_context=True),
        video("c1", "https://cdn.medal.tv/clip.mp4"),
        video("c2", "https://cdn.medal.tv/clip/1.ts", mime_type="video/mp2t"),
        video("j1", "https://x.jwpsrv.com/own.mp4", category="video", vendor="JW Player"),
        video("h1", "https://cdn.hls.example/s/1.ts", mime_type="video/mp2t", ad_context=True),
        video("h2", "https://cdn.hls.example/s/2.ts", mime_type="video/mp2t", ad_context=True),
        video("e1", "https://cdn.ads.example/gone.mp4", status=404, ad_context=True),
    ]
    s.write_batch([Item("request", run, r) for r in items])
    videos = cr.ad_videos(s, sid)
    s.close()
    assert [v["url"] for v in videos] == [stable, cdn, "https://cdn.hls.example/s/1.ts"]
    assert [len(v["request_rows"]) for v in videos] == [2, 1, 2]
    assert videos[0]["host"] == "gcdn.2mdn.net" and videos[0]["bytes"] == 900


def test_vpaid_video_is_named_and_google_ids_stay_apart(tmp_path: Path) -> None:
    """A VPAID VAST names its video in AdParameters; two /videoplayback?id= files are two videos."""
    s = Store(tmp_path / "n.db")
    sid = s.begin_session("medal", None)
    run = s.begin_run(sid)
    url = "https://m.example/a.mp4/mp4_180p.mp4"
    vast = (
        '<VAST version="4.2"><Ad id="1"><InLine><AdSystem>Sys</AdSystem><AdTitle>Desk</AdTitle>'
        "<Creatives><Creative><Linear><Duration>00:00:20</Duration><AdParameters>"
        f"<![CDATA[<videoUrl>{url}</videoUrl>]]></AdParameters></Linear></Creative></Creatives>"
        "</InLine></Ad></VAST>"
    )
    tag = request("v0", "https://ads.example/vast", mime_type="text/xml")
    tag.bodies = [BodyRecord("response", "text/xml", len(vast), "v0-s", vast.encode())]
    google = "https://rr1---sn-x.googlevideo.com/videoplayback?expire=1&id="
    kw = {"mime_type": "video/mp4", "status": 206, "ad_context": True}
    videos = [request("v1", url, **kw), request("v2", google + "aa", **kw)]
    videos += [request("v3", google + "bb", **kw), request("v4", google + "aa&range=2", **kw)]
    s.write_batch([Item("request", run, r) for r in [tag, *videos]])
    analyse_session(s, sid)
    found = cr.ad_videos(s, sid)
    s.close()
    assert [(v["title"], v["duration"]) for v in found][0] == ("Desk", "00:00:20")
    assert [len(v["request_rows"]) for v in found] == [1, 2, 1]


def test_ad_video_found_by_its_vast(store) -> None:
    s, sid = store  # v.mp4 has no vendor and no ad context: only its VAST says it is an ad
    [v] = cr.ad_videos(s, sid)
    assert v["url"] == "https://media.example/v.mp4?cb=2" and v["ad_system"] == "DBM"


def test_export_writes_images_and_markup_as_text(store, tmp_path: Path) -> None:
    s, sid = store
    out = tmp_path / "creatives"
    counts = cr.export(s, sid, out)
    assert counts == {"images": 1, "markup": 1, "video_media": 2, "ad_videos": 1}
    files = sorted(p.name for p in out.iterdir())
    [image] = [f for f in files if f.endswith(".png")]
    assert (out / image).read_bytes().startswith(PNG_SIG)
    [html] = [f for f in files if f.endswith(".html.txt")]  # never a live .html file
    assert "adsrvr.org" in (out / html).read_text(encoding="utf-8")
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    assert index["images"][0]["file"] == image and "markup" not in index["markup"][0]


def test_markup_from_ix_client_and_pbs_cached_vast(tmp_path: Path) -> None:
    """Invented IX client bid (cents, numeric buyer seat, VAST without w/h) and a Prebid
    Server video bid that carries only its cached VAST URL."""
    s = Store(tmp_path / "w.db")
    sid = s.begin_session("medal", None)
    run = s.begin_run(sid)
    vast = '<VAST version="4.0"><Ad id="x"><InLine><AdSystem>Test</AdSystem></InLine></Ad></VAST>'
    calls = [
        (
            "x1",
            "https://htlb.casalemedia.com/openrtb/pbjs?s=1000001",
            {"imp": [{"id": "iv", "video": {"w": 640, "h": 480, "mimes": ["video/mp4"]}}]},
            {"cur": "USD", "seatbid": [{"seat": "1234567", "bid": [
                {"impid": "iv", "price": 9, "mtype": 2, "crid": "900001", "adm": vast}]}]},
        ),
        (
            "p2",
            "https://pbs.example/openrtb2/auction",
            {"imp": [{"id": "pv", "video": {"w": 640, "h": 360}}]},
            {"cur": "USD", "seatbid": [{"seat": "rubicon", "bid": [
                {"impid": "pv", "price": 0.14, "crid": "c2", "ext": {"prebid": {"cache": {
                    "vastXml": {"url": "https://pbs.example/cache?uuid=abc"}}}}}]}]},
        ),
    ]  # fmt: skip
    items = []
    for rid, url, req, resp in calls:
        r = request(rid, url, method="POST", mime_type="application/json")
        r.post_data = json.dumps(req)
        r.bodies = [
            BodyRecord("request", None, 10, f"{rid}-q", r.post_data.encode()),
            BodyRecord("response", "application/json", 10, f"{rid}-s", json.dumps(resp).encode()),
        ]
        items.append(Item("request", run, r))
    s.write_batch(items)
    analyse_session(s, sid)
    by_vendor = {m["vendor"]: m for m in cr.markup(s, sid)}
    ix = by_vendor["Index Exchange"]
    assert (ix["kind"], ix["source"], ix["price"], ix["seat"], ix["buyer_seat"], ix["size"]) == (
        "vast", "adm", 0.09, None, "1234567", "640x480",
    )  # fmt: skip
    pbs = by_vendor["Prebid Server"]
    assert (pbs["kind"], pbs["source"], pbs["markup"], pbs["seat"], pbs["size"]) == (
        "vast", "vast_url", "https://pbs.example/cache?uuid=abc", "rubicon", "640x360",
    )  # fmt: skip
    [bid_row] = [p for p in s.parsed(sid, "bid_response") if p["vendor"] == "Index Exchange"]
    assert bid_row["data"]["bids"][0]["price"] == 0.09
    assert cr.export(s, sid, tmp_path / "out")["markup"] == 2
    assert any(p.name.endswith(".url.txt") for p in (tmp_path / "out").iterdir())
    s.close()
