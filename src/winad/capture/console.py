"""Console messages, uncaught exceptions and browser log entries, as records.

Everything is captured (no filtering by level or keyword): the probe filters for display,
the store keeps it all. Medal produces ~30 messages a minute, so volume is not a concern.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from typing import Any

from winad.capture.records import ConsoleRecord
from winad.cdp.remote import format_args, top_frames
from winad.cdp.sessions import Connection

log = logging.getLogger(__name__)

TEXT_CAP = 8 * 1024


def _wall(ms: Any) -> float | None:
    """Runtime and Log timestamps are milliseconds since the epoch."""
    return ms / 1000.0 if isinstance(ms, int | float) else None


def _cap(text: str) -> tuple[str, bool]:
    return (text[:TEXT_CAP], True) if len(text) > TEXT_CAP else (text, False)


class ConsoleCollector:
    def __init__(self, conn: Connection):
        self.conn = conn
        self.sinks: list[Callable[[ConsoleRecord], None]] = []
        self.counters: Counter[str] = Counter()

    def register(self) -> None:
        self.conn.on("Runtime.consoleAPICalled", self.on_console)
        self.conn.on("Runtime.exceptionThrown", self.on_exception)
        self.conn.on("Log.entryAdded", self.on_log)

    def on_console(self, p: dict[str, Any], session_id: str | None) -> None:
        text, truncated = _cap(format_args(p.get("args") or []))
        stack = top_frames(p.get("stackTrace"))
        top = (stack or [{}])[0]
        self._emit(
            ConsoleRecord(
                kind="console",
                level=p.get("type", "log"),
                text=text,
                session_id=session_id,
                wall_time=_wall(p.get("timestamp")),
                source="console-api",
                url=top.get("url"),
                line=top.get("lineNumber"),
                column=top.get("columnNumber"),
                stack=stack,
                truncated=truncated,
            )
        )

    def on_exception(self, p: dict[str, Any], session_id: str | None) -> None:
        details = p.get("exceptionDetails") or {}
        exc = details.get("exception") or {}
        # description holds "TypeError: x is undefined\n    at ..." (message plus stack).
        text, truncated = _cap(str(exc.get("description") or details.get("text") or "exception"))
        self._emit(
            ConsoleRecord(
                kind="exception",
                level="error",
                text=text,
                session_id=session_id,
                wall_time=_wall(p.get("timestamp")),
                source="javascript",
                url=details.get("url"),
                line=details.get("lineNumber"),
                column=details.get("columnNumber"),
                stack=top_frames(details.get("stackTrace")),
                truncated=truncated,
            )
        )

    def on_log(self, p: dict[str, Any], session_id: str | None) -> None:
        entry = p.get("entry") or {}
        text, truncated = _cap(str(entry.get("text", "")))
        self._emit(
            ConsoleRecord(
                kind="log",
                level=entry.get("level", "info"),
                text=text,
                session_id=session_id,
                wall_time=_wall(entry.get("timestamp")),
                source=entry.get("source"),
                url=entry.get("url"),
                line=entry.get("lineNumber"),
                stack=top_frames(entry.get("stackTrace")),
                network_request_id=entry.get("networkRequestId"),
                truncated=truncated,
            )
        )

    def _emit(self, record: ConsoleRecord) -> None:
        self.counters[f"{record.kind}_{record.level}"] += 1
        for sink in self.sinks:
            try:
                sink(record)
            except Exception:
                log.exception("Console sink failed")
