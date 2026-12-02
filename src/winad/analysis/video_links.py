"""Which bid's VAST played an ad video: follow the VAST through its wrappers to a media file.

A wrapper names the next VAST by URL, but the player changes that URL before calling it: it
fills in macros and adds parameters of its own. A request is the wrapper's call when it is for
the same host and path, every parameter of the wrapper's URL is there unchanged (macros and
nested URLs excepted), and at least one shared value is long enough to belong to one
impression. Nothing is linked by time.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlsplit

from winad.analysis.creatives import _video_key
from winad.analysis.vast import parse_vast
from winad.storage.db import Store

MIN_VALUE = 20  # characters of a parameter value that identify one impression
MAX_DOCS = 12  # VAST documents followed from one bid
_MACRO = re.compile(r"\[|\{|%%|://")

Call = tuple[tuple[str, str], dict[str, str]]


def _call(url: str) -> Call | None:
    """((host, path), parameters); Campaign Manager puts its parameters in the path, after ";"."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if not parts.hostname:
        return None
    path, _, matrix = parts.path.partition(";")
    params: dict[str, str] = {}
    for piece in [*matrix.split(";"), *parts.query.split("&")]:
        key, _, value = piece.partition("=")
        if key:
            params[key] = unquote(value)
    return (parts.hostname.lower(), path), params


def _same_call(wrapper: dict[str, str], request: dict[str, str]) -> bool:
    for key, value in wrapper.items():
        if request.get(key) != value and not _MACRO.search(value):
            return False
    return any(len(v) >= MIN_VALUE and request.get(k) == v for k, v in wrapper.items())


def link_videos(
    store: Store, session_id: int, marks: list[dict[str, Any]], videos: list[dict[str, Any]]
) -> dict[str, list[str]]:
    """Video URL (as `ad_videos` gives it) -> sha256 of the VAST markups that led to it."""
    by_key = {key: v["url"] for v in videos for key in v["keys"]}
    docs: dict[tuple[str, str], list[tuple[str, dict[str, str], dict[str, Any]]]] = {}
    first = {
        r["id"]: r["url"]
        for r in store.db.execute(
            """SELECT q.id, f.url FROM requests q JOIN runs u ON u.id = q.run_id
               JOIN requests f ON f.run_id = q.run_id AND f.request_id = q.request_id AND f.hop = 0
               WHERE u.session_id = ? AND q.hop > 0""",
            (session_id,),
        )
    }
    for p in store.parsed(session_id, "vast"):
        for url in {p["url"], first.get(p["request_row"], p["url"])}:
            call = _call(url)
            if call:
                docs.setdefault(call[0], []).append((url, call[1], p["data"]))
    out: dict[str, list[str]] = {}
    for m in marks:
        if m["kind"] != "vast":
            continue
        start = (
            {"ads": [{"wrapper_url": m["markup"]}]}
            if m["source"] == "vast_url"
            else parse_vast(m["markup"])
        )
        for url in _played(start, docs, by_key):
            out.setdefault(url, []).append(m["sha256"])
    return out


def _played(
    start: dict[str, Any] | None,
    docs: dict[tuple[str, str], list[tuple[str, dict[str, str], dict[str, Any]]]],
    by_key: dict[str, str],
) -> list[str]:
    todo, followed, found = [start or {}], 0, dict[str, None]()
    while todo and followed < MAX_DOCS:
        followed += 1
        for ad in todo.pop(0).get("ads") or []:
            media = [f.get("url") for f in ad.get("media_files") or []]
            for url in [*media, *(ad.get("parameter_media") or [])]:
                if url and _video_key(url) in by_key:
                    found[by_key[_video_key(url)]] = None
            wrapper = ad.get("wrapper_url")
            call = _call(wrapper) if wrapper else None
            if not wrapper or not call:
                continue
            same = docs.get(call[0], [])
            exact = [d for url, _, d in same if url == wrapper]
            todo += exact or [d for _, params, d in same if _same_call(call[1], params)]
    return list(found)
