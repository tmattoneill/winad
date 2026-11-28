"""`winad report`: a self-contained, safe HTML file."""

import json
import re
import struct
import time
from pathlib import Path

from typer.testing import CliRunner

from winad.analysis.run import analyse_session
from winad.capture.records import BodyRecord, ConsoleRecord, RequestRecord
from winad.cli.main import app
from winad.export.report import build_report
from winad.storage.db import Item, Store


def png(w: int, h: int) -> bytes:
    sig = bytes.fromhex("89504e470d0a1a0a")
    return (
        sig
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", w, h)
        + b"\x08\x02\x00\x00\x00"
        + b"x" * 300
    )


def rec(rid: str, url: str, **kw) -> RequestRecord:
    base = dict(request_id=rid, seq=0, hop=0, session_id="S1", url=url, method="GET", status=200,
                outcome="finished", wall_time=time.time())  # fmt: skip
    return RequestRecord(**{**base, **kw})


def make_session(path: Path) -> int:
    store = Store(path)
    sid = store.begin_session("medal", "report test")
    run = store.begin_run(sid)
    banner = rec(
        "i1", "https://tpc.googlesyndication.com/simgad/1", mime_type="image/png", ad_context=True
    )
    banner.bodies = [
        BodyRecord("response", "image/png", 330, "sha-banner", png(300, 250), to_blob=True)
    ]
    svg = rec("i2", "https://cdn.example/a.svg", mime_type="image/svg+xml", ad_context=True)
    svg_data = b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="250"><script>alert(1)</script></svg>'
    svg.bodies = [
        BodyRecord("response", "image/svg+xml", len(svg_data), "sha-svg", svg_data, to_blob=True)
    ]
    bid = rec(
        "b1", "https://pbs.example/openrtb2/auction", method="POST", mime_type="application/json"
    )
    bid.post_data = json.dumps({"imp": [{"id": "1", "banner": {}}]})
    adm = '<script src="https://evil.example/x.js"></script><img src="https://insight.adsrvr.org/imp">'
    resp = {
        "seatbid": [{"seat": "rubicon", "bid": [{"price": 0.4, "w": 300, "h": 250, "adm": adm}]}]
    }
    bid.bodies = [
        BodyRecord("request", None, 10, "r", bid.post_data.encode()),
        BodyRecord("response", "application/json", 10, "s", json.dumps(resp).encode()),
    ]
    error = ConsoleRecord(
        "log",
        "error",
        "Access to fetch at 'https://api.rlcdn.com/x' blocked by CORS <b>",
        "S1",
        time.time(),
    )
    store.write_batch(
        [Item("request", run, r) for r in (banner, svg, bid)] + [Item("console", run, error)]
    )
    analyse_session(store, sid)
    store.close()
    return sid


def test_report_is_self_contained_and_never_renders_ad_markup(tmp_path: Path) -> None:
    db = tmp_path / "w.db"
    sid = make_session(db)
    store = Store(db)
    html = build_report(store, sid)
    store.close()
    assert html.startswith("<!doctype html>") and "WinAd session" in html and "report test" in html
    assert re.findall(r'(?:src|href)\s*=\s*"(?!data:)', html) == []  # nothing loads from outside
    assert not re.search(r"<script|<iframe|<object|<embed", html, re.I)
    assert "&lt;script src=&quot;https://evil.example/x.js&quot;" in html  # shown as text
    assert html.count('<img src="data:image/png;base64,') == 1  # the banner; the SVG is left out
    assert "300×250" in html and "blocked by CORS &lt;b&gt;" in html
    for section in (
        "Flags",
        "Bidders",
        "Video funnel",
        "User IDs in bid requests",
        "Creatives",
        "Console errors",
    ):
        assert f"<h2>{section}</h2>" in html


def test_report_cli_writes_to_the_reports_folder(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    db = tmp_path / "winad.db"
    sid = make_session(db)
    out = CliRunner().invoke(app, ["report", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert (tmp_path / "reports" / f"session-{sid}.html").exists()
