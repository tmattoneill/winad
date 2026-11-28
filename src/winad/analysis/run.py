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


def analyse_session(
    store: Store, session_id: int, classifier: Classifier | None = None
) -> dict[str, int]:
    """Re-classify and parse a session's requests. Returns rows written per parser (and how
    many requests the current rules re-labelled, as "reclassified")."""
    classifier = classifier or Classifier.load_default()
    reclassified = reclassify_session(store, session_id, classifier)
    rows = store.db.execute(
        """SELECT q.id, q.url, q.method, q.category, q.status, q.mime_type,
                  b.direction, b.codec, b.data
           FROM requests q
           JOIN runs r ON r.id = q.run_id
           LEFT JOIN bodies b ON b.request_row = q.id AND b.data IS NOT NULL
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
        request = bids.parse_bid_request(r["request"])
        if request is not None:
            out.append((row_id, "bid_request", bids.VERSION, request))
            if r["status"] is not None:
                parsed = bids.parse_bid_response(response, r["status"], classifier)
                if parsed is not None:
                    out.append((row_id, "bid_response", bids.VERSION, parsed))
    if vast.looks_like_vast(response):
        parsed_vast = vast.parse_vast(response)
        if parsed_vast is not None:
            out.append((row_id, "vast", vast.VERSION, parsed_vast))
    return out
