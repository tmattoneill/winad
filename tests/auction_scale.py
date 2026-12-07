"""A synthetic session of many Prebid auctions, for the stitcher's pinned-output and speed tests.

Nothing here is random: every value follows from the auction's number, so the stitched output
is the same on every machine and in every run. The session is built to reach every join the
stitcher has: bidders joined by bidId, by auction id (tid) and by vendor and time; Prebid
Server calls joined by tid and by time; GAM calls joined by hb_adid and by ad unit and time;
overlapping auctions on one page; other pages' rows; failed and cancelled requests; late bids,
timeouts, rejections and renders. A second, hook-less run gives the timing-based fallback.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from winad.storage.db import Store

T0 = 1_000_000.0
SPACING_S = 30.0  # one auction per page every 30 s: Medal's refresh
INFERRED_T0 = T0 + 50_000_000.0  # far from the hook run, so the two never share a window

# (bidder code, vendor the classifier gives it, URL its client requests go to)
BIDDERS = [
    ("pubmatic", "PubMatic", "https://hbopenbid.pubmatic.com/translator"),
    ("rubicon", "Magnite", "https://fastlane.rubiconproject.com/a/api"),
    ("ix", "Index Exchange", "https://htlb.casalemedia.com/openrtb/pbjs"),
    ("onetag", "OneTag", "https://onetag-sys.com/prebid-request"),
    ("criteo", "Criteo", "https://grid-bidder.criteo.com/openrtb_2_5/pbjs/auction/request"),
    ("sovrn", "Sovrn", "https://ap.lijit.com/rtb/bid"),
    ("kueezrtb", "Kueez", "https://hb.kueez.example/bid"),
    ("triplelift", "TripleLift", "https://tlx.3lift.com/header/auction"),
]
SYNC_PIXELS = 10  # per auction
PBS_URL = "https://pbs.example/openrtb2/auction"
GAM_URL = (
    "https://securepubads.g.doubleclick.net/gampad/ads?iu_parts=123,sidebar,footer"
    "&enc_prev_ius=%2F0%2F1,%2F0%2F2&prev_iu_szs=300x250,728x90&output=ldjh&correlator="
)
UNITS = [("div-1", "/123/sidebar"), ("div-2", "/123/footer")]

_REQUEST_COLUMNS = (
    "id, run_id, request_id, seq, hop, kind, cdp_session_id, method, url, host, resource_type,"
    " vendor, category, wall_time, duration_ms, status, outcome, canceled"
)
_EVENT_COLUMNS = (
    "id, run_id, cdp_session_id, library, library_version, instance, type, auction_id, ad_unit,"
    " bidder, vendor, cpm, currency, size, media_type, source, time_to_respond, status, payload,"
    " wall_time"
)


class _Rows:
    """Rows waiting to be written, with ids handed out in insertion order from the ids the
    tables hold so far (`after`: how many requests and events came before)."""

    def __init__(self, run: int, after: tuple[int, int] = (0, 0)):
        self.run = run
        self.requests_before, self.events_before = after
        self.requests: list[tuple[Any, ...]] = []
        self.events: list[tuple[Any, ...]] = []
        self.parsed: list[tuple[Any, ...]] = []

    def request(
        self, t: float, url: str, vendor: str | None, category: str, ms: float, target: str,
        *, method: str = "POST", resource_type: str = "XHR", status: int | None = 200,
        outcome: str = "finished", canceled: int = 0, parsed: dict[str, Any] | None = None,
    ) -> int:  # fmt: skip
        row = self.requests_before + len(self.requests) + 1
        self.requests.append(
            (row, self.run, f"req-{row}", 0, 0, "http", target, method, url, url.split("/")[2],
             resource_type, vendor, category, t, ms, status, outcome, canceled)
        )  # fmt: skip
        for parser, data in (parsed or {}).items():
            self.parsed.append((row, parser, 1, json.dumps(data)))
        return row

    def event(
        self, library: str, typ: str, t: float, data: dict[str, Any], target: str, **cols: Any
    ) -> None:
        payload = json.dumps({"instance": "pbjs", "version": "v9.19.0", "data": data})
        self.events.append(
            (self.events_before + len(self.events) + 1, self.run, target, library, "v9.19.0", "pbjs", typ,
             data.get("auctionId"), data.get("adUnitCode") or data.get("adUnitPath"),
             data.get("bidder"), cols.get("vendor"), data.get("cpm"), data.get("currency"),
             data.get("size"), data.get("mediaType"), data.get("source"),
             data.get("timeToRespond"), cols.get("status"), payload, t)
        )  # fmt: skip

    def write(self, store: Store) -> None:
        db = store.db
        db.execute("BEGIN")
        db.executemany(
            f"INSERT INTO requests ({_REQUEST_COLUMNS}) VALUES ({','.join('?' * 18)})",
            self.requests,
        )
        db.executemany(
            f"INSERT INTO ad_events ({_EVENT_COLUMNS}) VALUES ({','.join('?' * 20)})", self.events
        )
        db.executemany(
            "INSERT INTO parsed (request_row, parser, version, data) VALUES (?, ?, ?, ?)",
            self.parsed,
        )
        db.execute("COMMIT")


def auction_id(k: int) -> str:
    return f"{k:08x}-0000-4000-8000-000000000000"


def _hook_auction(rows: _Rows, k: int, n_targets: int) -> None:
    aid = auction_id(k)
    target = f"PAGE-{(k // 4) % n_targets}"
    # Every tenth auction starts 80 ms after the one before it on the same page.
    t = T0 + k * SPACING_S - (SPACING_S - 0.08 if k % 10 == 5 else 0)
    mode = k % 4  # 0: bidId in the body, 1: auction id in the body, 2 and 3: time only
    units = UNITS[: 2 if k % 3 == 0 else 1]
    adunits = [{"code": c, "mediaTypes": ["banner"], "sizes": [[300, 250]],
                "bidders": [b[0] for b in BIDDERS] + ["ttd_s2s", "openx_s2s", "ghostbidder"]}
               for c, _ in units]  # fmt: skip

    rows.event("prebid", "auctionInit", t, {"auctionId": aid, "timeout": 1500, "adUnits": adunits},
               target)  # fmt: skip

    # Prebid Server: two seats named in the response, a third by time only.
    for seat in ("ttd_s2s", "openx_s2s", *(("pubxai_s2s",) if k % 5 == 0 else ())):
        rows.event("prebid", "bidRequested", t + 0.005, {
            "auctionId": aid, "bidder": seat, "source": "s2s", "timeout": 1500,
            "bids": [{"adUnitCode": units[0][0], "bidId": f"{seat}-{k}"}],
        }, target)  # fmt: skip
    pbs_seen = k % 2 == 0
    rows.request(
        t + 0.008, PBS_URL, "Prebid Server", "prebid_server", 300, target,
        parsed={
            "bid_request": {"format": "openrtb", "auction_ids": [aid] if pbs_seen else [],
                            "bid_ids": []},
            "bid_response": {
                "format": "openrtb", "no_bid": False,
                "bids": [{"price": 0.5 + (k % 7) * 0.1, "currency": "USD", "seat": "ttd_s2s",
                          "adomain": ["brand.example"], "buyers": ["The Trade Desk"],
                          "size": "300x250"}],
                "pbs": {"responsetimemillis": {"ttd_s2s": 180, "openx_s2s": 120, "cache": 3}},
            },
        },
    )  # fmt: skip
    if k % 3 != 0:
        rows.event("prebid", "bidResponse", t + 0.3, {
            "auctionId": aid, "bidder": "ttd_s2s", "adUnitCode": units[0][0],
            "cpm": 0.45 + (k % 7) * 0.1, "currency": "USD", "size": "300x250",
            "mediaType": "banner", "source": "s2s", "timeToRespond": 300, "adId": f"ad-{k}-t",
        }, target)  # fmt: skip
    rows.event("prebid", "noBid", t + 0.31, {"auctionId": aid, "bidder": "openx_s2s",
                                              "adUnitCode": units[0][0]}, target)  # fmt: skip

    best: tuple[float, str] | None = None
    for j, (code, vendor, url) in enumerate(BIDDERS):
        asked = t + 0.010 + 0.002 * j
        bids = [{"adUnitCode": c, "bidId": f"{code}-{k}-{ui}"} for ui, (c, _) in enumerate(units)]
        # Even bidders carry their vendor on the event; the rest get it from the rules.
        rows.event("prebid", "bidRequested", asked, {"auctionId": aid, "bidder": code,
                   "timeout": 1500, "bids": bids}, target,
                   vendor=vendor if j % 2 == 0 else None)  # fmt: skip

        # What the bidder did: 0-2 bid, 3 no bid, 4 timed out (3 in 4 times with no request
        # answered), 5 rejected.
        what = (k * 3 + j * 5) % 6
        cpm = round(0.40 + ((k * 7 + j * 13) % 25) * 0.1, 2)
        if what <= 2:
            rows.event("prebid", "bidResponse", t + 0.10 + 0.04 * j, {
                "auctionId": aid, "bidder": code, "adUnitCode": units[0][0], "cpm": cpm,
                "currency": "USD", "size": "300x250", "mediaType": "banner", "source": "client",
                "timeToRespond": 100 + 40 * j, "adId": f"ad-{k}-{j}",
                "meta": {"advertiserDomains": [f"brand{j}.example"], "dspName": "DV360"},
            }, target)  # fmt: skip
            if best is None or cpm > best[0]:
                best = (cpm, f"ad-{k}-{j}")
        elif what == 3:
            rows.event("prebid", "noBid", t + 0.2, {"auctionId": aid, "bidder": code,
                                                    "adUnitCode": units[0][0]}, target)  # fmt: skip
        elif what == 4:
            rows.event("prebid", "bidTimeout", t + 1.5, {"auctionId": aid, "bidder": code,
                       "adUnitCode": units[0][0]}, target)  # fmt: skip
            if k % 6 == 0 and j % 4 == 0:  # then a late bid after auctionEnd
                rows.event("prebid", "bidResponse", t + 1.7, {
                    "auctionId": aid, "bidder": code, "adUnitCode": units[0][0], "cpm": cpm + 1,
                    "currency": "USD", "size": "300x250", "mediaType": "banner",
                    "source": "client", "timeToRespond": 1690, "adId": f"ad-{k}-{j}-late",
                }, target)  # fmt: skip
        else:
            rows.event("prebid", "bidRejected", t + 0.06, {
                "auctionId": aid, "bidder": code, "adUnitCode": units[0][0], "cpm": 0.01,
                "currency": "USD", "adId": f"ad-{k}-{j}-rej",
            }, target, status="Bid does not meet price floor")  # fmt: skip

        # The bidder's client request(s): one per ad unit, a few missing, a few failing.
        if (k + j) % 9 == 8:
            continue
        for ui in range(len(units)):
            ids: dict[str, Any] = {"format": "openrtb", "auction_ids": [], "bid_ids": []}
            if mode == 0:
                ids["bid_ids"] = [f"{code}-{k}-{ui}"]
            elif mode == 1:
                ids["auction_ids"] = [aid]
            parsed: dict[str, Any] = {}
            if mode < 2 or (k + j) % 2 == 0:
                parsed["bid_request"] = ids
            if what <= 2:
                # Every eleventh bid carries no price (some bidders leave it out).
                price = None if (k + j) % 11 == 0 else cpm - 0.05 * what
                parsed["bid_response"] = {"no_bid": False, "bids": [{"price": price,
                                          "currency": "USD", "size": "300x250"}]}  # fmt: skip
            elif what == 3:
                parsed["bid_response"] = {"no_bid": True, "bids": []}
            fail = (k * 7 + j) % 29 == 0
            cancelled = (k + j * 3) % 31 == 0
            dropped = (k + j) % 37 == 0
            rows.request(
                asked + 0.010 + 0.004 * ui, url, vendor, "ssp", 90 + 30 * j, target,
                status=500 if fail else (None if cancelled or dropped else 200),
                outcome="failed" if cancelled or dropped else "finished",
                canceled=1 if cancelled else 0, parsed=parsed,
            )  # fmt: skip
    # Traffic that must never join: another page's request, a sync pixel, a GET bid.
    rows.request(t + 0.021, BIDDERS[0][2], "PubMatic", "ssp", 100, "OTHER-PAGE")
    rows.request(t + 0.05, BIDDERS[1][2], "Magnite", "ssp", 20, target, method="GET",
                 resource_type="Image")  # fmt: skip
    rows.request(t + 0.04, BIDDERS[5][2], "Sovrn", "ssp", 60, target, method="GET")
    # Cookie-sync pixels: most of a real page's ad traffic. They are Image requests, so no
    # join takes them, but every scan of the page's rows has to step over them.
    for i in range(SYNC_PIXELS):
        _, vendor, url = BIDDERS[i % len(BIDDERS)]
        rows.request(t + 0.03 + 0.1 * i, f"{url}/sync/{i}", vendor, "ssp", 15, target,
                     method="GET", resource_type="Image")  # fmt: skip

    ended = t + 1.505
    targeting: dict[str, Any] = {}
    if k % 3 != 2 and best is not None:
        targeting = {c: {"hb_pb": f"{best[0]:.2f}", "hb_bidder": "x", "hb_adid": best[1]}
                     for c, _ in units}  # fmt: skip
    else:
        targeting = {c: {} for c, _ in units}
    rows.event("prebid", "auctionEnd", ended, {"auctionId": aid, "timeout": 1500,
               "adUnitCodes": [c for c, _ in units], "targeting": targeting}, target)  # fmt: skip

    for ui, (unit_code, path) in enumerate(units):
        rows.event("gpt", "slotRequested", t + 1.55 + 0.001 * ui,
                   {"adUnitPath": path, "elementId": unit_code, "hb": {}}, target)  # fmt: skip
    slots = [
        {"ad_unit": path, "hb": targeting.get(code) or {},
         "targeting": {"refresh_count": str(k)}}
        for code, path in units
    ]  # fmt: skip
    rows.request(
        t + 1.556, f"{GAM_URL}{k}", "Google Ad Manager", "ad_server", 96, target, method="GET",
        parsed={"gam_request": {"kind": "display", "slots": slots}} if k % 7 else None,
    )  # fmt: skip
    empty = k % 5 == 0
    rows.event("gpt", "slotRenderEnded", t + 1.7, {
        "adUnitPath": units[0][1], "elementId": units[0][0], "isEmpty": empty,
        "size": None if empty else "300x250", "advertiserId": 42, "lineItemId": k,
    }, target, status="empty" if empty else "filled")  # fmt: skip
    if best is not None:
        rows.event("prebid", "bidWon", t + 1.7, {
            "auctionId": aid, "adUnitCode": units[0][0], "bidder": "x", "cpm": best[0],
            "currency": "USD", "adId": best[1],
        }, target)  # fmt: skip
        if not empty:
            rows.event("prebid", "adRenderSucceeded", t + 1.71,
                       {"adId": None, "bid": {"adId": best[1], "auctionId": aid}}, target)  # fmt: skip
    if not empty and k % 2 == 0:
        rows.event("gpt", "impressionViewable", t + 4.0,
                   {"adUnitPath": units[0][1], "elementId": units[0][0]}, target)  # fmt: skip


def _inferred_burst(rows: _Rows, b: int) -> None:
    """One burst of a run with no hook events: three bids (one fails, one is cancelled), a
    Prebid Server call and a GAM call."""
    t = INFERRED_T0 + b * 45.0
    target = f"INF-{b % 2}"
    for j, (_, vendor, url) in enumerate(BIDDERS[:3]):
        rows.request(
            t + 0.02 * j, url, vendor, "ssp", 120, target,
            status=500 if (b + j) % 5 == 0 else (None if (b + j) % 7 == 0 else 200),
            outcome="failed" if (b + j) % 7 == 0 else "finished",
            canceled=1 if (b + j) % 14 == 0 else 0,
            parsed={"bid_response": {"no_bid": False, "bids": [
                {"price": None if (b + j) % 4 == 0 else 0.8 + j * 0.1}]}},
        )  # fmt: skip
    rows.request(t + 0.03, PBS_URL, "Prebid Server", "prebid_server", 250, target)
    rows.request(
        t + 1.2, f"{GAM_URL}i{b}", "Google Ad Manager", "ad_server", 80, target, method="GET",
        parsed={"gam_request": {"kind": "display", "slots": [{
            "ad_unit": "/123/sidebar", "hb": {"hb_bidder": "pubmatic", "hb_pb": "0.80"},
            "targeting": {"refresh_count": str(b)}}]}},
    )  # fmt: skip


def build_session(db: Path, auctions: int, *, targets: int = 1, inferred_bursts: int = 0) -> int:
    """Write a session of `auctions` hook auctions spread over `targets` pages, plus a second
    run of `inferred_bursts` bursts with no hook events. Returns the session id."""
    store = Store(db)
    session = store.begin_session("test", "synthetic")
    hook_rows = _Rows(store.begin_run(session))
    for k in range(auctions):
        _hook_auction(hook_rows, k, targets)
    hook_rows.write(store)
    if inferred_bursts:
        plain = _Rows(
            store.begin_run(session), after=(len(hook_rows.requests), len(hook_rows.events))
        )
        for b in range(inferred_bursts):
            _inferred_burst(plain, b)
        plain.write(store)
    store.close()
    return session
