import asyncio
import json
from pathlib import Path

import pytest

from winad.cdp.connection import CdpConnection, CdpError, Recorder


class FakeTransport:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed = False

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def recv(self) -> str:
        item = await self.incoming.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        self.closed = True

    def push(self, message: dict) -> None:
        self.incoming.put_nowait(json.dumps(message))


async def _until(predicate, timeout: float = 1.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0)


def test_send_returns_result_and_routes_session() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        await conn.start()
        task = asyncio.create_task(conn.send("Network.enable", {"a": 1}, session_id="S1"))
        await _until(lambda: t.sent)
        assert t.sent[0] == {
            "id": 1,
            "method": "Network.enable",
            "params": {"a": 1},
            "sessionId": "S1",
        }
        t.push({"id": 1, "result": {"ok": True}})
        assert await task == {"ok": True}
        await conn.close()

    asyncio.run(scenario())


def test_error_response_raises_cdp_error() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        await conn.start()
        task = asyncio.create_task(conn.send("Page.enable"))
        await _until(lambda: t.sent)
        t.push({"id": 1, "error": {"code": -32601, "message": "'Page.enable' wasn't found"}})
        with pytest.raises(CdpError) as info:
            await task
        assert info.value.code == -32601
        await conn.close()

    asyncio.run(scenario())


def test_events_reach_sync_and_async_handlers() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        seen: list[tuple] = []

        def sync_handler(params, sid):
            seen.append(("sync", params["requestId"], sid))

        async def async_handler(params, sid):
            await asyncio.sleep(0)
            seen.append(("async", params["requestId"], sid))

        conn.on("Network.requestWillBeSent", sync_handler)
        conn.on("Network.requestWillBeSent", async_handler)
        await conn.start()
        t.push(
            {
                "method": "Network.requestWillBeSent",
                "params": {"requestId": "r1"},
                "sessionId": "S2",
            }
        )
        await _until(lambda: len(seen) == 2)
        assert ("sync", "r1", "S2") in seen and ("async", "r1", "S2") in seen
        await conn.close()

    asyncio.run(scenario())


def test_failing_handler_does_not_stop_reader() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        seen = []

        def bad(params, sid):
            raise RuntimeError("boom")

        conn.on("X.event", bad)
        conn.on("X.event", lambda p, s: seen.append(p["n"]))
        await conn.start()
        t.push({"method": "X.event", "params": {"n": 1}})
        t.push({"method": "X.event", "params": {"n": 2}})
        await _until(lambda: seen == [1, 2])
        await conn.close()

    asyncio.run(scenario())


def test_socket_close_fails_pending_commands() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        await conn.start()
        task = asyncio.create_task(conn.send("Runtime.evaluate"))
        await _until(lambda: t.sent)
        t.incoming.put_nowait(ConnectionError("socket gone"))
        with pytest.raises(ConnectionError, match="closed while waiting"):
            await task
        assert conn.closed.is_set()
        with pytest.raises(ConnectionError):
            await conn.send("Anything")
        await conn.close()

    asyncio.run(scenario())


def test_recorder_writes_both_directions(tmp_path: Path) -> None:
    async def scenario():
        t = FakeTransport()
        rec = Recorder(tmp_path / "cdp.jsonl")
        conn = CdpConnection(t, rec)
        await conn.start()
        task = asyncio.create_task(conn.send("Target.getTargets"))
        await _until(lambda: t.sent)
        t.push({"id": 1, "result": {"targetInfos": []}})
        await task
        await conn.close()
        rec.close()

    asyncio.run(scenario())
    lines = [json.loads(line) for line in (tmp_path / "cdp.jsonl").read_text().splitlines()]
    assert [line["dir"] for line in lines] == ["out", "in"]
    assert lines[0]["msg"]["method"] == "Target.getTargets"
    assert lines[1]["msg"]["result"] == {"targetInfos": []}


def test_recorder_never_appends_to_an_existing_recording(tmp_path: Path) -> None:
    """A new database restarts its session numbers, so `session-1/run-1-cdp.jsonl` may be an
    older database's recording. Mixing two runs in one file would corrupt both."""
    wanted = tmp_path / "session-1" / "run-1-cdp.jsonl"
    wanted.parent.mkdir()
    wanted.write_text("old recording\n")
    first, second = Recorder(wanted), Recorder(wanted)
    first.write("out", '{"id":1}')
    second.write("out", '{"id":2}')
    first.close()
    second.close()
    assert wanted.read_text() == "old recording\n"
    assert len({wanted, first.path, second.path}) == 3
    for recorder, ident in ((first, 1), (second, 2)):
        assert recorder.path.parent == wanted.parent
        assert recorder.path.read_text().count('"id"') == 1
        assert f'"id":{ident}' in recorder.path.read_text()


def test_recorder_uses_the_requested_name_when_it_is_free(tmp_path: Path) -> None:
    recorder = Recorder(tmp_path / "new" / "cdp.jsonl")
    recorder.close()
    assert recorder.path == tmp_path / "new" / "cdp.jsonl"


def test_post_puts_commands_on_the_wire_in_call_order() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        await conn.start()
        futures = [conn.post(m, session_id="S1") for m in ("A.one", "B.two", "C.three")]
        await _until(lambda: len(t.sent) == 3)
        assert [m["method"] for m in t.sent] == ["A.one", "B.two", "C.three"]
        assert [m["id"] for m in t.sent] == [1, 2, 3]
        # Replies can come back in any order.
        t.push({"id": 3, "result": {"n": 3}})
        t.push({"id": 1, "result": {"n": 1}})
        t.push({"id": 2, "error": {"code": 1, "message": "nope"}})
        assert await futures[0] == {"n": 1}
        assert await futures[2] == {"n": 3}
        with pytest.raises(CdpError):
            await futures[1]
        await conn.close()

    asyncio.run(scenario())


def test_detached_target_fails_its_pending_commands_only() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        await conn.start()
        gone = conn.post("Network.enable", session_id="S1")
        other = conn.post("Network.enable", session_id="S2")
        await _until(lambda: len(t.sent) == 2)
        t.push({"method": "Target.detachedFromTarget", "params": {"sessionId": "S1"}})
        with pytest.raises(ConnectionError, match="target detached"):
            await gone
        assert not other.done()
        t.push({"id": 2, "result": {}})
        assert await other == {}
        assert conn._pending == {}
        await conn.close()

    asyncio.run(scenario())


def test_timed_out_command_does_not_leak() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        await conn.start()
        with pytest.raises(TimeoutError):
            await conn.send("Slow.command", timeout=0.01)
        assert conn._pending == {}
        t.push({"id": 1, "result": {}})  # late reply is ignored
        await asyncio.sleep(0)
        await conn.close()

    asyncio.run(scenario())


def test_post_after_close_raises() -> None:
    async def scenario():
        t = FakeTransport()
        conn = CdpConnection(t)
        await conn.start()
        await conn.close()
        with pytest.raises(ConnectionError):
            conn.post("Anything")

    asyncio.run(scenario())
