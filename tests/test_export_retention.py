"""HAR export, `winad tail` and retention (delete, prune)."""

import json
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from winad.capture.records import AdEventRecord, BodyRecord, FrameRecord, RequestRecord
from winad.cli.main import app
from winad.cli.tail import poll, start_state
from winad.export.har import build_har
from winad.storage.db import Item, Store

TIMING = {"requestTime": 1.0, "dnsStart": 1.0, "dnsEnd": 5.0, "connectStart": 5.0, "connectEnd": 20.0,
          "sslStart": 8.0, "sslEnd": 20.0, "sendStart": 21.0, "sendEnd": 22.0, "receiveHeadersEnd": 80.0}  # fmt: skip


def rec(rid: str, url: str, **kw) -> RequestRecord:
    base = dict(request_id=rid, seq=0, hop=0, session_id="S1", url=url, method="GET", status=200,
                outcome="finished", wall_time=time.time(), start_ts=1.0, end_ts=1.1, protocol="h2")  # fmt: skip
    return RequestRecord(**{**base, **kw})


def populate(
    store: Store, label: str | None = None, started: float | None = None
) -> tuple[int, int]:
    sid = store.begin_session("medal", label, started)
    run = store.begin_run(sid, record_path=None)
    redirect = rec("1", "https://a.example/sync?u=1", status=302, outcome="redirected",
                   redirect_url="https://b.example/pixel", category="identity", vendor="X")  # fmt: skip
    final = rec("1", "https://b.example/pixel", seq=1, hop=1, category="identity", vendor="X",
                mime_type="image/png", timing=TIMING,
                request_headers_raw={"cookie": "a=1; b=2", "user-agent": "UA"},
                response_headers_raw={"set-cookie": "c=3; Path=/\nd=4; Path=/", "content-type": "image/png"})  # fmt: skip
    png = bytes.fromhex("89504e470d0a1a0a") + b"x" * 300
    final.bodies = [
        BodyRecord("response", "image/png", len(png), f"sha-{sid}", png, base64=True, to_blob=True)
    ]
    bid = rec("2", "https://pbs.example/openrtb2/auction", method="POST", category="prebid_server",
              vendor="Prebid Server", mime_type="application/json", has_post_data=True, post_data='{"imp":[]}',
              request_headers={"Content-Type": "application/json"})  # fmt: skip
    bid.bodies = [
        BodyRecord("request", None, 10, "r", b'{"imp":[]}'),
        BodyRecord("response", "application/json", 12, "s", b'{"seatbid":[]}'),
    ]
    app_api = rec("3", "https://api-v2.medal.tv/feed")  # not ad traffic
    socket = rec(
        "4", "wss://rt.example/ws", kind="websocket", status=101, category="ad_tech", vendor="Y"
    )
    items = [Item("request", run, r) for r in (redirect, final, bid, app_api, socket)]
    items.append(Item("frame", run, FrameRecord("4", "S1", "sent", 2.0, 1, 5, "hello")))
    items.append(
        Item(
            "ad_event",
            run,
            AdEventRecord("prebid", "bidResponse", "S1", time.time(), bidder="ttd", cpm=0.4),
        )
    )
    store.write_batch(items)
    return sid, run


@pytest.fixture
def store(tmp_path: Path):
    s = Store(tmp_path / "w.db")
    yield s
    s.close()


def test_har_structure(store: Store) -> None:
    sid, _ = populate(store)
    har = build_har(store, sid)
    log = har["log"]
    assert log["version"] == "1.2" and log["creator"]["name"] == "WinAd"
    urls = [e["request"]["url"] for e in log["entries"]]
    assert "https://api-v2.medal.tv/feed" not in urls  # ad traffic only by default
    assert len(build_har(store, sid, include_all=True)["log"]["entries"]) == 5

    first, second = log["entries"][0], log["entries"][1]
    assert (
        first["response"]["status"] == 302
        and first["response"]["redirectURL"] == "https://b.example/pixel"
    )
    assert second["request"]["cookies"] == [
        {"name": "a", "value": "1"},
        {"name": "b", "value": "2"},
    ]
    assert [c["name"] for c in second["response"]["cookies"]] == ["c", "d"]
    assert second["response"]["content"]["encoding"] == "base64"
    assert second["response"]["httpVersion"] == "HTTP/2"
    t = second["timings"]
    assert (t["dns"], t["connect"], t["ssl"], t["send"], t["wait"]) == (4.0, 15.0, 12.0, 1.0, 58.0)
    assert all(t[k] >= 0 for k in ("send", "wait", "receive"))
    assert second["_vendor"] == "X" and second["_category"] == "identity"

    post = next(e for e in log["entries"] if e["request"]["method"] == "POST")
    assert post["request"]["postData"] == {"mimeType": "application/json", "text": '{"imp":[]}'}
    assert post["response"]["content"]["text"] == '{"seatbid":[]}'
    ws = next(e for e in log["entries"] if e["_resourceType"] == "websocket")
    assert ws["_webSocketMessages"] == [{"type": "send", "time": 2.0, "opcode": 1, "data": "hello"}]
    assert all(e["startedDateTime"].endswith("Z") for e in log["entries"])
    json.dumps(har)  # serialisable


def test_har_filters(store: Store) -> None:
    sid, _ = populate(store)
    assert [e["_vendor"] for e in build_har(store, sid, vendor="prebid")["log"]["entries"]] == [
        "Prebid Server"
    ]
    assert {
        e["_category"] for e in build_har(store, sid, category="identity")["log"]["entries"]
    } == {"identity"}


def test_tail_reports_only_new_rows(store: Store) -> None:
    populate(store)
    state = start_state(store)
    assert poll(store, state) == []
    sid, run = populate(store)
    lines = poll(store, state)
    tags = [tag for _, tag, _, _ in lines]
    assert tags.count("REQ") == 4 and "BID" in tags  # the app's own request is left out
    assert poll(store, state) == []
    assert [tag for _, tag, _, _ in poll(store, start_state(store), vendor="ttd")] == []


def test_delete_session_keeps_blobs_other_sessions_use(store: Store) -> None:
    keep, _ = populate(store)
    gone, _ = populate(store)
    store.db.execute(
        "UPDATE bodies SET blob_sha256 = ? WHERE blob_sha256 = ?", (f"sha-{keep}", f"sha-{gone}")
    )
    store.put_blob(f"sha-{gone}", b"orphan", "image/png")
    store.delete_session(gone)
    assert [s["id"] for s in store.sessions()] == [keep]
    assert (
        store.db.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 1
    )  # orphan gone, shared kept
    for table in ("ad_events", "websocket_frames"):
        assert store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1


def test_prunable_keeps_labelled_and_running(store: Store) -> None:
    now = time.time()
    old = store.begin_session("medal", None, now - 30 * 86400)
    store.end_session(old, "done", ended_at=now - 30 * 86400 + 60)
    labelled = store.begin_session("medal", "baseline", now - 30 * 86400)
    store.begin_session("medal", None, now - 3600)  # recent
    crashed = store.begin_session("medal", None, now - 20 * 86400)  # never ended, long ago
    assert store.prunable(14 * 86400, now=now) == [old, crashed]
    assert labelled in store.prunable(14 * 86400, keep_labelled=False, now=now)


def test_cli_sessions_delete_and_prune(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    db = tmp_path / "winad.db"
    recording = tmp_path / "captures" / "session-1" / "run-1-cdp.jsonl"
    recording.parent.mkdir(parents=True)
    recording.write_text("{}\n")
    outside = tmp_path / "elsewhere.jsonl"
    outside.write_text("{}\n")
    store = Store(db)
    sid, run = populate(store)
    store.end_session(sid, "test")  # `sessions delete` refuses a session with no end time
    store.db.execute("UPDATE runs SET record_path = ? WHERE id = ?", (str(recording), run))
    other, run2 = populate(store, started=time.time() - 40 * 86400)
    store.db.execute("UPDATE runs SET record_path = ? WHERE id = ?", (str(outside), run2))
    store.close()

    runner = CliRunner()
    assert "medal" in runner.invoke(app, ["sessions", "--db", str(db)]).output
    out = runner.invoke(app, ["sessions", "delete", str(sid), "--yes", "--db", str(db)])
    assert out.exit_code == 0, out.output
    assert not recording.exists()
    out = runner.invoke(app, ["prune", "--older-than", "14d", "--yes", "--db", str(db)])
    assert out.exit_code == 0 and "Deleted 1 session" in out.output
    assert outside.exists()  # never deletes files outside WinAd's captures folder
    har_file = tmp_path / "x.har"
    assert (
        runner.invoke(app, ["har", "-o", str(har_file), "--db", str(db)]).exit_code == 1
    )  # no sessions
