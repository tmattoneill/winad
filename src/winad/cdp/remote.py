"""Turn Runtime.RemoteObject values (console arguments, exceptions) into readable text."""

from __future__ import annotations

import json
from typing import Any


def format_remote_object(obj: dict[str, Any]) -> str:
    if "value" in obj:
        value = obj["value"]
        return value if isinstance(value, str) else json.dumps(value)[:300]
    preview = obj.get("preview")
    if isinstance(preview, dict) and preview.get("properties") is not None:
        props = ", ".join(
            f"{p.get('name')}: {p.get('value', p.get('type', ''))}"
            for p in preview["properties"][:10]
        )
        more = ", …" if preview.get("overflow") else ""
        body = f"{{{props}{more}}}" if preview.get("subtype") != "array" else f"[{props}{more}]"
        return f"{obj.get('className') or ''} {body}".strip()
    return str(obj.get("description") or obj.get("unserializableValue") or obj.get("type", ""))


def format_args(args: list[dict[str, Any]]) -> str:
    """Console arguments joined the way DevTools prints them (format specifiers aside)."""
    return " ".join(format_remote_object(a) for a in args)


def top_frames(stack: dict[str, Any] | None, limit: int = 5) -> list[dict[str, Any]] | None:
    if not stack:
        return None
    frames = [
        {k: f.get(k) for k in ("functionName", "url", "lineNumber", "columnNumber")}
        for f in (stack.get("callFrames") or [])[:limit]
    ]
    return frames or None
