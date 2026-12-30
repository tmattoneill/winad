"""Stitched auctions: one record per auction, joined across Prebid hooks, Prebid Server and GAM.

Computed at request time from the store (UI Phase I has no `auctions` table yet), pure and
re-runnable: `stitch_session(db, session_id)` reads, never writes.

Hook auctions (runs where the Prebid hooks reported auctions) are built from `ad_events`
grouped by `auction_id`:

    auctionInit / auctionEnd   start, end, timeout, ad units, the auctionEnd targeting snapshot
    bidRequested               who was asked (client or s2s) and when the request went out
    bidResponse                a bid (CPM, size, media, advertiser domain, DSP); after
                               auctionEnd it is a late bid
    noBid / bidTimeout         no bid; timed out (Prebid also sends noBid for timed-out bids,
                               so a timeout wins over a no-bid)
    bidRejected                rejected, with Prebid's reason
    bidWon                     a Prebid win (not a GAM impression)
    adRenderSucceeded/Failed   Prebid's render of a winning bid, by adId
    GPT slot* events           the ad server side, joined by element id: Prebid's adUnitCode
                               is the GPT slot's element id

Joins to the network (`requests`, `parsed`), each with the rule it used:

    client bidder -> bid request  same target, each row used once, in this order over all
                                  the session's auctions (ids from bids.parse_bid_request):
                                  "bid_id"       the body carries one of the bidder's
                                                 bidRequested bidIds (any vendor)
                                  "tid"          the body carries the auction id
                                                 (`source.tid`, `ortb2.source.tid`,
                                                 `auctionId`) and the row is the bidder's
                                                 vendor (Amazon APS excluded: own tid)
                                  "transaction_id"  the body carries one of the bidder's
                                                 bidRequested transactionIds (`imp[].ext.tid`,
                                                 `transactionId`: one per ad unit per
                                                 auction, shared by every bidder asked for
                                                 that unit) and the row is the bidder's
                                                 vendor. Needs hooks that keep the id
                                                 (captures from 30 Dec 2026).
                                  "vendor+time"  the bidder's vendor, starting within 1 s
                                                 after its bidRequested event, nearest first,
                                                 never a row naming another hook auction
                                  Bodies without ids fall to the time join.
    Prebid Server                 /openrtb2/auction calls of the same target carrying the
                                  auction id (join "tid"), else inside the auction's window
                                  ("time"); seats from the parsed response
                                  (`ext.responsetimemillis`, seatbid)
    GAM                           the /gampad/ads or /gampad/live/ads request (display, or
                                  video on pubads) carrying the auction's hb_adid for the ad
                                  unit ("hb_adid"), else the request for the GPT slot's
                                  path right after GPT's slotRequested ("unit+time")
    render / viewable             GPT slotRenderEnded and impressionViewable for the same
                                  element after that slotRequested

An auction the hooks only saw part of is kept, with `partial` naming what is missing
("auctionInit": a late attach; "auctionEnd": the capture stopped first). It starts at its init,
else at the first event seen; without an init its length is unknown. A whole auction has no
`partial` key.

Runs without hook auctions fall back to the timing-based grouping in `find_auctions` (a burst
of bid requests and GAM calls): every field the network can't tell is left empty and the
auction is marked `confidence: "inferred"`.

Every value carries where it came from (spec section 3): "hook", "network" or "inferred".
Bid CPMs are bids, not prices paid; a Prebid win is not an impression.
"""

from __future__ import annotations

import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from winad.analysis import gam
from winad.core.classifier import Classifier
from winad.core.money import price_chain
from winad.core.outcome import row_failed

# -- timing-based grouping (sessions without hooks; also tools/dashboard_export.py) ---------

UNCLASSIFIED = "unclassified"
BID_CATEGORIES = ("ssp", "prebid_server")
BID_RESOURCE_TYPES = ("Fetch", "XHR")  # Image/Script requests from bidders are syncs, not bids
BURST_GAP_S = 2.0  # anchors closer than this belong to the same auction
TAIL_S = 2.0  # late bid responses counted after the last anchor

# -- hook joins ---------------------------------------------------------------------------

REQUEST_LEAD_S = 0.05  # a bid request may be stamped slightly before its bidRequested event
REQUEST_WINDOW_S = 1.0  # ... and normally leaves within this after it
SAME_BIDDER_SPREAD_S = 0.15  # more requests from one bidder (one per ad unit) right after
GAM_BEFORE_SLOT_S = 0.2
GAM_AFTER_SLOT_S = 2.0
WINDOW_SLACK_S = 0.001  # widens a window cut by bisection; the exact test follows in the loop
NEXT_AUCTION_CAP_S = 60.0  # how far after auctionEnd GAM and render events may belong to it

OUTCOME_ORDER = ("won", "bid", "late", "rejected", "timeout", "no_bid", "error", "no_response")


# A GAM ad call: display (GPT), video (IMA on pubads, which the rules class as "video") and the
# live ad endpoint. All carry the auction's hb_* targeting, so all join the same way.
GAM_AD_CATEGORIES = ("ad_server", "video")
GAM_AD_PATHS = ("/gampad/ads", "/gampad/live/ads")


def _is_bid(r: Mapping[str, Any]) -> bool:
    return r["category"] in BID_CATEGORIES and r["resource_type"] in BID_RESOURCE_TYPES


def _is_gam_ad(r: Mapping[str, Any]) -> bool:
    url = r["url"] or ""
    return r["category"] in GAM_AD_CATEGORIES and any(p in url for p in GAM_AD_PATHS)


def _gam_ad_sql(alias: str) -> str:
    """`_is_gam_ad` as a SQL condition on `alias` (a `requests` row)."""
    paths = " OR ".join(f"instr({alias}.url, '{p}') > 0" for p in GAM_AD_PATHS)
    return f"{alias}.category IN {GAM_AD_CATEGORIES!r} AND ({paths})"


def _is_pbs(r: Mapping[str, Any]) -> bool:
    return "/openrtb2/auction" in (r["url"] or "")


def _is_aps(r: Mapping[str, Any]) -> bool:
    """Amazon APS (its own auction, its own ids; not a Prebid bidder's request)."""
    host = (r["host"] or _host(r["url"]) or "").lower()
    return (r["vendor"] or "").startswith("Amazon") or host.endswith("amazon-adsystem.com")


def bursts(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Bursts of bid traffic per target, from timing alone (see `find_auctions`). Each is
    {target, trigger, start, stop, rows} with `rows` every request in its window."""
    by_target: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["wall_time"] is not None:
            by_target[r["cdp_session_id"] or ""].append(r)

    out: list[dict[str, Any]] = []
    for target, rs in by_target.items():
        rs.sort(key=lambda r: r["wall_time"])
        groups: list[list[Mapping[str, Any]]] = []
        for r in rs:
            if not ((_is_bid(r) and r["method"] == "POST") or _is_gam_ad(r)):
                continue
            if groups and r["wall_time"] - groups[-1][-1]["wall_time"] <= BURST_GAP_S:
                groups[-1].append(r)
            else:
                groups.append([r])
        groups = [g for g in groups if any(_is_bid(r) and r["method"] == "POST" for r in g)]
        times = [r["wall_time"] for r in rs]
        for i, group in enumerate(groups):
            start, end = group[0]["wall_time"], group[-1]["wall_time"]
            stop = end + TAIL_S
            if i + 1 < len(groups):
                stop = min(stop, groups[i + 1][0]["wall_time"] - 1e-9)
            window = rs[bisect_left(times, start) : bisect_right(times, stop)]
            out.append(
                {
                    "target": target,
                    "trigger": "page_load" if i == 0 else "refresh",
                    "start": start,
                    "stop": stop,
                    "rows": window,
                }
            )
    out.sort(key=lambda b: b["start"])
    return out


def find_auctions(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Group bid traffic into auctions, per target, from timing alone.

    An auction is a burst of anchors (POST bid requests and GAM ad requests, each within
    BURST_GAP_S of the last) that holds at least one POST bid. Its window runs from the first
    anchor to TAIL_S after the last one (capped at the next auction), and every Fetch/XHR bid
    request inside it counts, GET included. The first auction on a target is a page_load,
    later ones are refreshes.
    """
    auctions: list[dict[str, Any]] = []
    for b in bursts(rows):
        window = b["rows"]
        bids: dict[str, dict[str, int]] = {}
        for r in window:
            if _is_bid(r):
                entry = bids.setdefault(r["vendor"] or UNCLASSIFIED, {"n": 0, "failed": 0})
                entry["n"] += 1
                entry["failed"] += _failed(r)
        auctions.append(
            {
                "target": b["target"],
                "trigger": b["trigger"],
                "start": b["start"],
                "end": max(r["wall_time"] for r in window),
                "bids": bids,
                "gam_calls": sum(_is_gam_ad(r) for r in window),
            }
        )
    return auctions


# -- loading -------------------------------------------------------------------------------

_PAYLOAD_TYPES = {
    "auctionInit",
    "auctionEnd",
    "bidRequested",
    "bidResponse",
    "bidWon",
    "bidRejected",
    "adRenderSucceeded",
    "adRenderFailed",
    "slotRequested",
    "slotRenderEnded",
    "impressionViewable",
    "slotResponseReceived",
}


def _dicts(cur: sqlite3.Cursor) -> list[dict[str, Any]]:
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def _json(text: Any) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _data(payload: Any) -> dict[str, Any]:
    """The event body: hooks send {"data": {...}} (adhooks.js)."""
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data", payload)
    return data if isinstance(data, dict) else {}


def _load(db: sqlite3.Connection, session_id: int) -> dict[str, Any]:
    events = _dicts(
        db.execute(
            """SELECT e.id, e.run_id, e.cdp_session_id, e.library, e.library_version, e.instance,
                      e.type, e.auction_id, e.ad_unit, e.bidder, e.vendor, e.cpm, e.currency,
                      e.size, e.media_type, e.source, e.time_to_respond, e.status, e.wall_time,
                      e.payload
               FROM ad_events e JOIN runs u ON u.id = e.run_id
               WHERE u.session_id = ? AND e.library IN ('prebid', 'gpt') AND e.wall_time IS NOT NULL
               ORDER BY e.wall_time, e.id""",
            (session_id,),
        )
    )
    for e in events:
        e["data"] = _data(_json(e.pop("payload"))) if e["type"] in _PAYLOAD_TYPES else {}
    requests = _dicts(
        db.execute(
            f"""SELECT q.id, q.run_id, q.cdp_session_id, q.wall_time, q.duration_ms, q.method,
                       q.url, q.host, q.resource_type, q.vendor, q.category, q.status,
                       q.outcome, q.canceled
                FROM requests q JOIN runs u ON u.id = q.run_id
                WHERE u.session_id = ? AND q.kind = 'http' AND q.wall_time IS NOT NULL
                AND (q.category IN ('ssp', 'prebid_server', 'ad_server')
                     OR ({_gam_ad_sql("q")}))
                ORDER BY q.wall_time, q.id""",
            (session_id,),
        )
    )
    parsed: dict[int, dict[str, Any]] = defaultdict(dict)
    for p in db.execute(
        """SELECT p.request_row, p.parser, p.data FROM parsed p
           JOIN requests q ON q.id = p.request_row JOIN runs u ON u.id = q.run_id
           WHERE u.session_id = ? AND p.parser IN ('bid_request', 'bid_response', 'gam_request')""",
        (session_id,),
    ):
        parsed[p[0]][p[1]] = _json(p[2])
    return {"events": events, "requests": requests, "parsed": parsed}


# -- helpers -------------------------------------------------------------------------------


def _ms(t: float | None, t0: float) -> float | None:
    return None if t is None else round((t - t0) * 1000, 1)


def _end(r: Mapping[str, Any]) -> float:
    return r["wall_time"] + (r["duration_ms"] or 0) / 1000


def _failed(r: Mapping[str, Any]) -> bool:
    return row_failed(r)


def _host(url: str | None) -> str | None:
    return urlsplit(url or "").hostname


def _req_ref(r: Mapping[str, Any], t0: float) -> dict[str, Any]:
    """A network row on the auction's time axis (opens in the drawer by `row`)."""
    return {
        "row": r["id"],
        "host": r["host"] or _host(r["url"]),
        "method": r["method"],
        "status": r["status"],
        "failed": _failed(r),
        "start_ms": _ms(r["wall_time"], t0),
        "end_ms": _ms(_end(r), t0),
        "ms": round(r["duration_ms"], 1) if r["duration_ms"] is not None else None,
        "source": "network",
    }


def _bid_from_event(e: Mapping[str, Any], t0: float, late: bool = False) -> dict[str, Any]:
    d = e["data"]
    meta = d.get("meta") if isinstance(d.get("meta"), dict) else {}
    assert isinstance(meta, dict)
    adomain = meta.get("advertiserDomains") or []
    bid: dict[str, Any] = {
        "cpm": e["cpm"],
        "currency": e["currency"],
        "size": e["size"],
        "media": e["media_type"],
        "unit": e["ad_unit"],
        "t_ms": _ms(e["wall_time"], t0),
        "ttr_ms": e["time_to_respond"],
        "ad_id": d.get("adId"),
        "adomain": adomain if isinstance(adomain, list) else [adomain],
        "dsp": meta.get("dspName") or meta.get("networkName"),
        "deal_id": d.get("dealId"),
        "creative_id": d.get("creativeId"),
        "late": late,
        "source": "hook",
        "original_cpm": _number(d.get("originalCpm")),
        "original_currency": d.get("originalCurrency"),
    }
    if d.get("requestId"):  # the bidId Prebid sent: the imp id the bidder's own bid answers
        bid["request_id"] = str(d["requestId"])
    return bid


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _network_bid(b: Mapping[str, Any]) -> dict[str, Any]:
    bid: dict[str, Any] = {
        "cpm": b.get("price"),
        "currency": b.get("currency"),
        "size": b.get("size"),
        "media": b.get("media"),
        "seat": b.get("seat"),
        "buyer_seat": b.get("buyer_seat"),
        "adomain": b.get("adomain") or [],
        "buyers": b.get("buyers") or [],
        "dsp": (b.get("buyers") or [None])[0],
        "deal_id": b.get("dealid"),
        "creative_id": b.get("crid"),
        "source": "network",
    }
    # The id the bid answers, when the stored response has one (`_pair_bid` pairs on it).
    imp_id = _imp_id(b)
    if imp_id:
        bid["bid_id"] = imp_id
    return bid


def _vendor(classifier: Classifier, code: str | None) -> str | None:
    """The vendor behind a bidder code or PBS seat; "ix_s2s" is Index Exchange too."""
    if not code:
        return None
    found = classifier.vendor_for_code(code)
    if found is None and code.endswith("_s2s"):
        found = classifier.vendor_for_code(code[:-4])
    return found


def _best(bids: list[dict[str, Any]]) -> dict[str, Any] | None:
    priced = [b for b in bids if b.get("cpm") is not None]
    return max(priced, key=lambda b: b["cpm"]) if priced else None


def _outcome_rank(outcome: str) -> int:
    return OUTCOME_ORDER.index(outcome) if outcome in OUTCOME_ORDER else len(OUTCOME_ORDER)


# -- Prebid Server ---------------------------------------------------------------------------


def _pbs_call(
    r: Mapping[str, Any],
    response: Mapping[str, Any] | None,
    t0: float,
    hook_bidders: Mapping[str, dict[str, Any]],
    classifier: Classifier,
) -> dict[str, Any]:
    """One /openrtb2/auction call and its seats. A seat named like an s2s hook bidder takes
    the hook's outcome (hook beats network, spec section 3)."""
    call = _req_ref(r, t0)
    pbs = (response or {}).get("pbs") or {}
    times = pbs.get("responsetimemillis") if isinstance(pbs.get("responsetimemillis"), dict) else {}
    errors = pbs.get("errors") if isinstance(pbs.get("errors"), dict) else {}
    assert isinstance(times, dict) and isinstance(errors, dict)
    by_seat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in (response or {}).get("bids") or []:
        by_seat[b.get("seat") or "?"].append(_network_bid(b))
    seats = []
    for seat in dict.fromkeys([*times, *by_seat]):
        if seat == "cache":  # PBS's own cache call, not a bidder
            continue
        ms = times.get(seat)
        hook = hook_bidders.get(seat)
        if hook is not None and hook["source"] != "s2s":
            hook = None
        bids = by_seat.get(seat, [])
        if hook is not None:
            outcome = hook["outcome"]
        elif bids:
            outcome = "bid"
        elif errors.get(seat):
            outcome = "error"
        else:
            outcome = "no_bid" if response is not None else "no_response"
        start = call["start_ms"]
        seats.append(
            {
                "seat": seat,
                "vendor": _vendor(classifier, seat),
                "ms": ms,
                "start_ms": start,
                "end_ms": round(start + ms, 1)
                if start is not None and isinstance(ms, int | float)
                else None,
                "outcome": outcome,
                "bids": bids,
                "hook_bid": hook["top"] if hook else None,
                "hook_bidder": hook["code"] if hook else None,
                "errors": [
                    str(x.get("message") if isinstance(x, dict) else x)[:300]
                    for x in errors.get(seat) or []
                ],
                "source": "hook" if hook else "network",
                "join": "seat" if hook else None,
            }
        )
    seats.sort(key=lambda s: (_outcome_rank(s["outcome"]), -(_seat_cpm(s) or 0), s["seat"]))
    call.update(
        {
            "seats": seats,
            "seats_called": len(seats),
            "seats_bid": sum(s["outcome"] in ("bid", "won") for s in seats),
            "parsed": response is not None,
        }
    )
    return call


def _seat_by_time(b: dict[str, Any], pbs: list[dict[str, Any]]) -> None:
    """An s2s hook bidder no PBS response names (unparsed or empty response): seat it on the
    first Prebid Server call that started within a second after its bidRequested, marked
    join "time" so the screen can say how it was placed."""
    start = b["start_ms"]
    if start is None:
        return
    calls = [
        c
        for c in pbs
        if c["start_ms"] is not None
        and -REQUEST_LEAD_S * 1000 <= c["start_ms"] - start <= REQUEST_WINDOW_S * 1000
    ]
    if not calls:
        return
    call = min(calls, key=lambda c: c["start_ms"])
    call["seats"].append(
        {
            "seat": b["code"],
            "vendor": b["vendor"],
            "ms": b["ms"],
            "start_ms": start,
            "end_ms": b["end_ms"],
            "outcome": b["outcome"],
            "bids": [],
            "hook_bid": b["top"],
            "hook_bidder": b["code"],
            "errors": [],
            "source": "hook",
            "join": "time",
        }
    )
    call["seats"].sort(key=lambda s: (_outcome_rank(s["outcome"]), -(_seat_cpm(s) or 0), s["seat"]))
    call["seats_called"] = len(call["seats"])
    call["seats_bid"] = sum(s["outcome"] in ("bid", "won") for s in call["seats"])
    b["_seated_by_time"] = True


def _seat_cpm(seat: Mapping[str, Any]) -> float | None:
    best = _best(([seat["hook_bid"]] if seat["hook_bid"] else []) + seat["bids"])
    return best["cpm"] if best else None


# -- prices: the bidder's bid beside the Prebid CPM (spec section 3) -----------------------

# A Prebid CPM within this share of the bidder's bid is the bidder's bid, rounded.
SAME_PRICE_TOLERANCE = 0.005


def _imp_id(network_bid: Mapping[str, Any]) -> str | None:
    """The id a bidder's own bid answers (OpenRTB `impid`, stored by bids.py as `bid_id`)."""
    found = network_bid.get("bid_id") or network_bid.get("impid")
    return str(found) if found else None


def _pair_bid(
    bid: Mapping[str, Any], network: list[dict[str, Any]], via: str = "bidder"
) -> dict[str, Any] | None:
    """The network bid a hook bid came from. The id it answers comes first: Prebid's
    `requestId` is the imp id of a client adapter's request, and a Prebid Server response
    names its imps by ad unit code (`via` "pbs"). An id that matches nothing proves little,
    so then: same creative id where both sides have one, else same size, else the only bid.
    The closest price decides only among bids the rules above leave tied. None when nothing
    pairs safely (better no "bidder's bid" than the wrong one)."""
    priced = [n for n in network if n.get("cpm") is not None]
    ids = {str(x) for x in (bid.get("request_id"), bid.get("unit") if via == "pbs" else None) if x}
    group = [n for n in priced if _imp_id(n) in ids] or _same_creative_or_size(bid, priced)
    if not group or bid.get("cpm") is None:
        return None
    return min(group, key=lambda n: abs(float(n["cpm"]) - float(bid["cpm"])))


def _same_creative_or_size(
    bid: Mapping[str, Any], priced: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The bids that could be this one when no id says so."""
    crid = bid.get("creative_id")
    if crid is not None and any(n.get("creative_id") is not None for n in priced):
        return [n for n in priced if str(n.get("creative_id")) == str(crid)]
    if bid.get("size") and any(n.get("size") for n in priced):
        return [n for n in priced if n.get("size") == bid["size"]]
    return priced if len(priced) == 1 else []


def price_step(
    bidder_cpm: float, bidder_cur: str | None, prebid_cpm: float, prebid_cur: str | None
) -> dict[str, Any]:
    """How the Prebid CPM relates to the bidder's bid: "same" (within 0.5%), "adjusted" (same
    currency, `pct` = the change Prebid made), "converted" (currencies differ), or "unclear"
    (a currency is missing and the prices differ)."""
    close = bidder_cpm > 0 and abs(prebid_cpm / bidder_cpm - 1) <= SAME_PRICE_TOLERANCE
    a, b = (bidder_cur or "").upper(), (prebid_cur or "").upper()
    if a and b and a != b:
        return {"kind": "converted", "pct": None}
    if close or bidder_cpm == prebid_cpm:
        return {"kind": "same", "pct": None}
    if not (a and b) or bidder_cpm <= 0:
        return {"kind": "unclear", "pct": None}
    return {"kind": "adjusted", "pct": round((prebid_cpm / bidder_cpm - 1) * 100, 1)}


def _price_bids(bidder: dict[str, Any], network: list[dict[str, Any]], via: str) -> None:
    """Give each of the bidder's hook bids its `bidder_bid` and `price_step`, in place (the
    same dicts are the seat's `hook_bid` and the unit's winner, so they all show it)."""
    for bid in bidder["bids"]:
        net = _pair_bid(bid, network, via)
        if net is not None:
            bidder_bid = {"cpm": net["cpm"], "currency": net["currency"], "via": via}
        elif bid.get("original_cpm") is not None:
            cur = bid.get("original_currency") or bid.get("currency")
            bidder_bid = {"cpm": bid["original_cpm"], "currency": cur, "via": "prebid_original"}
        else:
            bid["bidder_bid"] = bid["price_step"] = None
            continue
        bid["bidder_bid"] = bidder_bid
        bid["price_step"] = (
            price_step(bidder_bid["cpm"], bidder_bid["currency"], bid["cpm"], bid["currency"])
            if bid["cpm"] is not None
            else None
        )


def price_pairs(auctions: Iterable[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Every hook bid with a bidder's bid beside it, by bidder code: what the `bid.adjusted`
    and `bid.price_mismatch` findings read."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in auctions:
        if a["confidence"] != "hook":
            continue
        for b in a["bidders"]:
            for bid in b["bids"]:
                if bid.get("price_step"):
                    out[b["code"]].append(
                        {**bid, "vendor": b["vendor"], "auction_id": a["id"], "code": b["code"]}
                    )
    return out


# -- hook auctions ---------------------------------------------------------------------------


def _time_order(row: Mapping[str, Any]) -> tuple[float, int]:
    """The order `_load` asks SQL for: by time, ties by row id."""
    return row["wall_time"], row["id"]


class _Timeline:
    """Rows in time order beside their times, so a window of time is a slice found by
    bisection: a join reads the rows near one auction, not every row of the page from the
    start of the session."""

    def __init__(self, rows: list[dict[str, Any]]):
        self.rows = rows
        self.times = [r["wall_time"] for r in rows]

    def between(self, low: float, high: float) -> list[dict[str, Any]]:
        """Rows with low <= wall_time <= high, in time order."""
        return self.rows[bisect_left(self.times, low) : bisect_right(self.times, high)]


_NOTHING = _Timeline([])


class _Index:
    """GPT events and network rows looked up by target, and by time within it. `_load` hands
    them over in time order; they are sorted again here (a no-op when they already are) so the
    bisection never depends on the caller."""

    def __init__(self, data: dict[str, Any]):
        gpt: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for e in sorted((e for e in data["events"] if e["library"] == "gpt"), key=_time_order):
            if e["type"] in ("slotRequested", "slotRenderEnded", "impressionViewable"):
                element = e["data"].get("elementId")
                if element:
                    gpt[(e["cdp_session_id"] or "", element)].append(e)
        self.gpt = {key: _Timeline(es) for key, es in gpt.items()}
        requests = sorted(data["requests"], key=_time_order)
        by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
        gam_by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in requests:
            by_target[r["cdp_session_id"] or ""].append(r)
            if _is_gam_ad(r):
                gam_by_target[r["cdp_session_id"] or ""].append(r)
        self.requests = {target: _Timeline(rs) for target, rs in by_target.items()}
        self.gam_ads = {target: _Timeline(rs) for target, rs in gam_by_target.items()}
        self.parsed = data["parsed"]
        self.claimed: set[int] = set()
        # Prebid ids from parsed bid requests (bids.parse_bid_request v3), by target. Amazon
        # APS rows are left out: its source.tid is its own, not Prebid's auctionId.
        self.by_tid: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.pbs_by_tid: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.by_bid_id: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.by_txn: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.row_tids: dict[int, set[str]] = {}
        for r in requests:
            req = self.parsed.get(r["id"], {}).get("bid_request")
            if not isinstance(req, dict) or not _is_bid(r) or _is_aps(r):
                continue
            target = r["cdp_session_id"] or ""
            tids = {x for x in req.get("auction_ids") or [] if isinstance(x, str)}
            self.row_tids[r["id"]] = tids
            for tid in tids:
                (self.pbs_by_tid if _is_pbs(r) else self.by_tid)[(target, tid)].append(r)
            if not _is_pbs(r):
                for bid_id in dict.fromkeys(req.get("bid_ids") or []):
                    if isinstance(bid_id, str):
                        self.by_bid_id[(target, bid_id)].append(r)
                for txn in dict.fromkeys(req.get("transaction_ids") or []):
                    if isinstance(txn, str):
                        self.by_txn[(target, txn)].append(r)

    def requests_between(self, target: str, low: float, high: float) -> list[dict[str, Any]]:
        """The page's requests with low <= wall_time <= high, in time order."""
        return self.requests.get(target, _NOTHING).between(low, high)

    def gam_ads_between(self, target: str, low: float, high: float) -> list[dict[str, Any]]:
        """The same, only the /gampad/ads calls."""
        return self.gam_ads.get(target, _NOTHING).between(low, high)

    def foreign(self, r: Mapping[str, Any], aid: str, known: set[str]) -> bool:
        """The row names another hook auction's id: the time join must not take it."""
        tids = self.row_tids.get(r["id"]) or set()
        return aid not in tids and bool(tids & known)

    def gam(self, r: Mapping[str, Any]) -> dict[str, Any]:
        """The parsed GAM request (parsed now if `winad analyse` has not run on it)."""
        return self.parsed.get(r["id"], {}).get("gam_request") or gam.parse_gam_request(r["url"])


def _new_auction(aid: str, e: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": aid,
        "run_id": e["run_id"],
        "target": e["cdp_session_id"] or "",
        "instance": e["instance"],
        "version": e["library_version"],
        "first": e,  # events come in time order: where an auction that missed its init starts
        "init": None,
        "end": None,
        "units": {},
        "bidders": {},
        "wins": [],
        "renders": [],
    }


def _bidder(a: dict[str, Any], code: str, e: Mapping[str, Any]) -> dict[str, Any]:
    b = a["bidders"].get(code)
    if b is None:
        b = a["bidders"][code] = {
            "code": code,
            "vendor": e["vendor"],
            "source": "client",
            "requested": None,
            "units": [],
            "bid_ids": [],
            "txn_ids": [],
            "bids": [],
            "no_bids": [],
            "timeouts": [],
            "rejected": [],
        }
    return b


def _collect(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    auctions: dict[str, dict[str, Any]] = {}
    ad_ids: dict[str, str] = {}
    pending_renders: list[dict[str, Any]] = []
    for e in events:
        if e["library"] != "prebid":
            continue
        d = e["data"]
        typ = e["type"]
        if typ in ("adRenderSucceeded", "adRenderFailed"):
            pending_renders.append(e)
            continue
        aid = e["auction_id"]
        if not aid:
            continue
        a = auctions.get(aid)
        if a is None:
            a = auctions[aid] = _new_auction(aid, e)
        if typ == "auctionInit":
            a["init"] = e
            for u in d.get("adUnits") or []:
                if not isinstance(u, dict) or not u.get("code"):
                    continue
                unit = a["units"].setdefault(
                    u["code"], {"code": u["code"], "media_types": [], "sizes": [], "configured": []}
                )
                for mt in u.get("mediaTypes") or []:
                    if mt not in unit["media_types"]:
                        unit["media_types"].append(mt)
                for s in u.get("sizes") or []:
                    text = "x".join(str(x) for x in s) if isinstance(s, list) else str(s)
                    if text not in unit["sizes"]:
                        unit["sizes"].append(text)
                for bc in u.get("bidders") or []:
                    if bc and bc not in unit["configured"]:
                        unit["configured"].append(bc)
        elif typ == "auctionEnd":
            a["end"] = e
            for code in d.get("adUnitCodes") or []:
                a["units"].setdefault(
                    code, {"code": code, "media_types": [], "sizes": [], "configured": []}
                )
        elif typ == "bidRequested" and e["bidder"]:
            b = _bidder(a, e["bidder"], e)
            if b["requested"] is None:
                b["requested"] = e
            if d.get("source") == "s2s" or e["source"] == "s2s":
                b["source"] = "s2s"
            for x in d.get("bids") or []:
                if not isinstance(x, dict):
                    continue
                unit = x.get("adUnitCode")
                if unit and unit not in b["units"]:
                    b["units"].append(unit)
                bid_id = x.get("bidId")
                if isinstance(bid_id, str) and bid_id and bid_id not in b["bid_ids"]:
                    b["bid_ids"].append(bid_id)
                txn = x.get("transactionId")
                if isinstance(txn, str) and txn and txn not in b["txn_ids"]:
                    b["txn_ids"].append(txn)
        elif typ == "bidResponse" and e["bidder"]:
            b = _bidder(a, e["bidder"], e)
            b["bids"].append(e)
            if e["source"] == "s2s":
                b["source"] = "s2s"
            if d.get("adId"):
                ad_ids[str(d["adId"])] = aid
        elif typ == "noBid" and e["bidder"]:
            _bidder(a, e["bidder"], e)["no_bids"].append(e)
        elif typ == "bidTimeout" and e["bidder"]:
            _bidder(a, e["bidder"], e)["timeouts"].append(e)
        elif typ == "bidRejected" and e["bidder"]:
            _bidder(a, e["bidder"], e)["rejected"].append(e)
        elif typ == "bidWon":
            a["wins"].append(e)
            if d.get("adId"):
                ad_ids[str(d["adId"])] = aid
    for e in pending_renders:
        d = e["data"]
        bid = d.get("bid") if isinstance(d.get("bid"), dict) else {}
        assert isinstance(bid, dict)
        ad_id = d.get("adId") or bid.get("adId")
        aid = bid.get("auctionId") or (ad_ids.get(str(ad_id)) if ad_id else None)
        if aid and aid in auctions:
            auctions[aid]["renders"].append({**e, "ad_id": str(ad_id) if ad_id else None})
    # Keep every auction the hooks saw. A late attach misses the init, a capture stopped
    # mid-auction misses the end, and both together leave only the bids; `partial` says so.
    for a in auctions.values():
        if a["init"] is None and a["end"] is None:
            _units_from_bids(a)
    return list(auctions.values())


def _units_from_bids(a: dict[str, Any]) -> None:
    """An auction with neither init nor end names no ad units; its bid events still do."""
    codes: list[str | None] = [e["ad_unit"] for e in a["wins"]]
    for b in a["bidders"].values():
        codes.extend(b["units"])
        codes.extend(
            e["ad_unit"] for e in (*b["bids"], *b["no_bids"], *b["timeouts"], *b["rejected"])
        )
    for code in dict.fromkeys(c for c in codes if c):
        a["units"].setdefault(
            code, {"code": code, "media_types": [], "sizes": [], "configured": []}
        )


def _start_time(a: Mapping[str, Any]) -> float:
    """When the auction starts on its time axis: its init, else the first event seen."""
    return (a["init"] or a["first"])["wall_time"]


def _finish_bidder(
    b: dict[str, Any], t0: float, end_t: float | None, wins: set[str]
) -> dict[str, Any]:
    timely_ev = [e for e in b["bids"] if end_t is None or e["wall_time"] <= end_t + 0.001]
    late_ev = [e for e in b["bids"] if e not in timely_ev]
    timely = [_bid_from_event(e, t0) for e in timely_ev]
    late = [_bid_from_event(e, t0, late=True) for e in late_ev]
    won = any(x["ad_id"] and str(x["ad_id"]) in wins for x in timely + late)
    if won:
        outcome = "won"
    elif timely:
        outcome = "bid"
    elif late:
        outcome = "late"
    elif b["rejected"]:
        outcome = "rejected"
    elif b["timeouts"]:
        outcome = "timeout"
    elif b["no_bids"]:
        outcome = "no_bid"
    else:
        outcome = "no_response"
    req = b["requested"]
    start_t = req["wall_time"] if req else None
    if outcome in ("won", "bid"):
        # A win can come from a bid that only arrived after auctionEnd (seen live, session 7).
        stop = max(e["wall_time"] for e in timely_ev or late_ev)
    elif outcome in ("late", "timeout"):
        stop = end_t
    elif outcome == "rejected":
        stop = max(e["wall_time"] for e in b["rejected"])
    elif outcome == "no_bid":
        stop = max(e["wall_time"] for e in b["no_bids"])
    else:
        stop = None
    top = _best(timely)
    ttr = top["ttr_ms"] if top else None
    ms = (
        ttr
        if ttr is not None
        else (round((stop - start_t) * 1000, 1) if stop and start_t else None)
    )
    return {
        "code": b["code"],
        "vendor": b["vendor"],
        "source": b["source"],
        "units": b["units"],
        "start_ms": _ms(start_t, t0),
        "end_ms": _ms(stop, t0),
        "ms": ms,
        "outcome": outcome,
        "bids": timely + late,
        "top": top,
        "late_bid": _best(late),
        "won": won,
        "no_bid_units": sorted({e["ad_unit"] for e in b["no_bids"] if e["ad_unit"]}),
        "timeout_units": sorted({e["ad_unit"] for e in b["timeouts"] if e["ad_unit"]}),
        "rejected": [
            {
                "reason": e["status"],
                "cpm": e["cpm"],
                "currency": e["currency"],
                "unit": e["ad_unit"],
            }
            for e in b["rejected"]
        ],
        "requests": [],
        "join": None,
        "_start_t": start_t,
        "_bid_ids": b["bid_ids"],
        "_txn_ids": b["txn_ids"],
        "source_of_values": "hook",
    }


def _attach(
    bidder: dict[str, Any], found: list[dict[str, Any]], idx: _Index, t0: float, join: str
) -> None:
    """Give the bidder these network rows (each row is used once), joined by `join`."""
    for r in found:
        idx.claimed.add(r["id"])
        ref = _req_ref(r, t0)
        resp = idx.parsed.get(r["id"], {}).get("bid_response")
        ref["network_bids"] = [_network_bid(b) for b in (resp or {}).get("bids") or []]
        ref["network_no_bid"] = bool(resp and resp.get("no_bid"))
        bidder["requests"].append(ref)
    if found:
        bidder["join"] = join


def _link_by_bid_id(bidder: dict[str, Any], target: str, idx: _Index, t0: float) -> None:
    """Rows carrying one of the bidder's bidRequested bidIds (any vendor, any time)."""
    found: dict[int, dict[str, Any]] = {}
    for bid_id in bidder["_bid_ids"]:
        for r in idx.by_bid_id.get((target, bid_id), []):
            if r["id"] not in idx.claimed:
                found.setdefault(r["id"], r)
    _attach(bidder, sorted(found.values(), key=lambda r: r["wall_time"]), idx, t0, "bid_id")


def _link_by_tid(bidder: dict[str, Any], aid: str, target: str, idx: _Index, t0: float) -> None:
    """Rows carrying the auction's id from the bidder's vendor: the first at or after its
    bidRequested and any more within SAME_BIDDER_SPREAD_S (one request per ad unit)."""
    vendor = bidder["vendor"]
    if not vendor:
        return
    rows = [
        r
        for r in idx.by_tid.get((target, aid), [])
        if r["id"] not in idx.claimed and r["vendor"] == vendor
    ]
    start = bidder["_start_t"]
    if start is not None:
        rows = [r for r in rows if r["wall_time"] >= start - REQUEST_LEAD_S] or rows
    if not rows:
        return
    rows.sort(key=lambda r: r["wall_time"])
    first = rows[0]["wall_time"]
    _attach(
        bidder, [r for r in rows if r["wall_time"] <= first + SAME_BIDDER_SPREAD_S], idx, t0, "tid"
    )


def _link_by_transaction_id(bidder: dict[str, Any], target: str, idx: _Index, t0: float) -> None:
    """Rows from the bidder's vendor carrying one of its bidRequested transactionIds. The id
    names an ad unit in one auction and every bidder asked for that unit gets the same one,
    so the vendor must match; within the vendor it is exact, whatever the timing."""
    vendor = bidder["vendor"]
    if not vendor:
        return
    found: dict[int, dict[str, Any]] = {}
    for txn in bidder["_txn_ids"]:
        for r in idx.by_txn.get((target, txn), []):
            if r["id"] not in idx.claimed and r["vendor"] == vendor:
                found.setdefault(r["id"], r)
    rows = sorted(found.values(), key=lambda r: r["wall_time"])
    _attach(bidder, rows, idx, t0, "transaction_id")


def _link_client_requests(
    bidder: dict[str, Any],
    target: str,
    idx: _Index,
    t0: float,
    aid: str,
    known: set[str],
) -> None:
    """The time fallback: same vendor, starting within REQUEST_WINDOW_S after bidRequested,
    nearest first, never a row an id join took or one naming another hook auction."""
    start = bidder["_start_t"]
    vendor = bidder["vendor"]
    if start is None or not vendor:
        return
    found: list[dict[str, Any]] = []
    for r in idx.requests_between(target, start - REQUEST_LEAD_S, start + REQUEST_WINDOW_S):
        if r["id"] in idx.claimed or r["vendor"] != vendor or not _is_bid(r) or _is_pbs(r):
            continue
        if idx.foreign(r, aid, known):
            continue
        if found and r["wall_time"] > found[0]["wall_time"] + SAME_BIDDER_SPREAD_S:
            break
        found.append(r)
    _attach(bidder, found, idx, t0, "vendor+time")


def _gpt_after(
    idx: _Index, target: str, element: str, typ: str, after: float, before: float
) -> dict[str, Any] | None:
    for e in idx.gpt.get((target, element), _NOTHING).between(after, before):
        if e["type"] == typ:
            return e
    return None


def _unit_result(
    code: str,
    unit: dict[str, Any],
    a: dict[str, Any],
    t0: float,
    end_t: float | None,
    limit: float,
    idx: _Index,
    wins: list[dict[str, Any]],
    renders: list[dict[str, Any]],
) -> dict[str, Any]:
    target = a["target"]
    snapshot = ((a["end"] or {}).get("data") or {}).get("targeting") or {}
    targeting = snapshot.get(code) if isinstance(snapshot, dict) else None
    targeting = {k: v for k, v in (targeting or {}).items() if v not in ("", None)}
    hb_adid = targeting.get("hb_adid")
    after = (end_t if end_t is not None else t0) - 0.05
    sr = _gpt_after(idx, target, code, "slotRequested", after, limit)
    path = sr["data"].get("adUnitPath") if sr else None

    gam = None
    gam_slot: dict[str, Any] | None = None
    join = None
    if hb_adid:
        for r in idx.gam_ads_between(target, t0, limit):
            g = idx.gam(r)
            for slot in g.get("slots") or []:
                if (slot.get("hb") or {}).get("hb_adid") == hb_adid:
                    gam, gam_slot, join = r, slot, "hb_adid"
                    break
            if gam:
                break
    if gam is None and sr is not None and path:
        best = None
        near = idx.gam_ads_between(
            target,
            sr["wall_time"] - GAM_BEFORE_SLOT_S - WINDOW_SLACK_S,
            sr["wall_time"] + GAM_AFTER_SLOT_S + WINDOW_SLACK_S,
        )
        for r in near:
            dt = r["wall_time"] - sr["wall_time"]
            if dt < -GAM_BEFORE_SLOT_S or dt > GAM_AFTER_SLOT_S:
                continue
            g = idx.gam(r)
            slot = next((s for s in g.get("slots") or [] if s.get("ad_unit") == path), None)
            if slot is None:
                continue
            if best is None or abs(dt) < abs(best[0]):
                best = (dt, r, slot)
        if best:
            _, gam, gam_slot = best
            join = "unit+time"

    gam_ref = None
    if gam is not None:
        gam_ref = _req_ref(gam, t0)
        slot_targeting = (gam_slot or {}).get("targeting") or {}
        gam_ref.update(
            {
                "join": join,
                "ad_unit": (gam_slot or {}).get("ad_unit"),
                "hb": (gam_slot or {}).get("hb") or {},
                "refresh_count": slot_targeting.get("refresh_count"),
            }
        )
        path = path or gam_ref["ad_unit"]

    render = viewable = None
    if sr is not None:
        nxt = _gpt_after(idx, target, code, "slotRequested", sr["wall_time"] + 1e-6, limit)
        stop = nxt["wall_time"] if nxt else limit
        re = _gpt_after(idx, target, code, "slotRenderEnded", sr["wall_time"], stop)
        if re is not None:
            d = re["data"]
            render = {
                "t_ms": _ms(re["wall_time"], t0),
                "empty": bool(d.get("isEmpty")),
                "size": d.get("size"),
                "advertiser_id": d.get("advertiserId"),
                "line_item_id": d.get("lineItemId") or d.get("sourceAgnosticLineItemId"),
                "creative_id": d.get("creativeId"),
                "backfill": bool(d.get("isBackfill")),
                "source": "hook",
            }
            iv = _gpt_after(idx, target, code, "impressionViewable", re["wall_time"], stop)
            if iv is not None:
                viewable = {"t_ms": _ms(iv["wall_time"], t0), "source": "hook"}

    unit_wins = [w for w in wins if w["unit"] == code]
    winner = unit_wins[0] if unit_wins else None
    prebid_render = None
    if winner is not None:
        for r in renders:
            if r["ad_id"] and r["ad_id"] == str(winner["ad_id"]):
                prebid_render = {
                    "t_ms": _ms(r["wall_time"], t0),
                    "ok": r["type"] == "adRenderSucceeded",
                    "reason": r["data"].get("reason"),
                    "source": "hook",
                }
                break
    return {
        "code": code,
        "media_types": unit["media_types"],
        "sizes": unit["sizes"],
        "gpt_path": path,
        "targeting": targeting or None,
        "slot_requested_ms": _ms(sr["wall_time"], t0) if sr else None,
        "gam": gam_ref,
        "render": render,
        "viewable": viewable,
        "winner": winner,
        "prebid_render": prebid_render,
    }


def _result(
    *, bids: int, won: bool, filled: bool, empty: bool, viewable: bool, ended: bool, gam: bool
) -> str:
    """One word for the list (mock: viewable / rendered / lost to GAM / unpriced / ...)."""
    if filled:
        if not won:  # GAM filled the slot with something Prebid did not win
            return "lost_to_gam" if bids else "unpriced"
        return "viewable" if viewable else "rendered"
    if empty:
        return "empty"
    if not ended:
        return "open"
    if not bids:
        return "no_bids"
    if won:
        return "won_no_render"
    return "no_render" if gam else "no_gam"


def _hook_auctions(
    data: dict[str, Any], idx: _Index, classifier: Classifier
) -> list[dict[str, Any]]:
    raw = _collect(data["events"])
    raw.sort(key=_start_time)
    # Next auction start per (target, unit): GAM and render events after it belong to it.
    starts: dict[tuple[str, str], list[float]] = defaultdict(list)
    for a in raw:
        t = _start_time(a)
        for code in a["units"]:
            starts[(a["target"], code)].append(t)
    refresh_seen: dict[tuple[str, str], int] = defaultdict(int)

    finished: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for a in raw:
        t0 = _start_time(a)
        end_t = a["end"]["wall_time"] if a["end"] else None
        win_ids = {str(w["data"].get("adId")) for w in a["wins"] if w["data"].get("adId")}
        bidders = [_finish_bidder(b, t0, end_t, win_ids) for b in a["bidders"].values()]
        for b in bidders:
            b["vendor"] = b["vendor"] or _vendor(classifier, b["code"])
        finished.append((a, bidders))

    def clients(bidders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        live = [b for b in bidders if b["source"] == "client" and b["join"] is None]
        return sorted(live, key=lambda b: b["_start_t"] or 0)

    # Client bidder -> bid request, strongest evidence first, over every auction before the
    # next (so an earlier auction's time join can't take a later auction's request):
    # bidId in the body, then the auction id (TIDs) with the vendor, then the ad unit's
    # transaction id with the vendor, then vendor + time.
    known = {a["id"] for a, _ in finished}
    for a, bidders in finished:
        t0 = _start_time(a)
        for b in clients(bidders):
            _link_by_bid_id(b, a["target"], idx, t0)
    for a, bidders in finished:
        t0 = _start_time(a)
        for b in clients(bidders):
            _link_by_tid(b, a["id"], a["target"], idx, t0)
    for a, bidders in finished:
        t0 = _start_time(a)
        for b in clients(bidders):
            _link_by_transaction_id(b, a["target"], idx, t0)
    pbs_by_tid: dict[str, list[dict[str, Any]]] = {}
    for a, _ in finished:
        calls = [
            r for r in idx.pbs_by_tid.get((a["target"], a["id"]), []) if r["id"] not in idx.claimed
        ]
        idx.claimed.update(r["id"] for r in calls)
        pbs_by_tid[a["id"]] = calls
    for a, bidders in finished:
        t0 = _start_time(a)
        for b in clients(bidders):
            _link_client_requests(b, a["target"], idx, t0, a["id"], known)

    out = []
    for a, bidders in finished:
        t0 = _start_time(a)
        end_ev = a["end"]
        end_t = end_ev["wall_time"] if end_ev else None
        init_d = (a["init"] or {}).get("data") or {}
        end_d = (end_ev or {}).get("data") or {}
        timeout = init_d.get("timeout") or end_d.get("timeout")

        # Prebid Server calls carrying the auction id ("tid"), plus those in the auction's
        # window ("time"): once TIDs show, only window calls with no auction id at all (no
        # body captured), as one naming an unknown auction is some other auction's.
        window_end = end_t if end_t is not None else t0 + (timeout or 3000) / 1000
        hook_by_code = {b["code"]: b for b in bidders}
        by_tid = pbs_by_tid[a["id"]]
        pbs_rows = [(r, "tid") for r in by_tid]
        for r in idx.requests_between(a["target"], t0 - REQUEST_LEAD_S, window_end):
            if r["id"] in idx.claimed or not _is_pbs(r):
                continue
            if idx.row_tids.get(r["id"]) if by_tid else idx.foreign(r, a["id"], known):
                continue
            idx.claimed.add(r["id"])
            pbs_rows.append((r, "time"))
        pbs = []
        for r, join in sorted(pbs_rows, key=lambda x: (x[0]["wall_time"], x[0]["id"])):
            resp = idx.parsed.get(r["id"], {}).get("bid_response")
            pbs.append({**_pbs_call(r, resp, t0, hook_by_code, classifier), "join": join})
        seated = {s["hook_bidder"] for call in pbs for s in call["seats"] if s["hook_bidder"]}
        for b in bidders:
            if b["source"] == "s2s" and b["code"] not in seated:
                _seat_by_time(b, pbs)
            b["pbs_seat"] = b["code"] in seated or b.get("_seated_by_time", False)
            b.pop("_seated_by_time", None)
        for b in bidders:
            if b["source"] == "s2s":
                seat_bids = [
                    n
                    for call in pbs
                    for seat in call["seats"]
                    if seat["hook_bidder"] == b["code"]
                    for n in seat["bids"]
                ]
                _price_bids(b, seat_bids, "pbs")
            else:
                net = [n for r in b["requests"] for n in r.get("network_bids") or []]
                _price_bids(b, net, "bidder")
        by_ad_id = {
            str(x["ad_id"]): x for b in bidders for x in b["bids"] if x.get("ad_id") is not None
        }

        wins = []
        for w in a["wins"]:
            bid = _bid_from_event(w, t0)
            bid["bidder"] = w["bidder"]
            paired = by_ad_id.get(str(bid["ad_id"])) if bid["ad_id"] is not None else None
            bid["bidder_bid"] = paired.get("bidder_bid") if paired else None
            bid["price_step"] = paired.get("price_step") if paired else None
            wins.append(bid)
        latest = max([t0, end_t or t0] + [w["wall_time"] for w in a["wins"]])
        units = []
        for code, unit in a["units"].items():
            key = (a["target"], code)
            # `starts[key]` is in time order: the next start is the first one after t0.
            next_start = bisect_right(starts[key], t0)
            limit = (
                starts[key][next_start]
                if next_start < len(starts[key])
                else latest + NEXT_AUCTION_CAP_S
            )
            res = _unit_result(code, unit, a, t0, end_t, limit, idx, wins, a["renders"])
            res["refresh_index"] = refresh_seen[key]
            refresh_seen[key] += 1
            units.append(res)

        for b in bidders:
            b.pop("_start_t", None)
            b.pop("_bid_ids", None)
            b.pop("_txn_ids", None)
        bidders.sort(
            key=lambda b: (
                _outcome_rank(b["outcome"]),
                -((b["top"] or b["late_bid"] or {}).get("cpm") or 0),
                b["start_ms"] if b["start_ms"] is not None else 1e12,
            )
        )
        configured = {bc for u in a["units"].values() for bc in u["configured"]}
        asked = [b for b in bidders if b["start_ms"] is not None]
        all_bids = [x for b in bidders for x in b["bids"] if not x["late"]]
        top = _best(all_bids)
        if top is not None:
            top = {**top, "bidder": next(b["code"] for b in bidders if top in b["bids"])}
        filled = any(u["render"] and not u["render"]["empty"] for u in units) or any(
            u["prebid_render"] and u["prebid_render"]["ok"] for u in units
        )
        empty = any(u["render"] and u["render"]["empty"] for u in units)
        viewable = any(u["viewable"] for u in units)
        gam = any(u["gam"] for u in units)
        summary = {
            "asked": len(asked),
            "responded": sum(b["outcome"] in ("won", "bid", "no_bid", "rejected") for b in bidders),
            "bid": sum(b["outcome"] in ("won", "bid") for b in bidders),
            "timed_out": sum(b["outcome"] in ("timeout", "late") for b in bidders),
            "late": sum(1 for b in bidders if b["late_bid"]),
            "rejected": sum(b["outcome"] == "rejected" for b in bidders),
            "top_bid": top,
            "winners": wins,
            "gam": gam,
            "rendered": filled,
            "viewable": viewable,
            "result": _result(
                bids=len(all_bids),
                won=bool(wins),
                filled=filled,
                empty=empty,
                viewable=viewable,
                ended=end_ev is not None,
                gam=gam,
            ),
        }
        auction = {
            "id": a["id"],
            "confidence": "hook",
            "run_id": a["run_id"],
            "target": a["target"],
            "time": t0,
            "end_time": end_t,
            "ended": end_ev is not None,
            # Without its init the start is only the first event seen, so the length is unknown.
            "duration_ms": _ms(end_t, t0) if a["init"] is not None else None,
            "timeout_ms": timeout,
            "prebid": {"instance": a["instance"], "version": a["version"]},
            "ad_units": units,
            "bidders": bidders,
            "pbs": pbs,
            "not_requested": sorted(configured - {b["code"] for b in asked}),
            "summary": summary,
        }
        # Set only on an auction that is missing something, so a whole one reads as it always did.
        missing = [
            name for name, ev in (("auctionInit", a["init"]), ("auctionEnd", end_ev)) if ev is None
        ]
        if missing:
            auction["partial"] = missing
        auction["notes"] = _notes(auction)
        out.append(auction)
    return out


_PARTIAL_NOTES = {
    ("auctionInit",): "WinAd did not see auctionInit, usually because the hooks attached after "
    "the auction began. Times run from the first event seen, and the length is not known.",
    ("auctionEnd",): "WinAd did not see auctionEnd: the capture stopped, or the page reloaded, "
    "before the auction closed. Late bids and timeouts are not marked.",
    ("auctionInit", "auctionEnd"): "WinAd saw neither auctionInit nor auctionEnd, only the bids "
    "between them. Times run from the first event seen; the length, the timeout, late bids "
    "and the ad unit targeting are not known.",
}


def _notes(a: dict[str, Any]) -> list[dict[str, str]]:
    """What this auction shows: short, factual lines for the panel under the waterfall."""
    notes: list[dict[str, str]] = []
    if a.get("partial"):
        notes.append({"level": "info", "text": _PARTIAL_NOTES[tuple(a["partial"])]})
    s = a["summary"]
    top = s["top_bid"]
    winners = s["winners"]
    win_cpm = max((w["cpm"] or 0 for w in winners), default=None)
    for b in a["bidders"]:
        late = b["late_bid"]
        if late and late["cpm"] is not None:
            beat = (win_cpm is not None and late["cpm"] > win_cpm) or (
                win_cpm is None and (top is None or late["cpm"] > (top["cpm"] or 0))
            )
            text = (
                f"{b['code']} bid {late['cpm']:.2f} {late['currency'] or ''} at "
                f"{late['t_ms']:.0f} ms, after the auction closed"
            )
            if beat:
                notes.append({"level": "warn", "text": text + "; it would have beaten the winner. "
                              "Value at risk (upper bound)."})  # fmt: skip
            else:
                notes.append({"level": "info", "text": text + "."})
    for u in a["ad_units"]:
        w = u["winner"]
        gam = u["gam"]
        if w:
            bucket = (gam or {}).get("hb", {}).get("hb_pb") or (u["targeting"] or {}).get("hb_pb")
            notes.append(
                {
                    "level": "info",
                    "text": f"{u['code']}: {w['bidder']} won in Prebid. {price_chain(w, bucket)}.",
                }
            )
        if w and u["prebid_render"] is None and not (u["render"] and not u["render"]["empty"]):
            notes.append({"level": "warn", "text": f"{u['code']}: Prebid win with no render seen."})
        if u["render"] and not u["render"]["empty"] and not w and a["confidence"] == "hook":
            notes.append(
                {
                    "level": "info",
                    "text": f"{u['code']}: GAM rendered without a Prebid win (unpriced to WinAd).",
                }
            )
    if s["timed_out"]:
        notes.append(
            {"level": "warn", "text": f"{s['timed_out']} of {s['asked']} bidders timed out."}
        )
    if s["asked"] and not s["bid"]:
        notes.append({"level": "info", "text": "No bidder bid in time."})
    return notes


# -- inferred auctions ---------------------------------------------------------------------


def _inferred_auctions(
    rows: list[dict[str, Any]], parsed: Mapping[int, dict[str, Any]], classifier: Classifier
) -> list[dict[str, Any]]:
    out = []
    for burst in bursts(rows):
        window = burst["rows"]
        t0 = burst["start"]
        by_vendor: dict[str, dict[str, Any]] = {}
        pbs = []
        units = []
        for r in window:
            p = parsed.get(r["id"], {})
            if _is_gam_ad(r):
                g = p.get("gam_request") or gam.parse_gam_request(r["url"])
                ref = _req_ref(r, t0)
                for slot in g.get("slots") or [{"ad_unit": None}]:
                    units.append(
                        {
                            "code": slot.get("ad_unit"),
                            "media_types": [g.get("kind")] if g.get("kind") else [],
                            "sizes": slot.get("sizes") or [],
                            "gpt_path": slot.get("ad_unit"),
                            "targeting": slot.get("hb") or None,
                            "slot_requested_ms": None,
                            "gam": {
                                **ref,
                                "join": "inferred",
                                "ad_unit": slot.get("ad_unit"),
                                "hb": slot.get("hb") or {},
                                "refresh_count": (slot.get("targeting") or {}).get("refresh_count"),
                            },
                            "render": None,
                            "viewable": None,
                            "winner": None,
                            "prebid_render": None,
                            "refresh_index": None,
                        }
                    )
                continue
            if not _is_bid(r):
                continue
            resp = p.get("bid_response")
            if _is_pbs(r):
                pbs.append(_pbs_call(r, resp, t0, {}, classifier))
                continue
            nbids = [_network_bid(b) for b in (resp or {}).get("bids") or []]
            if nbids:
                outcome = "bid"
            elif _failed(r):
                outcome = "error"
            elif resp is not None:
                outcome = "no_bid"
            else:
                outcome = "no_response"  # no parsed response: no body, a sync, or a GET not in JSON
            ref = _req_ref(r, t0)
            ref["network_bids"] = nbids
            ref["network_no_bid"] = outcome == "no_bid"
            code = r["vendor"] or r["host"] or UNCLASSIFIED
            b = by_vendor.get(code)
            if b is None:
                b = by_vendor[code] = {
                    "code": code,
                    "vendor": r["vendor"],
                    "source": "client",
                    "units": [],
                    "start_ms": ref["start_ms"],
                    "end_ms": ref["end_ms"],
                    "ms": None,
                    "outcome": outcome,
                    "bids": [],
                    "top": None,
                    "late_bid": None,
                    "won": False,
                    "no_bid_units": [],
                    "timeout_units": [],
                    "rejected": [],
                    "requests": [],
                    "join": "inferred",
                    "pbs_seat": False,
                    "source_of_values": "network",
                }
            b["requests"].append(ref)
            b["bids"].extend(nbids)
            b["end_ms"] = max(b["end_ms"], ref["end_ms"])
            if _outcome_rank(outcome) < _outcome_rank(b["outcome"]):
                b["outcome"] = outcome
        bidders = list(by_vendor.values())
        for b in bidders:
            b["top"] = _best(b["bids"])
            b["ms"] = round(b["end_ms"] - b["start_ms"], 1)
        bidders.sort(
            key=lambda b: (
                _outcome_rank(b["outcome"]),
                -((b["top"] or {}).get("cpm") or 0),
                b["start_ms"],
            )
        )
        all_bids = [x for b in bidders for x in b["bids"]] + [
            x for call in pbs for s in call["seats"] for x in s["bids"]
        ]
        top = _best(all_bids)
        if top is not None:
            owner = next((b["code"] for b in bidders if top in b["bids"]), None)
            top = {**top, "bidder": owner or top.get("seat")}
        end_t = max(_end(r) for r in window)
        targeted = [u["gam"]["hb"] for u in units if u["gam"] and u["gam"]["hb"].get("hb_bidder")]
        summary = {
            "asked": len({b["code"] for b in bidders}) + sum(c["seats_called"] for c in pbs),
            "responded": sum(b["outcome"] in ("bid", "no_bid") for b in bidders),
            "bid": sum(b["outcome"] == "bid" for b in bidders) + sum(c["seats_bid"] for c in pbs),
            "timed_out": None,
            "late": None,
            "rejected": None,
            "top_bid": top,
            "winners": [],
            "targeted": [
                {"bidder": h.get("hb_bidder"), "hb_pb": h.get("hb_pb"), "source": "network"}
                for h in targeted
            ],
            "gam": bool(units),
            "rendered": None,
            "viewable": None,
            "result": "inferred",
        }
        auction = {
            "id": f"inferred-{window[0]['id']}",
            "confidence": "inferred",
            "run_id": window[0]["run_id"],
            "target": burst["target"],
            "trigger": burst["trigger"],
            "time": t0,
            "end_time": end_t,
            "ended": True,
            "duration_ms": _ms(end_t, t0),
            "timeout_ms": None,
            "prebid": None,
            "ad_units": units,
            "bidders": bidders,
            "pbs": pbs,
            "not_requested": [],
            "summary": summary,
            "notes": [
                {
                    "level": "info",
                    "text": "Inferred from request timing (no Prebid hook events in this run): "
                    "bidders, bids and GAM calls are what the network shows; wins, timeouts "
                    "and renders are unknown.",
                }
            ],
        }
        out.append(auction)
    return out


# -- run split -------------------------------------------------------------------------------


def _inferred_requests[R: Mapping[str, Any]](requests: Iterable[R], hook_runs: set[int]) -> list[R]:
    """The run split shared by `stitch_session` and `count_auctions`: a run where the Prebid
    hooks reported at least one auction is stitched from hook events; every other run's
    traffic is grouped by timing (`bursts`)."""
    return [r for r in requests if r["run_id"] not in hook_runs]


# -- entry points ----------------------------------------------------------------------------


def stitch_session(
    db: sqlite3.Connection, session_id: int, classifier: Classifier | None = None
) -> list[dict[str, Any]]:
    """Every auction of a session, oldest first, in full (the waterfall's data)."""
    classifier = classifier or Classifier.load_default()
    data = _load(db, session_id)
    idx = _Index(data)
    auctions = _hook_auctions(data, idx, classifier)
    rest = _inferred_requests(data["requests"], {a["run_id"] for a in auctions})
    auctions.extend(_inferred_auctions(rest, data["parsed"], classifier))
    auctions.sort(key=lambda a: (a["time"], a["id"]))
    for n, a in enumerate(auctions, start=1):
        a["n"] = n
    return auctions


def count_auctions(db: sqlite3.Connection, session_id: int) -> dict[str, int]:
    """How many auctions `stitch_session` would return, as {"hook", "inferred"}, cheaply
    enough for the live session summary: two indexed queries, no payload parsing, no joins
    to the network.

    Hook auctions follow `_collect`: Prebid events with an auction id (render events don't
    count), one auction per id, partial ones too, in the run of its first event. Inferred
    auctions are `bursts` over the other runs' anchors (the requests `bursts` groups on: POST
    Fetch/XHR bid requests and GAM ad calls; other rows never change the count). The SQL
    predicates mirror `_load`, `_is_bid` and `_is_gam_ad`; a test holds them in step with
    `stitch_session`. CROSS JOIN keeps SQLite on the session's runs and the (run_id,
    wall_time) indexes rather than scanning every session's rows by category.
    """
    hook = db.execute(
        """SELECT run_id FROM (
               SELECT e.run_id,
                      ROW_NUMBER() OVER (PARTITION BY e.auction_id ORDER BY e.wall_time, e.id)
                          AS rn
               FROM runs u CROSS JOIN ad_events e ON e.run_id = u.id
               WHERE u.session_id = ? AND e.library = 'prebid' AND e.wall_time IS NOT NULL
               AND e.auction_id IS NOT NULL AND e.auction_id <> ''
               AND e.type NOT IN ('adRenderSucceeded', 'adRenderFailed')
           ) WHERE rn = 1""",
        (session_id,),
    ).fetchall()
    gam_ad = _gam_ad_sql("q")
    anchors = [
        {
            "run_id": r[0],
            "cdp_session_id": r[1],
            "wall_time": r[2],
            "method": r[3],
            "resource_type": r[4],
            "category": r[5],
            "url": "/gampad/ads" if r[6] else "",
        }
        for r in db.execute(
            f"""SELECT q.run_id, q.cdp_session_id, q.wall_time, q.method, q.resource_type,
                       q.category, {gam_ad}
                FROM runs u CROSS JOIN requests q ON q.run_id = u.id
                WHERE u.session_id = ? AND q.kind = 'http' AND q.wall_time IS NOT NULL
                AND ((q.category IN {BID_CATEGORIES!r} AND q.method = 'POST'
                      AND q.resource_type IN {BID_RESOURCE_TYPES!r}) OR ({gam_ad}))
                ORDER BY q.wall_time, q.id""",
            (session_id,),
        )
    ]
    rest = _inferred_requests(anchors, {r[0] for r in hook})
    return {"hook": len(hook), "inferred": len(bursts(rest))}


def list_row(a: Mapping[str, Any]) -> dict[str, Any]:
    """The compact row for the auctions table."""
    s = a["summary"]
    top = s["top_bid"]
    winners = s["winners"]
    return {
        "id": a["id"],
        "n": a["n"],
        "confidence": a["confidence"],
        "run_id": a["run_id"],
        "time": a["time"],
        "duration_ms": a["duration_ms"],
        "timeout_ms": a["timeout_ms"],
        "ad_units": [
            {
                "code": u["code"],
                "gpt_path": u["gpt_path"],
                "refresh_index": u["refresh_index"],
                "refresh_count": (u["gam"] or {}).get("refresh_count"),
            }
            for u in a["ad_units"]
        ],
        "asked": s["asked"],
        "responded": s["responded"],
        "bids": s["bid"],
        "timed_out": s["timed_out"],
        "late": s["late"],
        "top_bid": (
            {
                "cpm": top["cpm"],
                "currency": top["currency"],
                "bidder": top.get("bidder"),
                "source": top["source"],
            }  # fmt: skip
            if top
            else None
        ),
        "winner": (
            {
                "bidder": winners[0]["bidder"],
                "cpm": winners[0]["cpm"],
                "currency": winners[0]["currency"],
                "source": "hook",
            }  # fmt: skip
            if winners
            else None
        ),
        "wins": len(winners),
        "partial": list(a.get("partial", [])),
        "gam": s["gam"],
        "rendered": s["rendered"],
        "viewable": s["viewable"],
        "result": s["result"],
        "bidders": sorted({b["code"] for b in a["bidders"]}),
        "vendors": sorted({b["vendor"] for b in a["bidders"] if b["vendor"]}),
    }
