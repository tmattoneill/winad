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
