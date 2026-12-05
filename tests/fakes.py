"""Test doubles shared across the suite."""

from __future__ import annotations

import asyncio
from typing import Any

from winad.cdp.connection import CdpError


class FakeConn:
    """Records commands in wire order and answers them with canned results.

    - results: method -> result dict returned for that method
    - failing: methods answered with a CdpError
    - held:    methods never answered (their futures stay pending), like Chromium holding
               the enable replies of a paused page until it resumes
    """

    def __init__(
        self,
        results: dict[str, Any] | None = None,
        failing: set[str] | None = None,
        held: set[str] | None = None,
        respond: Any = None,
    ):
        self.closed = asyncio.Event()
        self.sent: list[tuple[str, dict, str | None]] = []
        self.handlers: dict[str, list] = {}
        self.results = results or {}
        self.failing = failing or set()
        self.held = held or set()
        self.futures: list[asyncio.Future] = []
        # Optional callable(method, params, session_id) -> result dict, Exception, or None
        # (None falls through to results/failing/held).
        self.respond = respond

    def on(self, method, handler):
        self.handlers.setdefault(method, []).append(handler)

    def post(self, method, params=None, session_id=None) -> asyncio.Future:
        if self.closed.is_set():
            raise ConnectionError(f"closed; cannot send {method}")
        self.sent.append((method, params or {}, session_id))
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.futures.append(future)
        answer = self.respond(method, params or {}, session_id) if self.respond else None
        if isinstance(answer, Exception):
            future.set_exception(answer)
        elif answer is not None:
            future.set_result(answer)
        elif method in self.held:
            pass
        elif method in self.failing:
            future.set_exception(CdpError(method, {"code": -32601, "message": "not found"}))
        else:
            future.set_result(self.results.get(method, {}))
        return future

    async def send(self, method, params=None, session_id=None, timeout=30.0):
        return await asyncio.wait_for(self.post(method, params, session_id), timeout)

    def emit(self, method: str, params: dict, session_id: str | None = None) -> None:
        """Deliver an event to registered handlers, as the connection's reader would."""
        for handler in self.handlers.get(method, []):
            result = handler(params, session_id)
            if asyncio.iscoroutine(result):
                asyncio.ensure_future(result)

    def methods(self, session_id: str | None = None) -> list[str]:
        return [m for m, _, sid in self.sent if sid == session_id]


class Collect:
    """Captures probe output lines."""

    def __init__(self):
        self.lines: list[tuple[str, str, str]] = []

    def line(self, tag, label, message, style=""):
        self.lines.append((tag, label, message))

    def text(self, message, style=""):
        self.lines.append(("TEXT", "", message))


def attach_event(
    session: str = "S1",
    target: str = "T1",
    type_: str = "webview",
    waiting: bool = True,
    url: str = "https://ads.example.com/",
) -> dict[str, Any]:
    return {
        "sessionId": session,
        "targetInfo": {"targetId": target, "type": type_, "url": url, "title": ""},
        "waitingForDebugger": waiting,
    }


async def settle() -> None:
    """Let done-callbacks and spawned tasks run."""
    for _ in range(5):
        await asyncio.sleep(0)
