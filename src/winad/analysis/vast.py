"""VAST responses: wrapper or inline, ad system, creatives, media files, tracking URLs."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from typing import Any

VERSION = 3  # v3: a DOCTYPE inside CDATA (an HTML companion) no longer rejects the VAST

# What may precede the <VAST> root: a byte-order mark, whitespace, an XML declaration,
# comments, a DOCTYPE (parse_vast then refuses it). Only the DOCTYPE piece is named, so the
# prolog can be walked piece by piece to find one.
_PROLOG_PIECE = re.compile(
    r"\ufeff|\s|<\?xml[^>]*\?>|<!--.*?-->|(?P<doctype><!DOCTYPE[^>\[]*(?:\[.*?\])?\s*>)",
    re.S | re.I,
)
_LEADING = re.compile(rf"^(?:{_PROLOG_PIECE.pattern})*", _PROLOG_PIECE.flags)


def _prolog_end(text: str) -> int:
    match = _LEADING.match(text)
    return match.end() if match else 0


def looks_like_vast(text: str | None) -> bool:
    """The document itself is VAST (not a script or page that mentions it)."""
    if not text:
        return False
    head = text[:4000]
    return head[_prolog_end(head) :].startswith("<VAST")


def _text(el: ET.Element | None) -> str | None:
    if el is None or el.text is None:
        return None
    value = el.text.strip()
    return value or None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find_all(el: ET.Element, name: str) -> list[ET.Element]:
    return [e for e in el.iter() if _local(e.tag) == name]


def _find(el: ET.Element, name: str) -> ET.Element | None:
    return next(iter(_find_all(el, name)), None)


# A VPAID ad's MediaFile is a script; the video it plays is named in AdParameters, whose format
# is the player's own (XML, JSON, ...), so video URLs are picked out of the text.
_VIDEO_URL = re.compile(
    r"""https?://[^\s"'<>\\]+?\.(?:mp4|webm|mov|m3u8|mpd)(?=[?#\s"'<>\\]|$)""", re.I
)


def _parameter_media(body: ET.Element) -> list[str]:
    urls: dict[str, None] = {}
    for el in _find_all(body, "AdParameters"):
        text = html.unescape("".join(el.itertext())).replace("\\/", "/")
        urls.update(dict.fromkeys(_VIDEO_URL.findall(text)))
    return list(urls)


def parse_vast(text: str | None) -> dict[str, Any] | None:
    if not looks_like_vast(text) or text is None:
        return None
    # Only a declaration in the prolog can define entities (expat rejects one anywhere else), so
    # that is the only place to look. A DOCTYPE inside CDATA is text: HTML companions carry one.
    # The prolog is then dropped, so the parser never sees what was refused or ignored here.
    root_start = _prolog_end(text)
    if any(piece.group("doctype") for piece in _PROLOG_PIECE.finditer(text, 0, root_start)):
        return {"error": "DOCTYPE/ENTITY in VAST; not parsed"}
    try:
        root = ET.fromstring(text[root_start:].strip())
    except ET.ParseError as exc:
        return {"error": f"XML parse error: {exc}"}
    out: dict[str, Any] = {"version": root.get("version"), "ads": [], "errors": []}
    out["errors"] = [u for u in (_text(e) for e in root.findall("Error")) if u]
    for ad in [e for e in root if _local(e.tag) == "Ad"]:
        body = next((e for e in ad if _local(e.tag) in ("InLine", "Wrapper")), None)
        if body is None:
            continue
        kind = "inline" if _local(body.tag) == "InLine" else "wrapper"
        tracking: dict[str, list[str]] = {}
        for t in _find_all(body, "Tracking"):
            url = _text(t)
            if url:
                tracking.setdefault(t.get("event") or "?", []).append(url)
        media = [
            {
                "type": m.get("type"),
                "width": m.get("width"),
                "height": m.get("height"),
                "bitrate": m.get("bitrate"),
                "delivery": m.get("delivery"),
                "url": _text(m),
            }
            for m in _find_all(body, "MediaFile")
        ]
        out["ads"].append(
            {
                "id": ad.get("id"),
                "sequence": ad.get("sequence"),
                "kind": kind,
                "ad_system": _text(_find(body, "AdSystem")),
                "ad_title": _text(_find(body, "AdTitle")),
                "advertiser": _text(_find(body, "Advertiser")),
                "wrapper_url": _text(_find(body, "VASTAdTagURI")),
                "creative_ids": [
                    c.get("id") or c.get("adId") for c in _find_all(body, "Creative") if c.get("id") or c.get("adId")
                ],
                "durations": [d for d in (_text(e) for e in _find_all(body, "Duration")) if d],
                "media_files": media,
                "parameter_media": _parameter_media(body),
                "impressions": [u for u in (_text(e) for e in _find_all(body, "Impression")) if u],
                "errors": [u for u in (_text(e) for e in _find_all(body, "Error")) if u],
                "clickthrough": _text(_find(body, "ClickThrough")),
                "tracking": tracking,
            }
        )  # fmt: skip
    out["empty"] = not out["ads"]
    return out
