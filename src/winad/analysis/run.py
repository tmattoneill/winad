"""Run every parser over a stored session and write the results to the `parsed` table.

Re-runnable: a session's parsed rows are replaced, so improving a parser and running
`winad analyse` again updates old sessions too.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from winad.analysis import bids, gam, vast
from winad.core.classifier import Classifier
from winad.storage.codec import decompress
from winad.storage.db import Store

BID_CATEGORIES = ("ssp", "prebid_server")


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


def analyse_session(
    store: Store,
    session_id: int,
    classifier: Classifier | None = None,
    ad_pages: tuple[str, ...] = (),
) -> dict[str, int]:
    """Re-classify and parse a session's requests. Returns rows written per parser (and how
    many requests the current rules re-labelled, as "reclassified", and how many hook events
    got a new vendor from the bidder code map, as "ad_event_vendors")."""
    classifier = classifier or Classifier.load_default()
    reclassified = reclassify_session(store, session_id, classifier)
    revendored = resolve_ad_event_vendors(store, session_id, classifier)
    ad_context = mark_ad_context(store, session_id, ad_pages)
    rows = store.db.execute(
        """SELECT q.id, q.url, q.method, q.category, q.status, q.mime_type,
                  b.direction, b.codec, b.data
           FROM requests q
           JOIN runs r ON r.id = q.run_id
           LEFT JOIN bodies b ON b.request_row = q.id AND b.data IS NOT NULL
                AND (b.direction = 'request' OR COALESCE(b.mime_type, '') NOT LIKE 'image/%')
           WHERE r.session_id = ? AND q.kind = 'http'
           ORDER BY q.id""",
        (session_id,),
    ).fetchall()
    requests: dict[int, dict[str, Any]] = {}
    for row in rows:
        entry = requests.setdefault(
            row["id"],
            {
                "url": row["url"],
                "method": row["method"],
                "category": row["category"],
                "status": row["status"],
                "mime": row["mime_type"] or "",
                "request": None,
                "response": None,
            },
        )
        if row["direction"] and row["data"] is not None:
            entry[row["direction"]] = _text(decompress(row["data"], row["codec"]))

    out: list[tuple[int, str, int, Any]] = []
    for row_id, r in requests.items():
        out.extend(_parse_one(row_id, r, classifier))
    store.clear_parsed(session_id)
    store.replace_parsed(out)
    counts = dict(Counter(parser for _, parser, _, _ in out))
    if reclassified:
        counts["reclassified"] = reclassified
    if revendored:
        counts["ad_event_vendors"] = revendored
    if ad_context:
        counts["ad_context_marked"] = ad_context
    return counts


def _parse_one(
    row_id: int, r: dict[str, Any], classifier: Classifier
) -> list[tuple[int, str, int, Any]]:
    out: list[tuple[int, str, int, Any]] = []
    url, response = r["url"], r["response"]
    if gam.is_gam_request(url):
        out.append((row_id, "gam_request", gam.VERSION, gam.parse_gam_request(url)))
        ldjh = gam.parse_ldjh(response) if response and response.lstrip().startswith("{") else None
        if ldjh:
            out.append((row_id, "gam_response", gam.VERSION, ldjh))
    elif r["category"] in BID_CATEGORIES and r["method"] == "POST" and r["request"]:
        request = bids.parse_bid_request(r["request"], url=url)
        if request is not None:
            out.append((row_id, "bid_request", bids.VERSION, request))
            if r["status"] is not None:
                parsed = bids.parse_bid_response(
                    response, r["status"], classifier, url=url, request=r["request"]
                )
                if parsed is not None:
                    out.append((row_id, "bid_response", bids.VERSION, parsed))
    if vast.looks_like_vast(response):
        parsed_vast = vast.parse_vast(response)
        if parsed_vast is not None:
            out.append((row_id, "vast", vast.VERSION, parsed_vast))
    return out
