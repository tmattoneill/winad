"""Read CDP recordings written by `Recorder` (JSON Lines, optionally gzipped)."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any


@dataclass(frozen=True)
class RecordedMessage:
    t: float  # wall-clock seconds when the message was written
    dir: str  # "in" (from the browser) or "out" (commands we sent)
    msg: dict[str, Any]

    @property
    def is_event(self) -> bool:
        return self.dir == "in" and "method" in self.msg

    @property
    def method(self) -> str | None:
        return self.msg.get("method")

    @property
    def session_id(self) -> str | None:
        return self.msg.get("sessionId")

    @property
    def params(self) -> dict[str, Any]:
        return self.msg.get("params") or {}


def open_text(path: Path) -> IO[str]:
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open(encoding="utf-8")


def iter_recording(path: Path) -> Iterator[RecordedMessage]:
    """Yield every message in a recording, in order. Skips a truncated last line."""
    with open_text(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                continue  # the app was killed mid-write
            yield RecordedMessage(float(raw["t"]), str(raw["dir"]), raw["msg"])


def read_recording(path: Path) -> list[RecordedMessage]:
    return list(iter_recording(path))
