"""Text that SQLite and UTF-8 will accept.

Chromium can send a lone UTF-16 surrogate over CDP, for example a console string cut in the
middle of an emoji (`\\ud83d`). Python holds it fine but cannot encode it as UTF-8, so binding
it to SQLite or calling `.encode("utf-8")` raises `UnicodeEncodeError`.
"""

from __future__ import annotations

import dataclasses
from typing import Any


def utf8_safe(text: str) -> str:
    """Rejoin split surrogate pairs and replace lone surrogates with U+FFFD."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def utf8_bytes(text: str) -> bytes:
    """`text.encode("utf-8")` that never raises on lone surrogates."""
    return utf8_safe(text).encode("utf-8")


def scrub(value: Any) -> Any:
    """A copy of `value` with every string made UTF-8 safe: dataclasses, dicts, lists and
    tuples are walked; anything else is returned as it is."""
    if isinstance(value, str):
        return utf8_safe(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        changes = {f.name: scrub(getattr(value, f.name)) for f in dataclasses.fields(value)}
        return dataclasses.replace(value, **changes)
    if isinstance(value, dict):
        return {scrub(k): scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, tuple):
        return tuple(scrub(v) for v in value)
    return value
