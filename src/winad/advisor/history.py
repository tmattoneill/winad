"""The Advisor's history: list past questions, rate the answers, export the good ones.

`winad ask` appends every exchange to `<data dir>/advisor/history.jsonl` (see `loop`). Ratings
live beside it in `ratings.json`, keyed by each record's id, so the history file itself is only
ever appended to.

`export` turns rated runs into training examples for a tool-calling fine-tune: one JSON object
per line with `messages` and `tools` in the OpenAI chat format, whichever provider answered.
Each example is rebuilt from the payloads that were sent, so it holds only what a model already
saw: redacted tool results, never raw captured data.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from winad.configio import write_text_atomic
from winad.paths import data_dir

RATINGS = ("good", "bad")
RATINGS_NAME = "ratings.json"


class HistoryError(Exception):
    pass


def history_path() -> Path:
    return data_dir() / "advisor" / "history.jsonl"


def ratings_path() -> Path:
    return data_dir() / "advisor" / RATINGS_NAME


def record_id(record: dict[str, Any]) -> str:
    """A record's id: the one it was saved with, else one made from its time and question
    (records written before ids existed)."""
    if isinstance(record.get("id"), str) and record["id"]:
        return record["id"]
    seed = f"{record.get('time')}|{record.get('question')}"
    return hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:8]


def load(path: Path | None = None) -> list[dict[str, Any]]:
    """Every exchange, oldest first. Lines that aren't JSON objects are skipped."""
    path = path or history_path()
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            record["id"] = record_id(record)
            out.append(record)
    return out


def load_ratings(path: Path | None = None) -> dict[str, dict[str, Any]]:
    path = path or ratings_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HistoryError(f"Can't read {path}: {e}") from e
    return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def find(records: list[dict[str, Any]], ref: str) -> dict[str, Any]:
    """A record by id (or the start of one), by number (1 is the oldest, -1 the newest), or
    `last` for the newest."""
    ref = ref.strip()
    if ref.lower() == "last" and records:
        return records[-1]
    try:
        n = int(ref)
    except ValueError:
        n = None
    exact = [r for r in records if r["id"] == ref]
    if exact:
        return exact[-1]
    if n is not None and n != 0 and -len(records) <= n <= len(records):
        return records[n - 1] if n > 0 else records[n]
    close = [r for r in records if r["id"].startswith(ref)] if len(ref) >= 3 else []
    if len(close) == 1:
        return close[0]
    if len(close) > 1:
        raise HistoryError(f"{ref!r} matches {len(close)} exchanges; give more of the id.")
    raise HistoryError(f"No exchange {ref!r}. `winad advisor history` lists them.")


def rate(
    record: dict[str, Any],
    rating: str | None,
    note: str | None = None,
    path: Path | None = None,
) -> None:
    """Rate an exchange good or bad; None clears the rating."""
    if rating is not None and rating not in RATINGS:
        raise HistoryError(f"A rating is {' or '.join(RATINGS)}.")
    path = path or ratings_path()
    ratings = load_ratings(path)
    if rating is None:
        ratings.pop(record["id"], None)
    else:
        entry: dict[str, Any] = {"rating": rating, "at": time.time()}
        if note:
            entry["note"] = note
        ratings[record["id"]] = entry
    write_text_atomic(
        path, json.dumps(ratings, indent=1, ensure_ascii=False), backup=True, private=True
    )


# -- training examples ------------------------------------------------------------------------


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(b.get("text") or "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def _from_anthropic(body: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """An Anthropic Messages request as OpenAI chat messages and tools. Thinking blocks are
    left out: they are the provider's, and no other model can use them."""
    messages: list[dict[str, Any]] = []
    if body.get("system"):
        messages.append({"role": "system", "content": _text_of(body["system"])})
    for m in body.get("messages") or []:
        content = m.get("content")
        blocks = content if isinstance(content, list) else []
        if m.get("role") == "assistant":
            calls = [
                {
                    "id": b.get("id"),
                    "type": "function",
                    "function": {
                        "name": b.get("name"),
                        "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False),
                    },
                }
                for b in blocks
                if isinstance(b, dict) and b.get("type") == "tool_use"
            ]
            out: dict[str, Any] = {"role": "assistant", "content": _text_of(content) or None}
            if calls:
                out["tool_calls"] = calls
            messages.append(out)
            continue
        results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
        for b in results:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": b.get("tool_use_id"),
                    "content": _text_of(b.get("content")),
                }
            )
        text = _text_of(content)
        if text or not results:
            messages.append({"role": "user", "content": text})
    tools = [
        {
            "type": "function",
            "function": {
                "name": t.get("name"),
                "description": t.get("description"),
                "parameters": t.get("input_schema") or {},
            },
        }
        for t in body.get("tools") or []
        if isinstance(t, dict)
    ]
    return messages, tools


def training_example(record: dict[str, Any]) -> dict[str, Any] | None:
    """One exchange as a chat with tool calls, ending in the answer. None when the exchange
    can't teach anything: no answer, a refusal, or no payload kept."""
    if record.get("stop") != "answered" or not (record.get("text") or "").strip():
        return None
    sent = [s for s in record.get("sent") or [] if isinstance(s, dict)]
    body = sent[-1].get("body") if sent else None
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        return None
    if "system" in body or str(sent[-1].get("url") or "").endswith("/messages"):
        messages, tools = _from_anthropic(body)
    else:
        messages = [m for m in body["messages"] if isinstance(m, dict)]
        tools = [t for t in body.get("tools") or [] if isinstance(t, dict)]
    messages = [*messages, {"role": "assistant", "content": record["text"].strip()}]
    return {
        "id": record["id"],
        "messages": messages,
        "tools": tools,
        "meta": {"model": record.get("model"), "provider": record.get("provider")},
    }


def export(
    out: Path,
    *,
    rating: str = "good",
    history: Path | None = None,
    ratings: Path | None = None,
) -> tuple[int, int]:
    """Write the exchanges with this rating as training examples, one JSON object per line.
    Returns (written, skipped): skipped ones had the rating but no usable answer."""
    if rating not in RATINGS:
        raise HistoryError(f"A rating is {' or '.join(RATINGS)}.")
    rated = load_ratings(ratings)
    lines = []
    skipped = 0
    for record in load(history):
        if (rated.get(record["id"]) or {}).get("rating") != rating:
            continue
        example = training_example(record)
        if example is None:
            skipped += 1
        else:
            lines.append(json.dumps(example, ensure_ascii=False))
    write_text_atomic(out, "".join(line + "\n" for line in lines), backup=False, private=True)
    return len(lines), skipped
