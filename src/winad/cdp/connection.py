"""A small Chrome DevTools Protocol client over one websocket, in flattened session mode.

CDP is JSON messages over a websocket:
  - commands we send:    {"id": 1, "method": "Network.enable", "params": {...}, "sessionId": "..."}
  - their responses:     {"id": 1, "result": {...}}  or  {"id": 1, "error": {...}}
  - events pushed to us: {"method": "Network.requestWillBeSent", "params": {...}, "sessionId": "..."}

In flattened mode every attached target (page, webview, iframe, worker) shares this one socket
and is told apart by sessionId. Browser-level messages have no sessionId.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TextIO

log = logging.getLogger(__name__)

EventHandler = Callable[[dict[str, Any], str | None], Any]
"""Called with (params, session_id). May be a plain function or an async function."""


class CdpError(RuntimeError):
    """The browser answered a command with an error."""

    def __init__(self, method: str, error: dict[str, Any]):
        self.method = method
        self.code = error.get("code")
        self.message = error.get("message", "")
        super().__init__(f"{method} failed: {self.message} (code {self.code})")


class Transport(Protocol):
    async def send(self, text: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


def _open_new(path: Path) -> tuple[Path, TextIO]:
    """Create `path` for writing; if it exists, `name-2.ext`, `name-3.ext` and so on.
    Mode "x" fails rather than reuse a file, so two recorders can never share one."""
    candidate, attempt = path, 1
    while True:
        try:
            return candidate, candidate.open("x", encoding="utf-8")
        except FileExistsError:
            attempt += 1
            candidate = path.with_name(f"{path.stem}-{attempt}{path.suffix}")


class Recorder:
    """Writes every CDP message, both directions, to a JSON Lines file.

    These recordings become test fixtures: parsers and correlation logic can be developed
    and tested against real Medal traffic without launching Medal.
    """

    def __init__(self, path: Path):
        """Open a new file at `path`, or beside it under a numbered name if that one exists.

        It never appends. A new database restarts its session numbers, so `session-1/run-1`
        may be an older recording, and two runs in one file would corrupt both. Read the
        real location from `.path`.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self._fh = _open_new(path)

    def write(self, direction: str, raw_json: str) -> None:
        if self._fh is None:
            return
        # raw_json is already valid JSON, so embed it as-is rather than re-encoding.
        self._fh.write(f'{{"t":{time.time():.6f},"dir":"{direction}","msg":{raw_json}}}\n')

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


_CLOSED = "CDP connection closed while waiting for {}"


class CdpConnection:
    def __init__(self, transport: Transport, recorder: Recorder | None = None):
        self._transport = transport
        self._recorder = recorder
        self._next_id = 0
        # id -> (method, session id, future). Entries leave when the reply arrives, the
        # caller stops waiting, the target's session detaches, or the socket closes.
        self._pending: dict[int, tuple[str, str | None, asyncio.Future[dict[str, Any]]]] = {}
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._outgoing: asyncio.Queue[str] = asyncio.Queue()
        self._reader: asyncio.Task[None] | None = None
        self._writer: asyncio.Task[None] | None = None
        self._handler_tasks: set[asyncio.Task[Any]] = set()
        self.closed = asyncio.Event()
        self.close_reason: BaseException | None = None

    # -- public API -------------------------------------------------------------------

    def on(self, method: str, handler: EventHandler) -> None:
        """Register a handler for an event name, e.g. "Network.requestWillBeSent"."""
        self._handlers[method].append(handler)

    async def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop(), name="cdp-reader")
        self._writer = asyncio.create_task(self._write_loop(), name="cdp-writer")

    def post(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> asyncio.Future[dict[str, Any]]:
        """Queue a command without waiting; returns a future for its result.

        Messages go on the wire in exactly the order post() is called, so a burst such as
        "enable domains, then resume the target" can be sent back to back. That matters:
        Chromium answers some enable commands only after a paused target resumes, so
        awaiting each reply before resuming stalls the target until the timeout.

        The future fails with CdpError if the browser rejects the command, or with
        ConnectionError if the socket or the target's session goes away first.
        """
        if self.closed.is_set():
            raise ConnectionError(f"CDP connection is closed; cannot send {method}")
        self._next_id += 1
        msg_id = self._next_id
        message: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = (method, session_id, future)
        future.add_done_callback(lambda _f: self._pending.pop(msg_id, None))
        text = json.dumps(message, separators=(",", ":"))
        if self._recorder:
            self._recorder.write("out", text)
        self._outgoing.put_nowait(text)
        return future

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Send a command and wait for its result. Raises CdpError if the browser rejects it."""
        return await asyncio.wait_for(self.post(method, params, session_id), timeout)

    async def close(self) -> None:
        for task in (self._reader, self._writer):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        for task in list(self._handler_tasks):
            task.cancel()
        with contextlib.suppress(Exception):  # already closed by the other side
            await self._transport.close()
        self.closed.set()
        self._fail_pending(lambda _sid: True, _CLOSED)

    # -- internals --------------------------------------------------------------------

    async def _read_loop(self) -> None:
        try:
            while True:
                raw = await self._transport.recv()
                text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                if self._recorder:
                    self._recorder.write("in", text)
                try:
                    message = json.loads(text)
                except ValueError:
                    log.warning("Ignoring non-JSON CDP message: %.200s", text)
                    continue
                self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # socket closed: the app exited or the port went away
            self.close_reason = exc
            log.debug("CDP reader stopped: %r", exc)
        finally:
            self.closed.set()
            self._fail_pending(lambda _sid: True, _CLOSED)

    async def _write_loop(self) -> None:
        try:
            while True:
                text = await self._outgoing.get()
                await self._transport.send(text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.close_reason = self.close_reason or exc
            log.debug("CDP writer stopped: %r", exc)
            self.closed.set()
            self._fail_pending(lambda _sid: True, _CLOSED)

    def _fail_pending(self, which: Callable[[str | None], bool], template: str) -> None:
        for method, session_id, future in list(self._pending.values()):
            if which(session_id) and not future.done():
                future.set_exception(ConnectionError(template.format(method)))

    def _dispatch(self, message: dict[str, Any]) -> None:
        if "id" in message:
            entry = self._pending.pop(message["id"], None)
            if entry is None:
                return  # a reply to a command nobody is waiting for any more
            method, _session, future = entry
            if future.done():
                return
            if "error" in message:
                future.set_exception(CdpError(method, message["error"]))
            else:
                future.set_result(message.get("result") or {})
            return

        method = message.get("method")
        if not method:
            return
        params = message.get("params") or {}
        session_id = message.get("sessionId")
        if method == "Target.detachedFromTarget":
            # Commands still waiting on that target will never be answered.
            gone = params.get("sessionId")
            self._fail_pending(lambda sid: sid == gone, "target detached while waiting for {}")
        for handler in self._handlers.get(method, ()):
            self._run_handler(handler, method, params, session_id)

    def _run_handler(
        self, handler: EventHandler, method: str, params: dict[str, Any], session_id: str | None
    ) -> None:
        try:
            result = handler(params, session_id)
        except Exception:
            log.exception("Handler for %s failed", method)
            return
        if inspect.isawaitable(result):
            # Async handlers run as tasks so a slow handler never blocks the reader.
            task = asyncio.ensure_future(result)
            self._handler_tasks.add(task)
            task.add_done_callback(self._handler_done)

    def _handler_done(self, task: asyncio.Task[Any]) -> None:
        self._handler_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("Async CDP handler failed", exc_info=exc)


class _WebSocketTransport:
    def __init__(self, ws: Any):
        self._ws = ws

    async def send(self, text: str) -> None:
        await self._ws.send(text)

    async def recv(self) -> str | bytes:
        return await self._ws.recv()

    async def close(self) -> None:
        await self._ws.close()


async def connect(ws_url: str, recorder: Recorder | None = None) -> CdpConnection:
    """Open the browser-level DevTools websocket and start reading from it."""
    from websockets.asyncio.client import connect as ws_connect

    ws = await ws_connect(
        ws_url,
        max_size=None,  # CDP messages (bodies, big events) can be many MB
        max_queue=1024,
        ping_interval=None,  # Chromium doesn't need keepalives on a local socket
        compression=None,
        proxy=None,  # never route 127.0.0.1 through a proxy
        open_timeout=10,
    )
    conn = CdpConnection(_WebSocketTransport(ws), recorder)
    await conn.start()
    return conn
