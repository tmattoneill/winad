"""Creatives for the UI: what `winad creatives` answers, joined to bids and advertisers.

Read-only helpers for `api/routes/creatives.py`. The lists come from `analysis/creatives.py`
(images from `blobs` via `bodies`, HTML and VAST markup inside parsed bid responses, video
media named in VAST), run over a read-only connection.

How an image is joined to a bid (`join`: markup, frame, likely or none) is in
`creative_joins.py`. An image one or more bids drew lists them in `markup_ids`, winners first;
`markup_id` is the first, whose bidder, advertiser and price the image shows.

A joined bid gives the bidder (PBS seat or the bid response's vendor), advertiser domains
(adomain), creative id, price and DSP (buyers recognised from hosts in the markup). Where a
Prebid hook bidResponse or bidWon carries the same creative id, its bidder code and CPM win
over the parsed network values (spec section 3: hook values first). Markup is returned as
text for display only: never rendered.

`won` counts the Prebid bidWon events matched to this exact bid, never by creative id alone
(one creative id spans many bids). A win is matched, most certain first, by:

    bid id   the win's requestId (or adId) is the bid's impid / requestId / bidId: client
             adapters answer Prebid's own bidId. Where several bids answer it, the one with
             the win's creative id
    request  the response answers the request that sent the win's bid id, and holds its creative
             id (Vidazoo and Kueez answer with no bid id)
    PBS      Prebid Server answers the ad unit code as impid ("ad-3", or "ad-3-2" when asked
             twice): same seat, ad unit and creative id, from the win's auction if known, else
             the latest at or before the bid came back. The unit is the one bid for, which may
             not be where the ad was shown
    cache    a video win carrying only a vastUrl (Prebid cache): the VAST that URL returned
             becomes a creative of its own (kind vast, mime_type text/xml)

An image's wins are those of the markups it is joined to. So are an ad video's (kind `video`,
its file's link in `video`): analysis/video_links.py follows winning VASTs to the file played.
A creative that won shows the bidder and Prebid CPM of its own win.

Ads Google filled itself (`filled: "google"`, analysis/google_fill.py) are HTML creatives of
their own, from the GAM response: no bid, price or win, and a click `destination` instead of an
advertiser domain. Images no bid explains are then joined to them by the same evidence.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from typing import Any, cast

from winad.analysis import creatives as cr
from winad.analysis.google_fill import google_filled
from winad.analysis.video_links import link_videos
from winad.api.creative_joins import AD_SIZES, Joiner, Sighting, one_off_frames
from winad.core.classifier import Classifier
from winad.storage.codec import decompress
from winad.storage.db import Store

GROUPS = ("advertiser", "bidder", "size", "none")
MARKUP_CAP = 256 * 1024  # characters of markup sent to the browser


class _ReadOnlyStore:
    """The two `Store` members analysis/creatives.py uses, over a read-only connection."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def parsed(self, session_id: int, parser: str | None = None) -> list[dict[str, Any]]:
        where = ["r.session_id = ?"]
        args: list[Any] = [session_id]
        if parser:
            where.append("p.parser = ?")
            args.append(parser)
        rows = self.db.execute(
            f"""SELECT p.request_row, p.parser, p.version, p.data, q.vendor, q.category, q.host,
                   q.url, q.status, q.wall_time, q.duration_ms, q.cdp_session_id, q.ad_context
                FROM parsed p JOIN requests q ON q.id = p.request_row JOIN runs r ON r.id = q.run_id
                WHERE {" AND ".join(where)} ORDER BY q.wall_time, q.id""",
            args,
        ).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]


def _store(db: sqlite3.Connection) -> Store:
    # analysis/creatives.py only reads `store.db` and `store.parsed`; it never writes.
    return cast(Store, _ReadOnlyStore(db))


def _hook_bids(db: sqlite3.Connection, session_id: int) -> dict[str, dict[str, Any]]:
    """Prebid hook bidResponse / bidWon events by creative id."""
    out: dict[str, dict[str, Any]] = {}
    rows = db.execute(
        """SELECT e.type, e.bidder, e.cpm, e.currency, e.size, e.ad_unit, e.auction_id,
                  e.wall_time, e.payload
           FROM ad_events e JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ? AND e.type IN ('bidResponse', 'bidWon')
           ORDER BY e.wall_time, e.id""",
        (session_id,),
    ).fetchall()
    for r in rows:
        try:
            data = (json.loads(r["payload"] or "{}") or {}).get("data") or {}
        except (ValueError, AttributeError):
            data = {}
        crid = data.get("creativeId") if isinstance(data, dict) else None
        if not crid:
            continue
        slot = out.setdefault(
            str(crid),
            {
                "bidder": r["bidder"],
                "cpm": r["cpm"],
                "currency": r["currency"],
                "responses": 0,
                "won": 0,
                "events": [],
                "adomain": [],
            },
        )
        if r["type"] == "bidWon":
            slot["won"] += 1
            slot["cpm"], slot["currency"] = r["cpm"], r["currency"]
        else:
            slot["responses"] += 1
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        for d in (meta or {}).get("advertiserDomains") or []:
            if isinstance(d, str) and d not in slot["adomain"]:
                slot["adomain"].append(d)
        if len(slot["events"]) < 50:
            slot["events"].append(
                {
                    "type": r["type"],
                    "bidder": r["bidder"],
                    "cpm": r["cpm"],
                    "currency": r["currency"],
                    "size": r["size"],
                    "ad_unit": r["ad_unit"],
                    "auction_id": r["auction_id"],
                    "wall_time": r["wall_time"],
                }
            )
    return out


def _image_requests(db: sqlite3.Connection, session_id: int) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for r in db.execute(
        """SELECT b.blob_sha256 AS sha, q.id, q.run_id, q.frame_id, q.method, q.url, q.host,
                  q.status, q.wall_time, q.vendor, q.resource_type
           FROM bodies b JOIN requests q ON q.id = b.request_row JOIN runs u ON u.id = q.run_id
           WHERE u.session_id = ? AND b.blob_sha256 IS NOT NULL
           ORDER BY q.wall_time, q.id""",
        (session_id,),
    ):
        out.setdefault(r["sha"], []).append(dict(r))
    return out


def _apply_bid(
    item: dict[str, Any],
    m: dict[str, Any] | None,
    hooks: dict[str, Any],
    win: dict[str, Any] | None = None,
) -> None:
    """Fill bidder, advertiser, price and buyer fields from a markup bid and hook events."""
    if m is not None:
        item["bidder"] = m["seat"] or None
        item["buyer_seat"] = m["buyer_seat"]
        item["bid_vendor"] = m["vendor"]
        item["adomain"] = [d for d in m["adomain"] if isinstance(d, str)]
        item["crid"] = str(m["crid"]) if m["crid"] is not None else None
        item["price"], item["currency"] = m["price"], m["currency"]
        # Prebid's VAST cache holds the winning bid's Prebid CPM, not the bidder's own bid.
        item["price_source"] = "hook" if m.get("source") == "vast_cache" else "bid response"
        item["buyers"] = sorted(set(item["buyers"]) | set(m["buyers"]))
        item["markup_id"] = m["sha256"]
    crid = item.get("crid")
    hook = hooks.get(crid) if crid else None
    if hook:
        item["bidder"] = hook["bidder"] or item["bidder"]
        if hook["cpm"] is not None:
            item["price"], item["currency"] = hook["cpm"], hook["currency"]
            item["price_source"] = "hook"
        if not item["adomain"]:
            item["adomain"] = list(hook["adomain"])
    if win:  # the exact event: several bidders can offer the same creative id
        item["bidder"] = _s(win.get("bidder")) or item["bidder"]
        if win.get("cpm") is not None:
            item["price"], item["currency"] = win["cpm"], win.get("currency")
            item["price_source"] = "hook"
    item["advertiser"] = item["adomain"][0] if item["adomain"] else None


def _wins(db: sqlite3.Connection, session_id: int) -> list[dict[str, Any]]:
    """Prebid bidWon events of a session: each event's data plus its wall time as `_t`."""
    out = []
    for r in db.execute(
        """SELECT e.wall_time, e.payload FROM ad_events e JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ? AND e.type = 'bidWon' ORDER BY e.wall_time, e.id""",
        (session_id,),
    ):
        try:
            data = (json.loads(r["payload"] or "{}") or {}).get("data") or {}
        except (ValueError, AttributeError):
            data = {}
        if isinstance(data, dict):
            out.append({**data, "_t": r["wall_time"]})
    return out


def _s(value: Any) -> str | None:
    return str(value) if value is not None and str(value) else None


class _BidTrail:
    """What ties a bidWon event to the response that carried its bid: the ids each bid request
    sent, and where and when each bid first came back (Medal shows a winning video bid in
    whichever slot is free, so the win's own ad unit may not be the one bid for)."""

    def __init__(self, db: sqlite3.Connection, session_id: int):
        self.by_bid_id: dict[str, set[int]] = {}
        self.by_auction: dict[str, set[int]] = {}
        for r in db.execute(
            """SELECT p.request_row, p.data FROM parsed p JOIN requests q ON q.id = p.request_row
               JOIN runs u ON u.id = q.run_id
               WHERE u.session_id = ? AND p.parser = 'bid_request'""",
            (session_id,),
        ):
            data = json.loads(r["data"])
            for key, index in (("bid_ids", self.by_bid_id), ("auction_ids", self.by_auction)):
                for value in data.get(key) or []:
                    index.setdefault(value, set()).add(r["request_row"])
        self.answered: dict[str, tuple[float, str]] = {}
        for r in db.execute(
            """SELECT e.wall_time, json_extract(e.payload, '$.data.adId') AS ad_id,
                      json_extract(e.payload, '$.data.adUnitCode') AS unit
               FROM ad_events e JOIN runs u ON u.id = e.run_id
               WHERE u.session_id = ? AND e.type = 'bidResponse' AND json_valid(e.payload)
               ORDER BY e.wall_time, e.id""",
            (session_id,),
        ):
            if r["ad_id"] and r["unit"]:
                self.answered.setdefault(str(r["ad_id"]), (r["wall_time"] or 0.0, str(r["unit"])))


def _match_win(
    win: dict[str, Any], marks: list[dict[str, Any]], trail: _BidTrail
) -> dict[str, Any] | None:
    """The markup that won: by bid id, by the request that sent its bid id, else Prebid
    Server's (seat, ad unit, creative id)."""
    ids = {x for x in (_s(win.get("requestId")), _s(win.get("adId"))) if x}
    crid = _s(win.get("creativeId"))
    if ids:
        # Several bids can answer one bid id: the creative id tells them apart.
        own = [(m, b["crid"]) for m in marks for b in m["bids"] if b["bid_id"] in ids]
        if own:
            return next((m for m, c in own if c == crid), own[0][0])
    if not crid:
        return None
    sent = trail.by_bid_id.get(_s(win.get("requestId")) or "", set())
    found = [m for m in marks if any(b["row"] in sent and b["crid"] == crid for b in m["bids"])]
    if len(found) == 1:
        return found[0]
    bidder = _s(win.get("bidder"))
    t, unit = trail.answered.get(_s(win.get("adId")) or "", (win.get("_t"), None))
    unit = unit or _s(win.get("adUnitCode"))
    if not unit:
        return None
    auction = trail.by_auction.get(_s(win.get("auctionId")) or "", set())
    # A unit asked for twice in one call comes back as "unit" and "unit-2".
    again = re.compile(re.escape(unit) + r"-\d+")
    best: tuple[tuple[bool, bool, float], dict[str, Any]] | None = None
    for m in marks:
        for b in m["bids"]:
            if b["crid"] != crid or (bidder and b["seat"] != bidder):
                continue
            exact = b["bid_id"] == unit
            if not exact and not (b["bid_id"] and again.fullmatch(b["bid_id"])):
                continue
            bt = b["t"] or 0.0
            if t is not None and bt > t:
                continue
            rank = (b["row"] in auction, exact, bt)
            if best is None or rank > best[0]:
                best = (rank, m)
    return best[1] if best else None


def _cached_vast(
    db: sqlite3.Connection, session_id: int, win: dict[str, Any], classifier: Classifier
) -> dict[str, Any] | None:
    """A video win's VAST as fetched from its Prebid cache vastUrl, shaped like a markup."""
    url = _s(win.get("vastUrl"))
    if not url:
        return None
    row = db.execute(
        """SELECT q.id, q.vendor, q.wall_time, b.codec, b.data FROM requests q
           JOIN runs u ON u.id = q.run_id
           JOIN bodies b ON b.request_row = q.id AND b.direction = 'response'
                         AND b.data IS NOT NULL
           WHERE u.session_id = ? AND q.url = ? ORDER BY q.wall_time LIMIT 1""",
        (session_id, url),
    ).fetchone()
    if row is None:
        return None
    text = cr.text_of(decompress(row["data"], row["codec"]))
    if not text or "<VAST" not in text[:2000]:
        return None
    meta = win.get("meta") if isinstance(win.get("meta"), dict) else None
    adomain = (meta or {}).get("advertiserDomains") or []
    return {
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "kind": "vast",
        "source": "vast_cache",
        "vendor": row["vendor"],
        "seat": _s(win.get("bidder")),
        "buyer_seat": None,
        "price": win.get("cpm"),
        "currency": win.get("currency"),
        "size": _s(win.get("size")),
        "adomain": [d for d in adomain if isinstance(d, str)],
        "buyers": classifier.buyers_in(text),
        "crid": _s(win.get("creativeId")),
        "length": len(text),
        "seen": 1,
        "first_seen": row["wall_time"],
        "request_row": row["id"],
        "markup": text,
        "bids": [],
    }


def _won_times(
    db: sqlite3.Connection, session_id: int, marks: list[dict[str, Any]], classifier: Classifier
) -> tuple[dict[str, list[float]], dict[str, dict[str, Any]]]:
    """Times of the bidWon events, and the first of those events, per markup sha256. Adds the
    cached VAST of video wins to `marks`."""
    won: dict[str, list[float]] = {}
    events: dict[str, dict[str, Any]] = {}
    trail = _BidTrail(db, session_id)
    for win in _wins(db, session_id):
        m = _match_win(win, marks, trail)
        if m is None:
            cached = _cached_vast(db, session_id, win, classifier)
            if cached is not None:
                m = next((x for x in marks if x["sha256"] == cached["sha256"]), None)
                if m is None:
                    marks.append(cached)
                    m = cached
        if m is not None:
            won.setdefault(m["sha256"], []).append(win["_t"] or 0.0)
            events.setdefault(m["sha256"], win)
    return won, events


def _blank(kind: str) -> dict[str, Any]:
    return {
        "id": "",
        "kind": kind,
        "sha256": "",
        "mime_type": None,
        "width": None,
        "height": None,
        "size": None,
        "bytes": None,
        "served": 0,
        "first_seen": None,
        "hosts": [],
        "vendor": None,
        "bidder": None,
        "bid_vendor": None,
        "bidder_vendor": None,
        "buyer_seat": None,
        "buyers": [],
        "adomain": [],
        "advertiser": None,
        "price": None,
        "currency": None,
        "price_source": None,
        "crid": None,
        "won": 0,
        "join": None,
        "markup_id": None,
        "markup_ids": [],
        "request_rows": [],
        "example_url": None,
        "icon": False,
        "group": None,
        "filled": None,
        "destination": None,
        "ad_unit": None,
        "video": None,
        "has_video": False,
    }


def _join_images(
    joiner: Joiner, images: list[dict[str, Any]], requests: dict[str, list[dict[str, Any]]]
) -> dict[str, tuple[str | None, list[str]]]:
    """(join, markup ids) per image sha256: direct and frame evidence first, then "likely"."""
    out: dict[str, tuple[str | None, list[str]]] = {}
    left: dict[str, tuple[tuple[int, int] | None, list[Sighting], set[str]]] = {}
    for img in images:
        sha = img["sha256"]
        rows = requests.get(sha, [])
        size = (img["width"], img["height"]) if img["width"] and img["height"] else None
        seen: list[Sighting] = joiner.free(
            [(r["run_id"], r["frame_id"], r["wall_time"] or 0.0) for r in rows]
        )
        out[sha] = joiner.join({r["url"] for r in rows}, seen, size)
        left[sha] = (size, seen, {r["host"] for r in rows})
    for sha, (size, seen, _) in list(left.items()):
        kind, marks = out[sha]
        if kind == "frame" and size in AD_SIZES:
            marks = [m for m in marks if joiner.keeps(m, seen)]
            out[sha] = (kind if marks else None, marks)
        if marks:
            del left[sha]
    # An icon or logo joined to a bid doesn't explain it: only an ad-size image does.
    full = {i["sha256"] for i in images if (i["width"], i["height"]) in AD_SIZES}
    drawn = {m for sha, (_, marks) in out.items() if sha in full for m in marks}
    for sha, marks in joiner.likely(left, drawn).items():
        out[sha] = ("likely", marks)
    return out


def build(
    db: sqlite3.Connection, session_id: int, classifier: Classifier, *, include_icons: bool
) -> dict[str, Any]:
    """Every creative of a session (images and markup), joined, plus the raw markup texts
    (by id) for the detail endpoint."""
    store = _store(db)
    images = cr.images(store, session_id, include_icons=True)
    marks = cr.markup(store, session_id, classifier)
    media = cr.video_media(store, session_id)
    videos = cr.ad_videos(store, session_id)
    hooks = _hook_bids(db, session_id)
    won, events = _won_times(db, session_id, marks, classifier)
    by_sha = {m["sha256"]: m for m in marks}
    requests = _image_requests(db, session_id)
    filled = google_filled(db, session_id, classifier)
    google = {g["sha256"]: g for g in reversed(filled)}  # identical HTML: the first slot's
    slots = Counter(g["sha256"] for g in filled)
    named = one_off_frames(db, session_id, [*marks, *google.values()])
    joiner = Joiner(db, session_id, marks, won, named)
    joins = _join_images(joiner, images, requests)
    if google:
        left = [i for i in images if not joins[i["sha256"]][1]]
        second = Joiner(db, session_id, list(google.values()), {}, named)
        joins.update(_join_images(second, left, requests))
    items: list[dict[str, Any]] = []
    icons_hidden = 0
    for img in images:
        if img["icon"] and not include_icons:
            icons_hidden += 1
            continue
        item = _blank("image")
        rows = requests.get(img["sha256"], [])
        w, h = img["width"], img["height"]
        item.update(
            id=img["sha256"],
            sha256=img["sha256"],
            mime_type=img["mime_type"],
            width=w,
            height=h,
            size=f"{w}x{h}" if w and h else None,
            bytes=img["size"],
            served=img["seen"],
            first_seen=img["first_seen"],
            hosts=[x for x in img["hosts"] if x],
            vendor=(img["vendors"] or [None])[0],
            example_url=img["example_url"],
            icon=img["icon"],
            request_rows=[r["id"] for r in rows],
        )
        item["join"], item["markup_ids"] = joins[img["sha256"]]
        item["buyers"] = classifier.buyers_in(" ".join(r["url"] for r in rows))
        first = item["markup_ids"][0] if item["markup_ids"] else None
        if first in google:
            _apply_google(item, google[first])
            item["markup_id"] = first
            if len({google[m]["destination"] for m in item["markup_ids"]}) > 1:
                # A badge or logo several advertisers' ads drew belongs to none of them.
                item["destination"] = item["advertiser"] = None
        elif len({tuple(by_sha[m]["adomain"][:1]) for m in item["markup_ids"]}) > 1:
            pass  # likewise: no one bid's bidder, advertiser or price
        else:
            _apply_bid(item, by_sha[first] if first else None, hooks, events.get(first or ""))
        item["won"] = sum(len(won.get(m, [])) for m in item["markup_ids"])
        items.append(item)
    links = link_videos(store, session_id, [m for m in marks if m["sha256"] in won], videos)
    played = {sha for shas in links.values() for sha in shas}
    for v in videos:
        item = _blank("video")
        shas = sorted(links.get(v["url"], []), key=lambda x: min(won[x]))
        sha = hashlib.sha256(v["url"].encode("utf-8")).hexdigest()
        item.update(
            id=sha,
            sha256=sha,
            mime_type=v["type"],
            bytes=v["bytes"],
            served=max(1, sum(len(won[x]) for x in shas)),  # a replay may come from cache
            first_seen=v["first_seen"],
            hosts=[v["host"]] if v["host"] else [],
            vendor=v["vendor"],
            example_url=v["url"],
            request_rows=v["request_rows"],
            video={k: x for k, x in v.items() if k not in ("keys", "request_rows")},
            join="vast" if shas else None,
            markup_ids=shas,
        )
        _apply_bid(
            item, by_sha[shas[0]] if shas else None, hooks, events[shas[0]] if shas else None
        )
        item["adomain"] = list(
            dict.fromkeys(d for x in shas for d in by_sha[x]["adomain"] if isinstance(d, str))
        )
        item["advertiser"] = next(iter(item["adomain"]), None) or v["advertiser"]
        item["won"] = sum(len(won[x]) for x in shas)
        items.append(item)
    texts: dict[str, dict[str, Any]] = {}
    for m in marks:
        item = _blank(m["kind"])
        item.update(
            id=m["sha256"],
            sha256=m["sha256"],
            mime_type="text/uri-list"
            if m["source"] == "vast_url"
            else "text/xml"
            if m["kind"] == "vast"
            else "text/html",
            size=m["size"],
            bytes=m["length"],
            served=m["seen"],
            first_seen=m["first_seen"],
            vendor=m["vendor"],
            request_rows=[m["request_row"]],
            join="bid",
        )
        if m["size"] and "x" in m["size"]:
            a, _, b = m["size"].partition("x")
            item["width"] = int(a) if a.isascii() and a.isdigit() else None
            item["height"] = int(b) if b.isascii() and b.isdigit() else None
        item["has_video"] = m["sha256"] in played
        _apply_bid(item, m, hooks, events.get(m["sha256"]))
        item["won"] = len(won.get(m["sha256"], []))
        item["markup_id"] = None
        items.append(item)
        texts[m["sha256"]] = m
    for g in google.values():
        item = _blank("html")
        item.update(
            id=g["sha256"],
            sha256=g["sha256"],
            mime_type="text/html",
            size=g["size"],
            bytes=len(g["markup"]) if g["markup"] else None,
            served=slots[g["sha256"]],
            first_seen=g["first_seen"],
            vendor="Google Ad Manager",
            request_rows=[g["request_row"]] if g["request_row"] else [],
            join="gam" if g["markup"] else None,
        )
        _apply_google(item, g)
        items.append(item)
        if g["markup"]:
            texts[g["sha256"]] = g
    for item in items:
        # No bidder code (a client bid: the bidder is the response's own vendor, e.g. Index
        # Exchange, whose seat is a buyer seat): the bid's vendor is the bidder.
        item["bidder_vendor"] = _bidder_vendor(classifier, item["bidder"]) or (
            item["bid_vendor"] if not item["bidder"] else None
        )
    return {
        "items": items,
        "texts": texts,
        "hooks": hooks,
        "video_media": media,
        "icons_hidden": icons_hidden,
    }


def _apply_google(item: dict[str, Any], g: dict[str, Any]) -> None:
    item["filled"] = "google"
    item["ad_unit"] = g["ad_unit"]
    item["destination"] = g["destination"]
    item["advertiser"] = g["destination"]  # groups the cards; `adomain` stays empty
    item["buyers"] = sorted(set(item["buyers"]) | set(g["buyers"]))


def _bidder_vendor(classifier: Classifier, code: str | None) -> str | None:
    """The vendor behind a bidder code or PBS seat; "rubicon_s2s" is Rubicon's server-side
    alias, so the suffix is tried off too. None when the code is unknown (no guess)."""
    if not code:
        return None
    return classifier.vendor_for_code(code) or (
        classifier.vendor_for_code(code.removesuffix("_s2s")) if code.endswith("_s2s") else None
    )


def _group_value(item: dict[str, Any], group: str) -> str:
    if group == "advertiser":
        return item["advertiser"] or "unknown advertiser"
    if group == "bidder":
        return item["bidder_vendor"] or item["bidder"] or item["vendor"] or "unknown bidder"
    if group == "size":
        return item["size"] or "unknown size"
    return ""


def grouped(items: list[dict[str, Any]], group: str) -> list[dict[str, Any]]:
    """Set each item's `group` and order items by group (most served first), then by times
    served. Returns the group summaries."""
    if group == "none":
        items.sort(key=lambda i: (-i["served"], i["first_seen"] or 0))
        return []
    summary: dict[str, dict[str, Any]] = {}
    for item in items:
        key = _group_value(item, group)
        item["group"] = key
        g = summary.setdefault(key, {"key": key, "count": 0, "served": 0, "unknown": False})
        g["count"] += 1
        g["served"] += item["served"]
        g["unknown"] = key.startswith("unknown ")
    order = sorted(summary.values(), key=lambda g: (g["unknown"], -g["served"], g["key"]))
    rank = {g["key"]: i for i, g in enumerate(order)}
    items.sort(key=lambda i: (rank[i["group"]], -i["served"], i["first_seen"] or 0))
    return order
