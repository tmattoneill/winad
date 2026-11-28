"""Feed a recorded CDP session through the same code that handles a live one.

`ReplayConnection` has the surface the session manager and collectors use (`on`, `post`,
`send`, `closed`). It delivers the recorded browser events in order and answers our commands
from the recording where it can (matching method, session and requestId), else with `{}`.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections import defaultdict, deque
from collections.abc import Iterable
from typing import Any

from winad.cdp.connection import CdpError, EventHandler
from winad.cdp.recording import RecordedMessage

log = logging.getLogger(__name__)

_ReplyKey = tuple[str, str | None, str | None]


def _reply_key(method: str, session_id: str | None, params: dict[str, Any]) -> _ReplyKey:
    return (method, session_id, params.get("requestId"))


class ReplayConnection:
    def __init__(self, messages: Iterable[RecordedMessage]):
        self.messages = list(messages)
        self.closed = asyncio.Event()
        self.sent: list[tuple[str, dict[str, Any], str | None]] = []
        self.now = self.messages[0].t if self.messages else 0.0
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._tasks: set[asyncio.Future[Any]] = set()
        self._replies: dict[_ReplyKey, deque[dict[str, Any]]] = defaultdict(deque)
        self._index_replies()

    def _index_replies(self) -> None:
        commands: dict[int, _ReplyKey] = {}
        for m in self.messages:
            if m.dir == "out" and "id" in m.msg:
                commands[m.msg["id"]] = _reply_key(m.msg["method"], m.session_id, m.params)
            elif m.dir == "in" and "id" in m.msg and m.msg["id"] in commands:
                self._replies[commands.pop(m.msg["id"])].append(m.msg)

    # -- the Connection surface -------------------------------------------------------

    def clock(self) -> float:
        """Recorded time of the message being replayed; pass as `clock=` to components."""
        return self.now

    def on(self, method: str, handler: EventHandler) -> None:
        self._handlers[method].append(handler)

    def post(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> asyncio.Future[dict[str, Any]]:
        if self.closed.is_set():
            raise ConnectionError(f"replay finished; cannot send {method}")
        params = params or {}
        self.sent.append((method, params, session_id))
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        queue = self._replies.get(_reply_key(method, session_id, params))
        reply = queue.popleft() if queue else {"result": {}}
        if "error" in reply:
            future.set_exception(CdpError(method, reply["error"]))
        else:
            future.set_result(reply.get("result") or {})
        return future

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        return await self.post(method, params, session_id)

    # -- driving ----------------------------------------------------------------------

    async def run(self, until: float | None = None) -> None:
        """Deliver every recorded event (up to `until` seconds in), then mark closed."""
        start = self.now
        for m in self.messages:
            if until is not None and m.t - start > until:
                break
            if not m.is_event:
                continue
            self.now = m.t
            for handler in self._handlers.get(m.method or "", ()):
                self._call(handler, m)
            # Let done-callbacks and async handlers run before the next event, as they
            # would between socket reads.
            await asyncio.sleep(0)
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self.closed.set()

    def _call(self, handler: EventHandler, m: RecordedMessage) -> None:
        try:
            result = handler(m.params, m.session_id)
        except Exception:
            log.exception("Handler for %s failed during replay", m.method)
            return
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
