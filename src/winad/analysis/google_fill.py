"""Ads Google filled itself (AdX / AdSense backfill): no bid, no bidWon, but the ad's HTML is in
the GAM response.

GPT's slotRenderEnded says `isBackfill` for these. Its GAM response is the one for the same ad
unit in the same target, with the same advertiser and order IDs in its header, that finished last
before the render; each response is used once, since several slots of one unit often load
together and finish in any order. A slot whose response wasn't saved is listed without HTML. A
backfill slot whose HTML is Prebid's own rendering code shows a Prebid bid and is left out.

The advertiser isn't stated. The HTML usually holds the click destination (`adurl=`), which is
reported as that, never as an advertiser domain, and left out when it is a known ad vendor's.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
from collections import Counter
from typing import Any
from urllib.parse import unquote, urlsplit

from winad.core.classifier import Classifier
from winad.storage.codec import decompress

MAX_WAIT = 10.0  # s between a response's end and its render (under 1 s in real sessions)
_PREBID = re.compile(r"prebid-universal-creative|ucTagData|pbjs\.renderAd")
_HEX = re.compile(r"\\+(?:x|u00)([0-9a-fA-F]{2})")
_ADURL = re.compile(r"""adurl=(https?(?::|%3A)[^&"'<>\s\\]+)""", re.I)


def _unescape(text: str) -> str:
    """Undo nested JavaScript and HTML escaping, for searching only."""
    for _ in range(6):
        plain = html.unescape(_HEX.sub(lambda m: chr(int(m[1], 16)), text)).replace("\\/", "/")
        if plain == text:
            break
        text = plain
    return text


def destination(markup: str, classifier: Classifier) -> str | None:
    """The host most click URLs (`adurl=`) lead to, unless it belongs to a known ad vendor."""
    hosts: Counter[str] = Counter()
    for m in re.finditer("adurl", markup, re.I):
        found = _ADURL.search(_unescape(markup[m.start() : m.start() + 600]))
        if not found:
            continue
        try:
            host = urlsplit(unquote(found[1])).hostname
        except ValueError:
            continue
        if host and "." in host and classifier.classify(f"https://{host}/") is None:
            hosts[host] += 1
    return hosts.most_common(1)[0][0] if hosts else None


def _header_ids(fields: Any) -> set[str]:
    """The IDs in a GAM response header: advertiser, order, line item and creative, each in a
    list of its own."""
    if not isinstance(fields, list):
        return set()
    return {str(x) for f in fields if isinstance(f, list) for x in f if isinstance(x, int)}


def _responses(db: sqlite3.Connection, session_id: int) -> list[dict[str, Any]]:
    out = []
    for r in db.execute(
        """SELECT q.id, q.run_id, q.cdp_session_id, q.wall_time, q.duration_ms, b.data, b.codec
           FROM requests q JOIN runs u ON u.id = q.run_id
           JOIN bodies b ON b.request_row = q.id AND b.direction = 'response'
                         AND b.data IS NOT NULL
           WHERE u.session_id = ? AND q.host LIKE '%doubleclick.net'
             AND q.url LIKE '%/gampad/ads%' AND q.status = 200
           ORDER BY q.wall_time, q.id""",
        (session_id,),
    ):
        text = decompress(r["data"], r["codec"]).decode("utf-8", "replace")
        head, _, markup = text.partition("\n")
        try:
            units = json.loads(head)
        except ValueError:
            continue
        # One ad unit per response (all seen so far); with more, whose HTML is whose is unknown.
        if isinstance(units, dict) and len(units) == 1 and markup.strip():
            out.append(
                {
                    "row": r["id"],
                    "target": (r["run_id"], r["cdp_session_id"]),
                    "unit": next(iter(units)),
                    "ids": _header_ids(next(iter(units.values()))),
                    "end": (r["wall_time"] or 0.0) + (r["duration_ms"] or 0.0) / 1000,
                    "markup": markup,
                }
            )
    return out


def google_filled(
    db: sqlite3.Connection, session_id: int, classifier: Classifier
) -> list[dict[str, Any]]:
    """One entry per slot Google filled, with the ad's HTML, in render order."""
    responses = _responses(db, session_id)
    used: set[int] = set()
    out = []
    for e in db.execute(
        """SELECT e.run_id, e.cdp_session_id, e.ad_unit, e.size, e.wall_time, e.payload
           FROM ad_events e JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ? AND e.library = 'gpt' AND e.type = 'slotRenderEnded'
             AND e.status = 'filled' ORDER BY e.wall_time, e.id""",
        (session_id,),
    ).fetchall():
        try:
            data = (json.loads(e["payload"] or "{}") or {}).get("data") or {}
        except (ValueError, AttributeError):
            continue
        ids = {str(data[k]) for k in ("advertiserId", "campaignId") if data.get(k)}
        # Every render takes its response, so a Prebid line item's is never left for Google's.
        target = (e["run_id"], e["cdp_session_id"])
        fits = [
            r
            for r in responses
            if r["row"] not in used
            and r["target"] == target
            and r["unit"] == e["ad_unit"]
            and ids <= r["ids"]
            and 0 <= (e["wall_time"] or 0.0) - r["end"] <= MAX_WAIT
        ]
        r = max(fits, key=lambda x: x["end"]) if fits else None
        if r:
            used.add(r["row"])
        markup = r["markup"] if r else ""
        if not data.get("isBackfill") or _PREBID.search(markup):
            continue
        # With no HTML, the slot itself names the entry.
        key = markup or f"gpt slot {target} {e['ad_unit']} {e['wall_time']}"
        out.append(
            {
                "sha256": hashlib.sha256(key.encode("utf-8")).hexdigest(),
                "kind": "html",
                "source": "gam",
                "markup": markup,
                "ad_unit": e["ad_unit"],
                "size": e["size"],
                "first_seen": e["wall_time"],
                "request_row": r["row"] if r else None,
                "destination": destination(markup, classifier),
                "buyers": classifier.buyers_in(markup),
                "adomain": [],
            }
        )
    return out
