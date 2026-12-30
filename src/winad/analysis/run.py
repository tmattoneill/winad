"""Run every parser over a stored session and write the results to the `parsed` table.

Re-runnable: a session's parsed rows are replaced, so improving a parser and running
`winad analyse` again updates old sessions too. The swap is one transaction, which also
writes `analysed_at` and `parser_versions` into `sessions.stats` (see `analyse_session`).
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Iterator
from typing import Any

from winad.analysis import bids, gam, vast
from winad.analysis.auctions import BID_RESOURCE_TYPES
from winad.core.classifier import Classifier
from winad.storage.codec import decompress
from winad.storage.db import Store

BID_CATEGORIES = ("ssp", "prebid_server")

ParsedRow = tuple[int, str, int, Any]


def _text(data: bytes | None) -> str | None:
    return data.decode("utf-8", "replace") if data is not None else None


def reclassify_session(store: Store, session_id: int, classifier: Classifier) -> int:
    """Re-apply the current vendor rules to a session's stored requests. Rules improve after a
    capture (a new bidder, a fix); vendor and category are derived from the URL, so updating
    them keeps old sessions explorable. Returns the number of rows that changed."""
    changed = []
    for row in store.db.execute(
        """SELECT q.id, q.url, q.vendor, q.category FROM requests q JOIN runs r ON r.id = q.run_id
           WHERE r.session_id = ?""",
        (session_id,),
    ):
        match = classifier.classify(row["url"])
        vendor, category = (match.vendor, match.category) if match else (None, None)
        if (vendor, category) != (row["vendor"], row["category"]):
            changed.append((vendor, category, row["id"]))
    if changed:
        with store.transaction():
            store.db.executemany(
                "UPDATE requests SET vendor = ?, category = ? WHERE id = ?", changed
            )
    return len(changed)


def resolve_ad_event_vendors(store: Store, session_id: int, classifier: Classifier) -> int:
    """Re-resolve `ad_events.vendor` from each event's bidder code with the current bidder
    code map (set at capture time, so a code mapped later stayed unresolved). Returns the
    number of rows that changed."""
    changed = []
    for row in store.db.execute(
        """SELECT e.id, e.bidder, e.vendor FROM ad_events e JOIN runs r ON r.id = e.run_id
           WHERE r.session_id = ? AND e.bidder IS NOT NULL""",
        (session_id,),
    ):
        vendor = classifier.vendor_for_code(row["bidder"])
        if vendor != row["vendor"]:
            changed.append((vendor, row["id"]))
    if changed:
        with store.transaction():
            store.db.executemany("UPDATE ad_events SET vendor = ? WHERE id = ?", changed)
    return len(changed)


def mark_ad_context(store: Store, session_id: int, ad_pages: tuple[str, ...]) -> int:
    """Set requests.ad_context from the stored target tree (the ad page and every target
    beneath it), for sessions captured before it was recorded live. Only ever sets it."""
    if not ad_pages:
        return 0
    marked = 0
    for (run_id,) in store.db.execute(
        "SELECT id FROM runs WHERE session_id = ?", (session_id,)
    ).fetchall():
        targets = store.db.execute(
            "SELECT cdp_session_id, parent_session_id, url FROM targets WHERE run_id = ?", (run_id,)
        ).fetchall()
        children: dict[str | None, list[str]] = {}
        for t in targets:
            children.setdefault(t["parent_session_id"], []).append(t["cdp_session_id"])
        tree = [
            t["cdp_session_id"] for t in targets if any(p in (t["url"] or "") for p in ad_pages)
        ]
        seen: set[str] = set()
        while tree:
            sid = tree.pop()
            if sid not in seen:
                seen.add(sid)
                tree.extend(children.get(sid, []))
        likes = " OR ".join(["document_url LIKE ? OR url LIKE ?"] * len(ad_pages))
        patterns = [f"%{p}%" for p in ad_pages for _ in (0, 1)]
        in_tree = ",".join("?" * len(seen)) or "NULL"
        cur = store.db.execute(
            f"""UPDATE requests SET ad_context = 1 WHERE run_id = ? AND ad_context = 0
                AND (cdp_session_id IN ({in_tree}) OR {likes})""",
            (run_id, *seen, *patterns),
        )
        marked += cur.rowcount
    return marked


def _requests_with_bodies(store: Store, session_id: int) -> Iterator[tuple[int, dict[str, Any]]]:
    """A session's HTTP requests, one at a time, each with the stored bodies the parsers read.

    A big session holds hundreds of megabytes of body text, so this streams: the request
    that was just parsed is dropped before the next one's bodies are decoded. The parsers read
    a request body only for a POST to a bidder, and any response that is not an image (VAST
    can come from any host, so the response text decides)."""
    categories = ",".join("?" * len(BID_CATEGORIES))
    cursor = store.db.execute(
        f"""SELECT q.id, q.url, q.method, q.category, q.status, q.mime_type, q.resource_type,
                   (EXISTS (SELECT 1 FROM bodies e WHERE e.request_row = q.id
                            AND e.direction = 'response' AND e.size = 0 AND e.sha256 IS NOT NULL
                            AND e.error IS NULL)
                    -- capture/bodies.py fetches nothing when no bytes arrived at all
                    OR (q.encoded_data_length = 0 AND q.data_length = 0)) AS empty_response,
                   b.direction, b.codec, b.data
            FROM requests q
            JOIN runs r ON r.id = q.run_id
            LEFT JOIN bodies b ON b.request_row = q.id AND b.data IS NOT NULL
                 AND ((b.direction = 'response' AND COALESCE(b.mime_type, '') NOT LIKE 'image/%')
                      OR (b.direction = 'request' AND q.method = 'POST'
                          AND q.category IN ({categories})))
            WHERE r.session_id = ? AND q.kind = 'http'
            ORDER BY q.id""",
        (*BID_CATEGORIES, session_id),
    )
    current: dict[str, Any] | None = None
    current_id = 0
    try:
        for row in cursor:
            if current is None or row["id"] != current_id:
                if current is not None:
                    yield current_id, current
                current_id = row["id"]
                current = {
                    "url": row["url"],
                    "method": row["method"],
                    "category": row["category"],
                    "status": row["status"],
                    "mime": row["mime_type"] or "",
                    "resource_type": row["resource_type"],
                    "empty_response": bool(row["empty_response"]),
                    "request": None,
                    "response": None,
                }
            if row["direction"] and row["data"] is not None:
                current[row["direction"]] = _text(decompress(row["data"], row["codec"]))
        if current is not None:
            yield current_id, current
    finally:
        cursor.close()


def analyse_session(
    store: Store,
    session_id: int,
    classifier: Classifier | None = None,
    ad_pages: tuple[str, ...] = (),
) -> dict[str, int]:
    """Re-classify and parse a session's requests. Returns rows written per parser (and how
    many requests the current rules re-labelled, as "reclassified", and how many hook events
    got a new vendor from the bidder code map, as "ad_event_vendors").

    The session's parsed rows are replaced in one transaction, which also merges
    `analysed_at` (epoch seconds) and `parser_versions` into `sessions.stats`. A reader can
    compare that stamp with the one it last saw to know the parsed rows changed."""
    classifier = classifier or Classifier.load_default()
    reclassified = reclassify_session(store, session_id, classifier)
    revendored = resolve_ad_event_vendors(store, session_id, classifier)
    ad_context = mark_ad_context(store, session_id, ad_pages)

    out: list[ParsedRow] = []
    unparsed = 0
    for row_id, r in _requests_with_bodies(store, session_id):
        if gam.is_gam_request(r["url"]):
            r["response_headers"] = _response_headers(store, row_id)
        parsed_rows, response_unread = _parse_one(row_id, r, classifier)
        out.extend(parsed_rows)
        unparsed += response_unread
    store.replace_session_parsed(
        session_id,
        out,
        {
            "analysed_at": time.time(),
            "parser_versions": {"bids": bids.VERSION, "gam": gam.VERSION, "vast": vast.VERSION},
        },
    )
    counts = dict(Counter(parser for _, parser, _, _ in out))
    if unparsed:
        counts["bid_unparsed"] = unparsed
    if reclassified:
        counts["reclassified"] = reclassified
    if revendored:
        counts["ad_event_vendors"] = revendored
    if ad_context:
        counts["ad_context_marked"] = ad_context
    return counts


def _response_headers(store: Store, row_id: int) -> dict[str, Any]:
    """A request's response headers, the raw set (ExtraInfo) over the main one."""
    merged: dict[str, Any] = {}
    rows = store.db.execute(
        "SELECT source, headers FROM headers WHERE request_row = ? AND direction = 'response'"
        " ORDER BY source = 'raw'",
        (row_id,),
    ).fetchall()
    for row in rows:
        try:
            headers = json.loads(row["headers"])
        except (TypeError, ValueError):
            continue
        if isinstance(headers, dict):
            merged.update(headers)
    return merged


def _parse_one(
    row_id: int, r: dict[str, Any], classifier: Classifier
) -> tuple[list[ParsedRow], bool]:
    """The parsed rows for one request, and whether it was a bid request whose response could
    not be read (no stored body, or not JSON), so the caller can count those."""
    out: list[ParsedRow] = []
    unread = False
    url, response = r["url"], r["response"]
    if gam.is_gam_request(url):
        out.append((row_id, "gam_request", gam.VERSION, gam.parse_gam_request(url)))
        ldjh = gam.parse_ldjh(response) if response and response.lstrip().startswith("{") else None
        served = gam.parse_served_headers(r.get("response_headers"))
        if ldjh or served:
            out.append(
                (row_id, "gam_response", gam.VERSION, {**(ldjh or {"slots": []}), "served": served})
            )
    elif r["category"] in BID_CATEGORIES:
        bid_rows, unread = _parse_bid(row_id, r, classifier)
        out.extend(bid_rows)
    if vast.looks_like_vast(response):
        parsed_vast = vast.parse_vast(response)
        if parsed_vast is not None:
            out.append((row_id, "vast", vast.VERSION, parsed_vast))
    return out, unread


def _parse_bid(
    row_id: int, r: dict[str, Any], classifier: Classifier
) -> tuple[list[ParsedRow], bool]:
    """Bid request and response rows for a request to a bidder, and whether its response
    could not be read. A POST carries its request in the body; a GET bidder carries it in the
    query string."""
    if r["method"] == "POST" and r["request"]:
        return _parse_post_bid(row_id, r, classifier)
    if r["method"] == "GET" and r["resource_type"] in BID_RESOURCE_TYPES:
        return _parse_get_bid(row_id, r, classifier)
    return [], False


def _response_text(r: dict[str, Any]) -> str | None:
    """The stored response body. A zero-length body is kept as a hash with no data, which is
    an empty answer (the bidder said no), not a missing one."""
    if r["response"] is None and r["empty_response"]:
        return ""
    return r["response"]


def _parse_post_bid(
    row_id: int, r: dict[str, Any], classifier: Classifier
) -> tuple[list[ParsedRow], bool]:
    request = bids.parse_bid_request(r["request"], url=r["url"])
    if request is None:
        return [], False
    out: list[ParsedRow] = [(row_id, "bid_request", bids.VERSION, request)]
    if r["status"] is None:
        return out, False
    parsed = bids.parse_bid_response(
        _response_text(r), r["status"], classifier, url=r["url"], request=r["request"]
    )
    if parsed is None:
        return out, 200 <= r["status"] < 300
    out.append((row_id, "bid_response", bids.VERSION, parsed))
    return out, False


def _parse_get_bid(
    row_id: int, r: dict[str, Any], classifier: Classifier
) -> tuple[list[ParsedRow], bool]:
    """Sharethrough, Sonobi, GumGum, Kargo, Yieldmo and Adform can bid over GET. The same hosts
    also take GET syncs, so only a successful fetch or XHR with a JSON answer counts as a bid
    exchange: an empty or failed GET could be a sync and says nothing about bidding."""
    status = r["status"]
    if status is None or not 200 <= status < 300:
        return [], False
    parsed = bids.parse_bid_response(_response_text(r), status, classifier, url=r["url"])
    if parsed is None:
        return [], True
    if parsed["format"] == "empty":
        return [], False
    out: list[ParsedRow] = []
    request = bids.parse_get_bid_request(r["url"])
    if request is not None:
        out.append((row_id, "bid_request", bids.VERSION, request))
    out.append((row_id, "bid_response", bids.VERSION, parsed))
    return out, False
