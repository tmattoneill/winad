import asyncio
import gzip
import json
from pathlib import Path

import pytest

from winad.capture.reference import reference_counts
from winad.cdp.connection import CdpError
from winad.cdp.recording import RecordedMessage, read_recording
from winad.cdp.redact import check_lines
from winad.cdp.replay import ReplayConnection
from winad.cdp.sessions import RESUME, SessionManager

FIXTURES = Path(__file__).parent / "fixtures"
STARTUP = FIXTURES / "medal-startup-45s.redacted.jsonl.gz"


def ev(t: float, method: str, params: dict, session: str | None = None) -> RecordedMessage:
    msg: dict = {"method": method, "params": params}
    if session:
        msg["sessionId"] = session
    return RecordedMessage(t, "in", msg)


def attach(
    t: float, session: str, target: str, type_: str, parent: str | None = None
) -> RecordedMessage:
    params = {
        "sessionId": session,
        "targetInfo": {"targetId": target, "type": type_, "url": ""},
        "waitingForDebugger": True,
    }
    return ev(t, "Target.attachedToTarget", params, parent)


def rws(t: float, rid: str, url: str, session: str, redirect: bool = False) -> RecordedMessage:
    params: dict = {"requestId": rid, "request": {"url": url, "method": "GET"}}
    if redirect:
        params["redirectResponse"] = {"status": 302}
    return ev(t, "Network.requestWillBeSent", params, session)


def test_read_recording_plain_and_gzip(tmp_path: Path) -> None:
    lines = [
        json.dumps({"t": 1.0, "dir": "out", "msg": {"id": 1, "method": "A.b"}}),
        json.dumps({"t": 2.0, "dir": "in", "msg": {"id": 1, "result": {}}}),
        '{"t": 3.0, "dir": "in", "msg": {"method": "trunc',  # killed mid-write
    ]
    plain = tmp_path / "cdp.jsonl"
    plain.write_text("\n".join(lines), encoding="utf-8")
    packed = tmp_path / "cdp.jsonl.gz"
    with gzip.open(packed, "wt", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    for path in (plain, packed):
        messages = read_recording(path)
        assert [m.dir for m in messages] == ["out", "in"]
        assert not messages[1].is_event


def test_replay_answers_commands_from_the_recording() -> None:
    messages = [
        RecordedMessage(
            1.0,
            "out",
            {
                "id": 7,
                "method": "Network.getResponseBody",
                "params": {"requestId": "R1"},
                "sessionId": "S",
            },
        ),
        RecordedMessage(1.1, "in", {"id": 7, "result": {"body": "hello"}, "sessionId": "S"}),
        RecordedMessage(
            1.2, "out", {"id": 8, "method": "Page.enable", "params": {}, "sessionId": "S"}
        ),
        RecordedMessage(
            1.3, "in", {"id": 8, "error": {"code": -32601, "message": "nope"}, "sessionId": "S"}
        ),
    ]

    async def scenario():
        conn = ReplayConnection(messages)
        body = await conn.send("Network.getResponseBody", {"requestId": "R1"}, "S")
        other = await conn.send("Network.getResponseBody", {"requestId": "R2"}, "S")
        with pytest.raises(CdpError):
            await conn.send("Page.enable", {}, "S")
        unknown = await conn.send("Runtime.enable", {}, "S")
        return body, other, unknown

    body, other, unknown = asyncio.run(scenario())
    assert body == {"body": "hello"}
    assert other == {} and unknown == {}


def test_replay_drives_the_session_manager_with_recorded_time() -> None:
    messages = [
        attach(10.0, "P", "TP", "page"),
        attach(10.5, "C", "TC", "iframe", parent="P"),
        ev(11.0, "Target.detachedFromTarget", {"sessionId": "C"}, "P"),
    ]

    async def scenario():
        conn = ReplayConnection(messages)
        manager = SessionManager(conn, clock=conn.clock)
        manager.register()
        await conn.run()
        return conn, manager

    conn, manager = asyncio.run(scenario())
    assert conn.closed.is_set()
    assert [s.session_id for s in manager.live()] == ["P"]
    assert manager.targets["C"].parent_session == "P"
    assert manager.targets["C"].detached_at == 11.0
    assert [m for m, _, sid in conn.sent if sid == "P"][-1] == RESUME


def test_reference_counts() -> None:
    messages = [
        attach(1.0, "P", "TP", "page"),
        attach(1.1, "C", "TC", "iframe", parent="P"),
        rws(2.0, "1", "https://a.example/x", "P"),
        rws(2.1, "1", "https://b.example/y", "P", redirect=True),
        ev(2.2, "Network.loadingFinished", {"requestId": "1"}, "C"),  # finished in the child
        rws(3.0, "2", "https://c.example/z", "C"),
        ev(3.1, "Network.loadingFailed", {"requestId": "2", "errorText": "x"}, "C"),
        rws(4.0, "3", "data:image/png;base64,AA", "P"),
        rws(5.0, "4", "https://d.example/open", "P"),
        ev(5.1, "Network.responseReceived", {"requestId": "9"}, "P"),  # never requested
    ]
    counts = reference_counts(messages)
    assert counts == {
        "requests": 3,
        "hops": 4,
        "redirects": 1,
        "finished": 1,
        "failed": 1,
        "open": 1,
        "websockets": 0,
        "requests_by_target_type": {"iframe": 1, "page": 2},
        "late_terminal_events": 0,
        "reused_request_ids": 0,
        "other_request_ids": 2,
    }


def test_reference_counts_a_reused_request_id_twice() -> None:
    """Seen in the soak: renderer IDs like '10004.2' come back minutes later, in another
    iframe, for an unrelated request. Each requestWillBeSent without a redirect is new."""
    messages = [
        attach(1.0, "A", "TA", "iframe"),
        rws(2.0, "7.2", "https://a.example/x", "A"),
        ev(2.1, "Network.loadingFinished", {"requestId": "7.2"}, "A"),
        attach(900.0, "B", "TB", "iframe"),
        rws(901.0, "7.2", "https://b.example/sync", "B"),
        rws(901.1, "7.2", "https://c.example/pixel", "B", redirect=True),
        ev(901.2, "Network.loadingFinished", {"requestId": "7.2"}, "B"),
    ]
    counts = reference_counts(messages)
    assert (counts["requests"], counts["hops"], counts["redirects"]) == (2, 3, 1)
    assert (counts["finished"], counts["open"], counts["late_terminal_events"]) == (2, 0, 0)
    assert counts["reused_request_ids"] == 1


def test_reference_first_terminal_event_decides() -> None:
    """Seen live: a DNS-failed iframe navigation, then its error page 'finishes' in the child."""
    messages = [
        attach(1.0, "P", "TP", "page"),
        rws(2.0, "D", "https://t.example/min.html", "P"),
        ev(
            2.1,
            "Network.loadingFailed",
            {"requestId": "D", "errorText": "net::ERR_NAME_NOT_RESOLVED"},
            "P",
        ),
        ev(2.2, "Network.loadingFinished", {"requestId": "D"}, "C"),
    ]
    counts = reference_counts(messages)
    assert (counts["failed"], counts["finished"], counts["late_terminal_events"]) == (1, 0, 1)


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_startup_fixture_is_clean_and_replays() -> None:
    messages = read_recording(STARTUP)
    lines = [json.dumps({"t": m.t, "dir": m.dir, "msg": m.msg}) for m in messages]
    blocking = [f for f in check_lines(lines) if not f.kind.startswith("high-entropy")]
    assert blocking == []

    counts = reference_counts(messages)
    assert counts["requests"] > 500 and counts["redirects"] > 20

    async def scenario():
        conn = ReplayConnection(messages)
        manager = SessionManager(conn, clock=conn.clock)
        manager.register()
        await conn.run()
        return manager

    manager = asyncio.run(scenario())
    types = {s.type for s in manager.targets.values()}
    assert {"page", "iframe"} <= types
    # Medal's ad page is in the fixture, with its targeting redacted.
    assert any("medal.tv/ads/" in s.url and "uid=rdx" in s.url for s in manager.targets.values())
