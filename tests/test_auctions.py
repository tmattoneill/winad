"""Stitched auctions (analysis/auctions.py): hook joins, Prebid Server seats, GAM, fallback."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from winad.analysis.auctions import count_auctions, find_auctions, list_row, stitch_session
from winad.analysis.run import analyse_session
from winad.capture.offline import replay_recording
from winad.core.classifier import Classifier
from winad.storage.db import Store

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
T0 = 1_000.0
TARGET = "PAGE-1"
A1 = "a1a1a1a1-0000-4000-8000-000000000001"
A2 = "a2a2a2a2-0000-4000-8000-000000000002"
GAM_URL = "https://securepubads.g.doubleclick.net/gampad/ads?iu_parts=123,sidebar&output=ldjh"


class Builder:
    """Writes synthetic ad_events, requests and parsed rows (the redacted fixture has no hook
    events and no bodies)."""

    def __init__(self, db: Path):
        self.db = db
        self.store = Store(db)
        self.session = self.store.begin_session("test", "auctions")
        self.run = self.store.begin_run(self.session)
        self.n = 0
        self.rows: dict[str, int] = {}

    def event(self, lib: str, typ: str, t: float, data: dict[str, Any], **cols: Any) -> None:
        payload = json.dumps({"instance": "pbjs", "version": "v9.19.0", "data": data})
        self.store.db.execute(
            """INSERT INTO ad_events (run_id, cdp_session_id, library, library_version, instance,
               type, auction_id, ad_unit, bidder, vendor, cpm, currency, size, media_type, source,
               time_to_respond, status, payload, wall_time)
               VALUES (?, ?, ?, 'v9.19.0', 'pbjs', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                self.run, cols.get("target", TARGET), lib, typ,
                data.get("auctionId"), data.get("adUnitCode") or data.get("adUnitPath"),
                data.get("bidder"), cols.get("vendor"), data.get("cpm"), data.get("currency"),
                data.get("size"), data.get("mediaType"), data.get("source"),
                data.get("timeToRespond"), cols.get("status"), payload, t,
            ),
        )  # fmt: skip

    def request(
        self, name: str, t: float, url: str, vendor: str | None, category: str, ms: float,
        *, status: int = 200, method: str = "POST", parsed: dict[str, Any] | None = None,
        target: str = TARGET,
    ) -> int:  # fmt: skip
        self.n += 1
        cur = self.store.db.execute(
            """INSERT INTO requests (run_id, request_id, seq, hop, kind, cdp_session_id, method,
               url, host, resource_type, vendor, category, wall_time, duration_ms, status, outcome)
               VALUES (?, ?, 0, 0, 'http', ?, ?, ?, ?, 'XHR', ?, ?, ?, ?, ?, 'finished')""",
            (self.run, f"r{self.n}", target, method, url, url.split("/")[2], vendor, category,
             t, ms, status),
        )  # fmt: skip
        row = int(cur.lastrowid or 0)
        for parser, data in (parsed or {}).items():
            self.store.db.execute(
                "INSERT INTO parsed (request_row, parser, version, data) VALUES (?, ?, 1, ?)",
                (row, parser, json.dumps(data)),
            )
        self.rows[name] = row
        return row

    def bid(
        self, t: float, auction: str, bidder: str, cpm: float, ad_id: str, **extra: Any
    ) -> None:
        data = {
            "auctionId": auction, "bidder": bidder, "adUnitCode": extra.pop("unit", "div-1"),
            "cpm": cpm, "currency": "USD", "size": "300x250", "mediaType": "banner",
            "source": extra.pop("source", "client"), "timeToRespond": extra.pop("ttr", None),
            "adId": ad_id, "meta": {"advertiserDomains": extra.pop("adomain", None),
                                    "dspName": extra.pop("dsp", None)},
        }  # fmt: skip
        if "request_id" in extra:  # Prebid's requestId: the bidId its bidRequested carried
            data["requestId"] = extra.pop("request_id")
        self.event("prebid", extra.pop("type", "bidResponse"), t, data, **extra)

    def close(self) -> None:
        self.store.db.commit()
        self.store.close()


def build_auction_store(db: Path) -> dict[str, Any]:
    """Two auctions on one page for ad unit div-1:

    A1 (refresh 0): pubmatic wins at $1.84 (rendered, viewable), rubicon bids, ix no bid,
    onetag times out then bids $2.10 late, kueezrtb rejected, ttd_s2s / openx_s2s through
    Prebid Server; GAM joined by hb_adid. A2 (refresh 1): ix no bid, GAM by unit and time,
    empty slot.
    """
    b = Builder(db)
    ad_unit = {"code": "div-1", "mediaTypes": ["banner"], "sizes": [[300, 250]],
               "bidders": ["pubmatic", "rubicon", "ix", "onetag", "kueezrtb", "ttd_s2s",
                           "openx_s2s", "criteo"]}  # fmt: skip
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "timeout": 1500, "adUnits": [ad_unit]})
    for bidder, dt, source in [
        ("ttd_s2s", 0.005, "s2s"), ("openx_s2s", 0.005, "s2s"), ("pubxai_s2s", 0.006, "s2s"),
        ("pubmatic", 0.010, None),
        ("rubicon", 0.012, None), ("ix", 0.014, None), ("onetag", 0.016, None),
        ("kueezrtb", 0.018, None),
    ]:  # fmt: skip
        b.event("prebid", "bidRequested", T0 + dt, {
            "auctionId": A1, "bidder": bidder, "source": source, "timeout": 1500,
            "bids": [{"adUnitCode": "div-1", "bidId": f"{bidder}-1"}],
        })  # fmt: skip
    b.request("pbs", T0 + 0.008, "https://pbs.example/openrtb2/auction", "Prebid Server",
              "prebid_server", 300, parsed={
                  "bid_request": {"format": "openrtb"},
                  "bid_response": {
                      "format": "openrtb", "no_bid": False,
                      "bids": [{"price": 0.95, "currency": "USD", "seat": "ttd_s2s",
                                "adomain": ["brand.example"],
                                "buyers": ["The Trade Desk"], "size": "300x250"}],
                      "pbs": {"responsetimemillis": {"ttd_s2s": 180, "openx_s2s": 120,
                                                     "cache": 3}},
                  },
              })  # fmt: skip
    b.request(
        "pubmatic",
        T0 + 0.020,
        "https://hbopenbid.pubmatic.com/translator",
        "PubMatic",
        "ssp",
        195,
        parsed={"bid_response": {"no_bid": False, "bids": [{"price": 1.84}]}},
    )
    b.request("rubicon", T0 + 0.022, "https://fastlane.rubiconproject.com/a/api", "Magnite",
              "ssp", 380)  # fmt: skip
    b.request(
        "ix",
        T0 + 0.025,
        "https://htlb.casalemedia.com/openrtb/pbjs",
        "Index Exchange",
        "ssp",
        130,
        parsed={"bid_response": {"no_bid": True, "bids": []}},
    )
    b.request("onetag", T0 + 0.030, "https://onetag-sys.com/prebid-request", "OneTag", "ssp",
              1750)  # fmt: skip
    b.request(
        "other-page",
        T0 + 0.021,
        "https://hbopenbid.pubmatic.com/translator",
        "PubMatic",
        "ssp",
        100,
        target="PAGE-2",
    )  # another page's request: never joined
    b.bid(T0 + 0.212, A1, "pubmatic", 1.84, "ad-p", ttr=212, adomain=["ticketmaster.com"],
          dsp="DV360", vendor="PubMatic")  # fmt: skip
    b.bid(T0 + 0.310, A1, "ttd_s2s", 0.9, "ad-t", source="s2s", ttr=300)
    b.event("prebid", "noBid", T0 + 0.310, {"auctionId": A1, "bidder": "openx_s2s",
                                            "adUnitCode": "div-1"})  # fmt: skip
    b.bid(T0 + 0.400, A1, "rubicon", 1.20, "ad-r", ttr=388, vendor="Magnite")
    b.event("prebid", "noBid", T0 + 0.150, {"auctionId": A1, "bidder": "ix", "adUnitCode": "div-1"})
    b.bid(T0 + 0.050, A1, "kueezrtb", 0.01, "ad-k", type="bidRejected",
          status="Bid does not meet price floor")  # fmt: skip
    b.event("prebid", "bidTimeout", T0 + 1.500, {"auctionId": A1, "bidder": "onetag",
                                                 "adUnitCode": "div-1"})  # fmt: skip
    b.event("prebid", "noBid", T0 + 1.501, {"auctionId": A1, "bidder": "onetag",
                                            "adUnitCode": "div-1"})  # fmt: skip
    b.event("prebid", "auctionEnd", T0 + 1.505, {
        "auctionId": A1, "timeout": 1500, "adUnitCodes": ["div-1"],
        "targeting": {"div-1": {"hb_pb": "1.80", "hb_bidder": "pubmatic", "hb_adid": "ad-p",
                                "hb_size": "300x250", "hb_format": ""}},
    })  # fmt: skip
    b.bid(T0 + 1.720, A1, "onetag", 2.10, "ad-o", ttr=1704)  # late
    b.event("gpt", "slotRequested", T0 + 1.550,
            {"adUnitPath": "/123/sidebar", "elementId": "div-1", "hb": {}})  # fmt: skip
    b.request("gam1", T0 + 1.556, GAM_URL, "Google Ad Manager", "ad_server", 96,
              method="GET", parsed={"gam_request": {"kind": "display", "slots": [{
                  "ad_unit": "/123/sidebar",
                  "hb": {"hb_pb": "1.80", "hb_bidder": "pubmatic", "hb_adid": "ad-p"},
                  "targeting": {"refresh_count": "3"},
              }]}})  # fmt: skip
    b.event("gpt", "slotRenderEnded", T0 + 1.705, {
        "adUnitPath": "/123/sidebar", "elementId": "div-1", "isEmpty": False, "size": "300x250",
        "advertiserId": 42,
    }, status="filled")  # fmt: skip
    b.bid(T0 + 1.700, A1, "pubmatic", 1.84, "ad-p", type="bidWon", vendor="PubMatic")
    b.event("prebid", "adRenderSucceeded", T0 + 1.710,
            {"adId": None, "bid": {"adId": "ad-p", "auctionId": A1}})  # fmt: skip
    b.event("gpt", "impressionViewable", T0 + 4.0, {"adUnitPath": "/123/sidebar",
                                                    "elementId": "div-1"})  # fmt: skip

    # A2: the refresh, 30 s later.
    t2 = T0 + 30
    b.event("prebid", "auctionInit", t2, {"auctionId": A2, "timeout": 1500, "adUnits": [ad_unit]})
    b.event("prebid", "bidRequested", t2 + 0.01, {
        "auctionId": A2, "bidder": "ix", "timeout": 1500, "bids": [{"adUnitCode": "div-1"}],
    })  # fmt: skip
    b.event("prebid", "noBid", t2 + 0.2, {"auctionId": A2, "bidder": "ix", "adUnitCode": "div-1"})
    b.event("prebid", "auctionEnd", t2 + 1.0, {"auctionId": A2, "adUnitCodes": ["div-1"],
                                                "targeting": {"div-1": {}}})  # fmt: skip
    b.event("gpt", "slotRequested", t2 + 1.05,
            {"adUnitPath": "/123/sidebar", "elementId": "div-1", "hb": {}})  # fmt: skip
    b.request(
        "gam2",
        t2 + 1.06,
        GAM_URL,
        "Google Ad Manager",
        "ad_server",
        80,
        method="GET",
        parsed={
            "gam_request": {
                "kind": "display",
                "slots": [
                    {"ad_unit": "/123/sidebar", "hb": {}, "targeting": {"refresh_count": "4"}}
                ],
            }
        },
    )
    b.event("gpt", "slotRenderEnded", t2 + 1.2, {
        "adUnitPath": "/123/sidebar", "elementId": "div-1", "isEmpty": True, "size": None,
    }, status="empty")  # fmt: skip
    rows = dict(b.rows)
    session = b.session
    b.close()
    return {"session": session, "rows": rows}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    db = tmp_path_factory.mktemp("auctions") / "winad.db"
    info = build_auction_store(db)
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    info["auctions"] = stitch_session(con, info["session"], Classifier.load_default())
    con.close()
    return info


def _auction(built: dict[str, Any], aid: str) -> dict[str, Any]:
    return next(a for a in built["auctions"] if a["id"] == aid)


def _bidder(a: dict[str, Any], code: str) -> dict[str, Any]:
    return next(b for b in a["bidders"] if b["code"] == code)


def test_two_hook_auctions_in_time_order(built: dict[str, Any]) -> None:
    assert [a["id"] for a in built["auctions"]] == [A1, A2]
    assert [a["n"] for a in built["auctions"]] == [1, 2]
    a = _auction(built, A1)
    assert a["confidence"] == "hook"
    assert a["timeout_ms"] == 1500
    assert a["duration_ms"] == 1505.0
    assert a["not_requested"] == ["criteo"]  # configured on the ad unit, never asked


def test_bid_win_render_and_request_link(built: dict[str, Any]) -> None:
    a = _auction(built, A1)
    p = _bidder(a, "pubmatic")
    assert p["outcome"] == "won" and p["won"]
    assert (p["start_ms"], p["end_ms"], p["ms"]) == (10.0, 212.0, 212)
    assert p["top"]["cpm"] == 1.84 and p["top"]["source"] == "hook"
    assert p["top"]["adomain"] == ["ticketmaster.com"] and p["top"]["dsp"] == "DV360"
    assert [r["row"] for r in p["requests"]] == [built["rows"]["pubmatic"]]  # not PAGE-2's
    assert p["requests"][0]["source"] == "network" and p["join"] == "vendor+time"
    assert p["requests"][0]["network_bids"][0]["cpm"] == 1.84
    r = _bidder(a, "rubicon")
    assert r["outcome"] == "bid" and r["requests"][0]["row"] == built["rows"]["rubicon"]
    # The waterfall's order: the win, then bids by CPM, then the rest.
    assert [b["code"] for b in a["bidders"]][:3] == ["pubmatic", "rubicon", "ttd_s2s"]


def test_no_bid_timeout_late_and_rejected(built: dict[str, Any]) -> None:
    a = _auction(built, A1)
    ix = _bidder(a, "ix")
    assert ix["outcome"] == "no_bid" and ix["end_ms"] == 150.0
    assert ix["requests"][0]["network_no_bid"] is True
    one = _bidder(a, "onetag")
    assert one["outcome"] == "late"  # timed out, then bid after auctionEnd (noBid ignored)
    assert one["end_ms"] == a["duration_ms"]  # the bar stops at the close
    assert one["late_bid"]["cpm"] == 2.10 and one["late_bid"]["t_ms"] == 1720.0
    assert one["top"] is None
    k = _bidder(a, "kueezrtb")
    assert k["outcome"] == "rejected"
    assert k["rejected"][0]["reason"] == "Bid does not meet price floor"
    s = a["summary"]
    assert s["asked"] == 8
    assert s["bid"] == 3  # pubmatic, rubicon, ttd_s2s (in time)
    assert (s["timed_out"], s["late"], s["rejected"]) == (1, 1, 1)
    assert s["top_bid"]["cpm"] == 1.84 and s["top_bid"]["bidder"] == "pubmatic"
    assert [n["level"] for n in a["notes"] if "onetag" in n["text"]] == ["warn"]


def test_prebid_server_seats(built: dict[str, Any]) -> None:
    a = _auction(built, A1)
    assert len(a["pbs"]) == 1
    call = a["pbs"][0]
    assert call["row"] == built["rows"]["pbs"] and call["start_ms"] == 8.0
    seats = {s["seat"]: s for s in call["seats"]}
    assert set(seats) == {"ttd_s2s", "openx_s2s", "pubxai_s2s"}  # not PBS's "cache"
    ttd = seats["ttd_s2s"]
    assert ttd["outcome"] == "bid" and ttd["source"] == "hook" and ttd["hook_bidder"] == "ttd_s2s"
    assert ttd["bids"][0]["cpm"] == 0.95 and ttd["bids"][0]["buyers"] == ["The Trade Desk"]
    assert ttd["hook_bid"]["cpm"] == 0.9  # hook and network both kept; hook wins the outcome
    assert (ttd["ms"], ttd["end_ms"]) == (180, 188.0)
    assert seats["openx_s2s"]["outcome"] == "no_bid" and seats["openx_s2s"]["ms"] == 120
    assert (call["seats_called"], call["seats_bid"]) == (3, 1)
    # Not named in the response: seated by time from the hook, and says so.
    assert seats["pubxai_s2s"]["join"] == "time" and seats["ttd_s2s"]["join"] == "seat"
    assert seats["pubxai_s2s"]["outcome"] == "no_response"
    assert _bidder(a, "ttd_s2s")["pbs_seat"] is True


def test_gam_join_render_and_viewable(built: dict[str, Any]) -> None:
    a = _auction(built, A1)
    (u,) = a["ad_units"]
    assert u["code"] == "div-1" and u["gpt_path"] == "/123/sidebar"
    assert u["refresh_index"] == 0
    assert u["targeting"] == {"hb_pb": "1.80", "hb_bidder": "pubmatic", "hb_adid": "ad-p",
                              "hb_size": "300x250"}  # fmt: skip
    gam = u["gam"]
    assert gam["row"] == built["rows"]["gam1"] and gam["join"] == "hb_adid"
    assert gam["start_ms"] == 1556.0 and gam["hb"]["hb_pb"] == "1.80"
    assert gam["refresh_count"] == "3"
    assert u["render"]["empty"] is False and u["render"]["t_ms"] == 1705.0
    assert u["viewable"]["t_ms"] == 4000.0
    assert u["winner"]["bidder"] == "pubmatic"
    assert u["prebid_render"]["ok"] is True
    assert a["summary"]["result"] == "viewable"
    # The price chain, ending with what WinAd can't see. The network bid names no currency.
    assert {
        "level": "info",
        "text": "div-1: pubmatic won in Prebid. bidder's bid 1.84 → Prebid CPM $1.84 → "
        "GAM price bucket 1.80 → paid: not visible to WinAd.",
    } in a["notes"]


def test_bidder_bid_beside_prebid_cpm(built: dict[str, Any]) -> None:
    a = _auction(built, A1)
    pub = _bidder(a, "pubmatic")["top"]
    # Same price, the network's currency unknown: nothing to explain.
    assert pub["bidder_bid"] == {"cpm": 1.84, "currency": None, "via": "bidder"}
    assert pub["price_step"] == {"kind": "same", "pct": None}
    assert a["ad_units"][0]["winner"]["price_step"] == {"kind": "same", "pct": None}
    ttd = _bidder(a, "ttd_s2s")["top"]
    # Prebid Server returned 0.95 USD; Prebid ran the auction on 0.90: a bid adjustment.
    assert ttd["bidder_bid"] == {"cpm": 0.95, "currency": "USD", "via": "pbs"}
    assert ttd["price_step"] == {"kind": "adjusted", "pct": -5.3}
    seat = next(s for s in a["pbs"][0]["seats"] if s["seat"] == "ttd_s2s")
    assert seat["hook_bid"]["price_step"]["kind"] == "adjusted"  # same bid, shown on the seat
    # rubicon's request has no parsed body: no bidder's bid rather than a guess.
    assert _bidder(a, "rubicon")["top"]["bidder_bid"] is None


def test_price_step_kinds() -> None:
    from winad.analysis.auctions import price_step

    assert price_step(1.0, "USD", 1.004, "USD") == {"kind": "same", "pct": None}
    assert price_step(2.0, "USD", 1.7, "USD") == {"kind": "adjusted", "pct": -15.0}
    assert price_step(1.0, "USD", 1.1, "usd") == {"kind": "adjusted", "pct": 10.0}
    assert price_step(1.0, "EUR", 1.08, "USD") == {"kind": "converted", "pct": None}
    assert price_step(1.0, None, 0.9, "USD") == {"kind": "unclear", "pct": None}
    assert price_step(1.0, None, 1.0, "USD") == {"kind": "same", "pct": None}


def test_pair_bid_never_guesses() -> None:
    from winad.analysis.auctions import _pair_bid

    hook = {"cpm": 1.36, "creative_id": "c1", "size": "300x250"}
    net = [
        {"cpm": 1.40, "creative_id": "c1", "size": "300x250"},
        {"cpm": 1.36, "creative_id": "c1", "size": "728x90"},
        {"cpm": 1.36, "creative_id": "c2", "size": "300x250"},
    ]
    # Same creative id first, then the closest price among those.
    assert _pair_bid(hook, net) is net[1]
    # Creative ids on both sides that never match: no pairing.
    assert _pair_bid({**hook, "creative_id": "zz"}, net) is None
    # No ids: same size, closest price.
    plain = [{"cpm": 0.5, "size": "300x250"}, {"cpm": 2.0, "size": "300x250"}]
    assert _pair_bid({"cpm": 1.9, "size": "300x250"}, plain) is plain[1]
    # Several bids with nothing to tell them apart: no pairing.
    assert _pair_bid({"cpm": 1.0}, [{"cpm": 1.0}, {"cpm": 2.0}]) is None
    assert _pair_bid({"cpm": 1.0}, [{"cpm": 1.2}]) == {"cpm": 1.2}


def test_price_chain_words() -> None:
    from winad.core.money import price_chain

    bid = {
        "cpm": 1.36,
        "currency": "USD",
        "bidder_bid": {"cpm": 1.6, "currency": "USD", "via": "bidder"},
        "price_step": {"kind": "adjusted", "pct": -15.0},
    }
    assert price_chain(bid, "1.30") == (
        "bidder's bid $1.60 → Prebid CPM $1.36 (−15% in Prebid) → GAM price bucket 1.30 → "
        "paid: not visible to WinAd"
    )
    converted = {**bid, "bidder_bid": {"cpm": 1.25, "currency": "EUR", "via": "pbs"},
                 "price_step": {"kind": "converted", "pct": None}}  # fmt: skip
    assert price_chain(converted, None) == (
        "Prebid Server's bid €1.25 → Prebid CPM $1.36 (converted from EUR) → "
        "GAM price bucket not seen → paid: not visible to WinAd"
    )
    assert price_chain({"cpm": 0.5, "currency": None}, None).startswith("Prebid CPM 0.50 →")


def test_refresh_joins_by_unit_and_time(built: dict[str, Any]) -> None:
    a = _auction(built, A2)
    (u,) = a["ad_units"]
    assert u["refresh_index"] == 1
    assert u["gam"]["row"] == built["rows"]["gam2"] and u["gam"]["join"] == "unit+time"
    assert u["render"]["empty"] is True and u["viewable"] is None
    assert a["summary"]["result"] == "empty"
    assert a["summary"]["bid"] == 0 and a["summary"]["winners"] == []


def test_list_row(built: dict[str, Any]) -> None:
    row = list_row(_auction(built, A1))
    assert row["asked"] == 8 and row["bids"] == 3 and row["wins"] == 1
    assert row["top_bid"] == {
        "cpm": 1.84,
        "currency": "USD",
        "bidder": "pubmatic",
        "source": "hook",
    }
    assert row["winner"]["bidder"] == "pubmatic"
    assert row["ad_units"][0]["refresh_count"] == "3"
    assert row["gam"] and row["rendered"] and row["viewable"]
    assert "PubMatic" in row["vendors"]


def test_stitching_is_read_only_and_repeatable(built: dict[str, Any], tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    info = build_auction_store(db)
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)  # writes would fail
    c = Classifier.load_default()
    assert stitch_session(con, info["session"], c) == stitch_session(con, info["session"], c)


# -- fallback: no hooks ------------------------------------------------------------------------


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_inferred_fallback_on_the_redacted_fixture(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db, label="startup"))
    store = Store(db)
    analyse_session(store, session_id)
    rows = [dict(r) for r in store.db.execute(
        "SELECT id, run_id, cdp_session_id, wall_time, duration_ms, method, url, host,"
        " resource_type, vendor, category, status, outcome FROM requests"
        " WHERE category IN ('ssp', 'prebid_server', 'ad_server') AND kind = 'http'"
    )]  # fmt: skip
    expected = find_auctions(rows)
    auctions = stitch_session(store.db, session_id)
    store.close()
    assert expected, "the fixture should hold bid bursts"
    assert len(auctions) == len(expected)
    for a, e in zip(auctions, expected, strict=True):
        assert a["confidence"] == "inferred" and a["id"].startswith("inferred-")
        assert a["time"] == e["start"]
        assert a["summary"]["winners"] == [] and a["summary"]["rendered"] is None
        assert a["timeout_ms"] is None and a["summary"]["timed_out"] is None
        assert all(b["source_of_values"] == "network" for b in a["bidders"])
        assert {b["vendor"] or "unclassified" for b in a["bidders"]} | {
            "Prebid Server" for _ in a["pbs"]
        } >= set(e["bids"]) - {"Prebid Server"}
        for b in a["bidders"]:
            for r in b["requests"]:
                assert r["start_ms"] >= 0
    assert sum(len(a["ad_units"]) for a in auctions) == sum(e["gam_calls"] for e in expected)


# -- count_auctions (the session summary's badge count) ----------------------------------------


def _traffic_run(b: Builder, t0: float) -> None:
    """Hook-less traffic: two bursts on PAGE-1 (a page load with GAM, a refresh), one on PAGE-2,
    and rows that never anchor a burst (a GET bid, a GAM call far from any bid)."""
    b.request("x-pm", t0, "https://hbopenbid.pubmatic.com/translator", "PubMatic", "ssp", 150)
    b.request("x-rb", t0 + 0.5, "https://fastlane.rubiconproject.com/a/api", "Magnite", "ssp",
              200)  # fmt: skip
    b.request("x-gam", t0 + 1.2, GAM_URL, "Google Ad Manager", "ad_server", 90, method="GET")
    b.request("x-get", t0 + 1.5, "https://htlb.casalemedia.com/cygnus", "Index Exchange",
              "ssp", 80, method="GET")  # fmt: skip
    b.request("x-pbs", t0 + 30, "https://pbs.example/openrtb2/auction", "Prebid Server",
              "prebid_server", 300)  # fmt: skip
    b.request("x-p2", t0 + 31, "https://hbopenbid.pubmatic.com/translator", "PubMatic", "ssp",
              120, target="PAGE-2")  # fmt: skip
    b.request("x-gam2", t0 + 60, GAM_URL, "Google Ad Manager", "ad_server", 90, method="GET")


def _counts(db: Path, session: int) -> tuple[dict[str, int], list[dict[str, Any]]]:
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return count_auctions(con, session), stitch_session(con, session)
    finally:
        con.close()


def _by_confidence(auctions: list[dict[str, Any]]) -> dict[str, int]:
    return {k: sum(a["confidence"] == k for a in auctions) for k in ("hook", "inferred")}


def test_count_matches_stitch_for_a_hook_session(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    info = build_auction_store(db)
    counts, auctions = _counts(db, info["session"])
    assert counts == _by_confidence(auctions) == {"hook": 2, "inferred": 0}


def test_count_matches_stitch_for_a_session_without_hooks(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    b = Builder(db)
    _traffic_run(b, T0)
    session = b.session
    b.close()
    counts, auctions = _counts(db, session)
    assert counts == _by_confidence(auctions) == {"hook": 0, "inferred": 3}


def test_count_matches_stitch_for_a_mixed_session(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    b = Builder(db)
    # Run 1: hooks, plus an auction seen only in a bidRequested (a partial one: both its init
    # and its end were missed) and a render, which is no auction.
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    b.event("prebid", "auctionEnd", T0 + 1, {"auctionId": A1, "adUnitCodes": []})
    b.event("prebid", "bidRequested", T0 + 2, {"auctionId": "orphan", "bidder": "ix"})
    b.event("prebid", "adRenderSucceeded", T0 + 3, {"auctionId": "render-only"})
    _traffic_run(b, T0)  # a hook run: its traffic belongs to A1, never inferred
    # Run 2: no hooks.
    b.run = b.store.begin_run(b.session)
    _traffic_run(b, T0 + 1000)
    session = b.session
    b.close()
    counts, auctions = _counts(db, session)
    assert counts == _by_confidence(auctions) == {"hook": 2, "inferred": 3}
    assert {a["id"] for a in auctions if a["confidence"] == "hook"} == {A1, "orphan"}


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_count_matches_stitch_on_the_redacted_fixture(tmp_path: Path) -> None:
    db = tmp_path / "winad.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db, label="startup"))
    store = Store(db)
    analyse_session(store, session_id)
    store.close()
    counts, auctions = _counts(db, session_id)
    assert counts["inferred"] > 0
    assert counts == _by_confidence(auctions)


def test_win_from_a_late_bid_does_not_crash(tmp_path: Path) -> None:
    """A bidder whose only bid came after auctionEnd but still won (session 7: a 500)."""
    db = tmp_path / "winad.db"
    b = Builder(db)
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    b.event("prebid", "bidRequested", T0 + 0.01, {
        "auctionId": A1, "bidder": "ix", "bids": [{"adUnitCode": "div-1", "bidId": "ix-1"}],
    })  # fmt: skip
    b.event("prebid", "auctionEnd", T0 + 1, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    b.bid(T0 + 1.2, A1, "ix", 0.5, "ad-ix")
    b.bid(T0 + 1.3, A1, "ix", 0.5, "ad-ix", type="bidWon")
    session = b.session
    b.close()
    _, auctions = _counts(db, session)
    ix = next(x for a in auctions for x in a["bidders"] if x["code"] == "ix")
    assert ix["outcome"] == "won"


# -- id joins (bid_id, tid) before vendor + time ------------------------------------------

PUBMATIC_URL = "https://hbopenbid.pubmatic.com/translator"
RUBICON_URL = "https://fastlane.rubiconproject.com/a/api"
PBS_URL = "https://pbs.example/openrtb2/auction"


def _requested(
    b: Builder,
    t: float,
    auction: str,
    bidder: str,
    bid_id: str | None = None,
    txn: str | None = None,
) -> None:
    bids = [
        {
            "adUnitCode": "div-1",
            **({"bidId": bid_id} if bid_id else {}),
            **({"transactionId": txn} if txn else {}),
        }
    ]
    b.event("prebid", "bidRequested", t, {"auctionId": auction, "bidder": bidder, "bids": bids})


def _ids(**ids: list[str]) -> dict[str, Any]:
    return {"bid_request": {"format": "openrtb", "auction_ids": [], "bid_ids": [], **ids}}


def _stitched(b: Builder) -> tuple[dict[str, int], dict[str, dict[str, Any]]]:
    """Close the builder; its rows by name and its auctions by id."""
    rows, session, db = dict(b.rows), b.session, b.db
    b.close()
    _, auctions = _counts(db, session)
    return rows, {a["id"]: a for a in auctions}


def test_overlapping_auctions_split_by_tid(tmp_path: Path) -> None:
    """Two auctions 50 ms apart, both asking PubMatic, and the second auction's request
    leaves first. Time alone gave both rows to the first auction; the auction id splits them.
    The Prebid Server call goes to the auction it names, not the one whose window it is in."""
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    b.event("prebid", "auctionInit", T0 + 0.05, {"auctionId": A2, "adUnits": []})
    _requested(b, T0 + 0.01, A1, "pubmatic")
    _requested(b, T0 + 0.06, A2, "pubmatic")
    b.request("p2", T0 + 0.065, PUBMATIC_URL, "PubMatic", "ssp", 100, parsed=_ids(auction_ids=[A2]))
    b.request("p1", T0 + 0.07, PUBMATIC_URL, "PubMatic", "ssp", 100, parsed=_ids(auction_ids=[A1]))
    b.request("pbs", T0 + 0.02, PBS_URL, "Prebid Server", "prebid_server", 200,
              parsed=_ids(auction_ids=[A2]))  # fmt: skip
    b.event("prebid", "auctionEnd", T0 + 1.5, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    b.event("prebid", "auctionEnd", T0 + 1.55, {"auctionId": A2, "adUnitCodes": ["div-1"]})
    rows, auctions = _stitched(b)
    p1, p2 = _bidder(auctions[A1], "pubmatic"), _bidder(auctions[A2], "pubmatic")
    assert [r["row"] for r in p1["requests"]] == [rows["p1"]] and p1["join"] == "tid"
    assert [r["row"] for r in p2["requests"]] == [rows["p2"]] and p2["join"] == "tid"
    assert auctions[A1]["pbs"] == []
    assert [(c["row"], c["join"]) for c in auctions[A2]["pbs"]] == [(rows["pbs"], "tid")]


def test_unknown_tid_falls_back_to_time(tmp_path: Path) -> None:
    """A tid that is no hook auction's (TIDs off: a random UUID) joins by vendor + time."""
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    _requested(b, T0 + 0.01, A1, "pubmatic")
    b.request("p", T0 + 0.02, PUBMATIC_URL, "PubMatic", "ssp", 100,
              parsed=_ids(auction_ids=["ffffffff-0000-4000-8000-00000000ffff"]))  # fmt: skip
    b.request("pbs", T0 + 0.02, PBS_URL, "Prebid Server", "prebid_server", 200)
    b.event("prebid", "auctionEnd", T0 + 1, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    rows, auctions = _stitched(b)
    p = _bidder(auctions[A1], "pubmatic")
    assert [r["row"] for r in p["requests"]] == [rows["p"]] and p["join"] == "vendor+time"
    assert [(c["row"], c["join"]) for c in auctions[A1]["pbs"]] == [(rows["pbs"], "time")]


def test_time_join_never_takes_a_row_naming_another_auction(tmp_path: Path) -> None:
    """A1's Magnite request carries no ids and leaves late; A2's (tid A2) is nearer A1's
    bidRequested. The time join skips A2's row and finds A1's own."""
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    b.event("prebid", "auctionInit", T0 + 0.3, {"auctionId": A2, "adUnits": []})
    _requested(b, T0 + 0.01, A1, "rubicon")
    _requested(b, T0 + 0.31, A2, "rubicon")
    b.request("r2", T0 + 0.32, RUBICON_URL, "Magnite", "ssp", 100, parsed=_ids(auction_ids=[A2]))
    b.request("r1", T0 + 0.50, RUBICON_URL, "Magnite", "ssp", 100, parsed=_ids())
    b.event("prebid", "auctionEnd", T0 + 1.5, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    b.event("prebid", "auctionEnd", T0 + 1.8, {"auctionId": A2, "adUnitCodes": ["div-1"]})
    rows, auctions = _stitched(b)
    r1, r2 = _bidder(auctions[A1], "rubicon"), _bidder(auctions[A2], "rubicon")
    assert [r["row"] for r in r1["requests"]] == [rows["r1"]] and r1["join"] == "vendor+time"
    assert [r["row"] for r in r2["requests"]] == [rows["r2"]] and r2["join"] == "tid"


def test_transaction_id_splits_overlapping_auctions_for_ad_unit_only_bidders(
    tmp_path: Path,
) -> None:
    """Smaato sends only the ad unit's transaction id. Two auctions 50 ms apart both ask it,
    and the second auction's request leaves first: time alone crosses them. The transaction
    id puts each request on its own auction. Another vendor carrying the same id (every
    bidder asked for the unit gets it) is not Smaato's request."""
    smaato = "https://prebid.ad.smaato.net/oapi/prebid"
    tx1, tx2 = "tx-1111-aaaa", "tx-2222-bbbb"
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    b.event("prebid", "auctionInit", T0 + 0.05, {"auctionId": A2, "adUnits": []})
    _requested(b, T0 + 0.01, A1, "smaato", txn=tx1)
    _requested(b, T0 + 0.06, A2, "smaato", txn=tx2)
    _requested(b, T0 + 0.01, A1, "pubmatic", txn=tx1)
    b.request("s2", T0 + 0.065, smaato, "Smaato", "ssp", 100, parsed=_ids(transaction_ids=[tx2]))
    b.request("s1", T0 + 0.07, smaato, "Smaato", "ssp", 100, parsed=_ids(transaction_ids=[tx1]))
    b.request("p1", T0 + 0.02, PUBMATIC_URL, "PubMatic", "ssp", 100,
              parsed=_ids(transaction_ids=[tx1]))  # fmt: skip
    b.event("prebid", "auctionEnd", T0 + 1.5, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    b.event("prebid", "auctionEnd", T0 + 1.55, {"auctionId": A2, "adUnitCodes": ["div-1"]})
    rows, auctions = _stitched(b)
    s1, s2 = _bidder(auctions[A1], "smaato"), _bidder(auctions[A2], "smaato")
    assert [r["row"] for r in s1["requests"]] == [rows["s1"]] and s1["join"] == "transaction_id"
    assert [r["row"] for r in s2["requests"]] == [rows["s2"]] and s2["join"] == "transaction_id"
    p1 = _bidder(auctions[A1], "pubmatic")
    assert [r["row"] for r in p1["requests"]] == [rows["p1"]] and p1["join"] == "transaction_id"
    assert "_txn_ids" not in s1


def test_without_hook_transaction_ids_the_time_join_still_runs(tmp_path: Path) -> None:
    """A capture from before the hooks kept transactionId: the body's id matches nothing, and
    the bidder joins by vendor + time as it always did."""
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    _requested(b, T0 + 0.01, A1, "smaato")
    b.request("s", T0 + 0.02, "https://prebid.ad.smaato.net/oapi/prebid", "Smaato", "ssp", 100,
              parsed=_ids(transaction_ids=["tx-1111-aaaa"]))  # fmt: skip
    b.event("prebid", "auctionEnd", T0 + 1, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    rows, auctions = _stitched(b)
    s = _bidder(auctions[A1], "smaato")
    assert [r["row"] for r in s["requests"]] == [rows["s"]] and s["join"] == "vendor+time"


def test_bid_id_joins_a_bidder_with_no_known_vendor(tmp_path: Path) -> None:
    """The bidId in the body joins any bidder, even one no rule names, outside the window."""
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    _requested(b, T0 + 0.01, A1, "mysterybidder", bid_id="3f2a9c81d0e4b7")
    b.request("m", T0 + 1.8, "https://bid.mystery.example/pbjs", None, "ssp", 100,
              parsed=_ids(bid_ids=["3f2a9c81d0e4b7"]))  # fmt: skip
    b.event("prebid", "auctionEnd", T0 + 2, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    rows, auctions = _stitched(b)
    m = _bidder(auctions[A1], "mysterybidder")
    assert m["vendor"] is None
    assert [r["row"] for r in m["requests"]] == [rows["m"]] and m["join"] == "bid_id"


# -- GAM video calls (pubads, /gampad/live/ads) join like any GAM ad call --------------------

VIDEO_PARAMS = "iu=%2F123%2Fvideo&sz=640x360&cust_params=hb_bidder%3Dix%26hb_adid%3Dad-v"
GAM_VIDEO_URL = f"https://pubads.g.doubleclick.net/gampad/ads?{VIDEO_PARAMS}&output=vast"


@pytest.mark.parametrize(
    ("url", "category"),
    [
        (GAM_VIDEO_URL, "video"),  # the rules class pubads' calls as video
        (f"https://pubads.g.doubleclick.net/gampad/live/ads?{VIDEO_PARAMS}", "video"),
        (f"https://securepubads.g.doubleclick.net/gampad/live/ads?{VIDEO_PARAMS}", "ad_server"),
    ],
)
def test_gam_video_call_joins_by_hb_adid(tmp_path: Path, url: str, category: str) -> None:
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": [{"code": "div-1"}]})
    _requested(b, T0 + 0.01, A1, "ix")
    b.bid(T0 + 0.2, A1, "ix", 1.0, "ad-v")
    b.event("prebid", "auctionEnd", T0 + 1.0, {
        "auctionId": A1, "adUnitCodes": ["div-1"],
        "targeting": {"div-1": {"hb_adid": "ad-v", "hb_pb": "1.00"}},
    })  # fmt: skip
    b.request("gam", T0 + 1.1, url, "Google Ad Manager (video)", category, 90, method="GET")
    rows, auctions = _stitched(b)
    (unit,) = auctions[A1]["ad_units"]
    assert unit["gam"] is not None
    assert unit["gam"]["row"] == rows["gam"] and unit["gam"]["join"] == "hb_adid"
    assert unit["gam"]["hb"]["hb_adid"] == "ad-v"
    assert auctions[A1]["summary"]["gam"] is True


def test_gam_video_call_anchors_a_burst_in_a_run_without_hooks(tmp_path: Path) -> None:
    """Hook-less traffic: a bid, a video GAM call 1.5 s later, a bid 1.5 s after that make one
    burst only if the video call counts as an anchor. The count and the stitcher agree."""
    b = Builder(tmp_path / "winad.db")
    b.request("bid1", T0, PUBMATIC_URL, "PubMatic", "ssp", 100)
    b.request("gam", T0 + 1.5, GAM_VIDEO_URL, "Google Ad Manager (video)", "video", 90,
              method="GET")  # fmt: skip
    b.request("bid2", T0 + 3.0, PUBMATIC_URL, "PubMatic", "ssp", 100)
    rows, session, db = dict(b.rows), b.session, b.db
    b.close()
    counts, auctions = _counts(db, session)
    assert counts == _by_confidence(auctions) == {"hook": 0, "inferred": 1}
    (unit,) = auctions[0]["ad_units"]
    assert unit["gam"]["row"] == rows["gam"] and unit["gam"]["join"] == "inferred"


# -- pairing a hook bid with the bidder's own bid: by id first, price last -------------------


def test_pair_bid_uses_the_request_id_before_size_or_price() -> None:
    from winad.analysis.auctions import _pair_bid

    hook = {"cpm": 1.36, "request_id": "req-b", "size": "300x250"}
    net = [
        {"cpm": 1.36, "bid_id": "req-a", "size": "300x250"},  # the closest price, another imp's
        {"cpm": 0.50, "bid_id": "req-b", "size": "300x250"},
    ]
    assert _pair_bid(hook, net) is net[1]
    # OpenRTB's own name for the id
    by_impid = [{"cpm": 0.5, "impid": "req-b"}, {"cpm": 1.4, "impid": "req-a"}]
    assert _pair_bid(hook, by_impid) is by_impid[0]
    # Two bids answer the one imp: the closest price among those
    twice = [{"cpm": 1.0, "bid_id": "req-b"}, {"cpm": 1.3, "bid_id": "req-b"}, {"cpm": 1.36}]
    assert _pair_bid(hook, twice) is twice[1]


def test_pair_bid_keeps_its_old_rules_when_an_id_matches_nothing() -> None:
    from winad.analysis.auctions import _pair_bid

    # Ids on both sides that never meet prove nothing (PBS names imps by ad unit): the old
    # rules apply, and several bids with nothing to tell them apart still pair with none.
    hook = {"cpm": 1.0, "request_id": "zz"}
    assert _pair_bid(hook, [{"cpm": 1.0, "bid_id": "a"}, {"cpm": 2.0, "bid_id": "b"}]) is None
    only = [{"cpm": 1.2, "bid_id": "a"}]
    assert _pair_bid(hook, only) is only[0]


def test_pair_bid_reads_a_prebid_server_imp_id_as_the_ad_unit() -> None:
    from winad.analysis.auctions import _pair_bid

    hook = {"cpm": 0.9, "unit": "div-1"}
    net = [{"cpm": 0.5, "bid_id": "div-2"}, {"cpm": 0.95, "bid_id": "div-1"}]
    assert _pair_bid(hook, net, via="pbs") is net[1]
    # a client adapter's imp id is the bidId, never an ad unit code
    assert _pair_bid(hook, net) is None


def test_hook_bids_pair_with_the_bidders_bids_by_request_id(tmp_path: Path) -> None:
    """One bidder, two ad units, two bids of the same size; the price of unit 1's bid is
    nearer to the other unit's bid than to its own, so only the ids tell them apart."""
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "adUnits": []})
    b.event("prebid", "bidRequested", T0 + 0.01, {
        "auctionId": A1, "bidder": "pubmatic", "bids": [
            {"adUnitCode": "div-1", "bidId": "pm-req-1"},
            {"adUnitCode": "div-2", "bidId": "pm-req-2"},
        ],
    })  # fmt: skip
    b.request("pm", T0 + 0.02, PUBMATIC_URL, "PubMatic", "ssp", 150, parsed={
        **_ids(bid_ids=["pm-req-1", "pm-req-2"]),
        "bid_response": {"no_bid": False, "bids": [
            {"price": 1.30, "currency": "USD", "size": "300x250", "bid_id": "pm-req-1"},
            {"price": 1.06, "currency": "USD", "size": "300x250", "bid_id": "pm-req-2"},
        ]},
    })  # fmt: skip
    b.bid(T0 + 0.2, A1, "pubmatic", 1.00, "ad-1", unit="div-1", request_id="pm-req-1")
    b.bid(T0 + 0.2, A1, "pubmatic", 1.05, "ad-2", unit="div-2", request_id="pm-req-2")
    b.event("prebid", "auctionEnd", T0 + 1.0, {"auctionId": A1, "adUnitCodes": ["div-1", "div-2"]})
    _, auctions = _stitched(b)
    bids = {x["unit"]: x for x in _bidder(auctions[A1], "pubmatic")["bids"]}
    assert bids["div-1"]["request_id"] == "pm-req-1"
    assert bids["div-1"]["bidder_bid"] == {"cpm": 1.30, "currency": "USD", "via": "bidder"}
    assert bids["div-2"]["bidder_bid"] == {"cpm": 1.06, "currency": "USD", "via": "bidder"}


# -- partial auctions: kept, and marked ------------------------------------------------------


def test_an_auction_with_neither_init_nor_end_is_kept_and_marked_partial(tmp_path: Path) -> None:
    """Attached after the auction began, and stopped before it closed."""
    b = Builder(tmp_path / "winad.db")
    _requested(b, T0 + 0.01, A1, "pubmatic", bid_id="pm-req-1")
    b.bid(T0 + 0.2, A1, "pubmatic", 1.0, "ad-1")
    b.bid(T0 + 0.3, A1, "pubmatic", 1.0, "ad-1", type="bidWon")
    b.event("prebid", "adRenderSucceeded", T0 + 0.4,
            {"adId": None, "bid": {"adId": "ad-1", "auctionId": A1}})  # fmt: skip
    db, session = b.db, b.session
    b.close()
    counts, auctions = _counts(db, session)
    assert counts == _by_confidence(auctions) == {"hook": 1, "inferred": 0}
    a = auctions[0]
    assert a["id"] == A1 and a["confidence"] == "hook"
    assert a["partial"] == ["auctionInit", "auctionEnd"]
    # It starts at the first event seen; with no init or end, its length and timeout are unknown.
    assert a["time"] == T0 + 0.01 and a["ended"] is False
    assert a["duration_ms"] is None and a["timeout_ms"] is None
    assert [u["code"] for u in a["ad_units"]] == ["div-1"]  # from the bid events
    assert a["ad_units"][0]["prebid_render"]["ok"] is True
    p = _bidder(a, "pubmatic")
    assert p["outcome"] == "won" and p["start_ms"] == 0.0 and p["top"]["t_ms"] == 190.0
    assert a["summary"]["result"] == "rendered"  # Prebid's own render, seen without a close
    assert any("auctionInit" in n["text"] and "auctionEnd" in n["text"] for n in a["notes"])
    assert list_row(a)["partial"] == ["auctionInit", "auctionEnd"]


def test_an_auction_without_its_init_starts_at_the_first_event_seen(tmp_path: Path) -> None:
    """A late attach: the hooks saw a bid, then the end. Times run from the first event, not
    from the end (which put every bid before time zero)."""
    b = Builder(tmp_path / "winad.db")
    b.bid(T0 + 0.2, A1, "pubmatic", 1.0, "ad-1")
    b.event("prebid", "auctionEnd", T0 + 1.0, {"auctionId": A1, "adUnitCodes": ["div-1"]})
    _, auctions = _stitched(b)
    a = auctions[A1]
    assert a["partial"] == ["auctionInit"] and a["ended"] is True
    assert a["time"] == T0 + 0.2 and a["end_time"] == T0 + 1.0
    assert a["duration_ms"] is None  # the start was missed, so the length is not known
    assert _bidder(a, "pubmatic")["top"]["t_ms"] == 0.0
    assert [n["text"] for n in a["notes"] if "auctionInit" in n["text"]]


def test_an_auction_without_its_end_is_marked_partial(tmp_path: Path) -> None:
    """A capture stopped mid-auction: the init and the bids it saw."""
    b = Builder(tmp_path / "winad.db")
    b.event("prebid", "auctionInit", T0, {"auctionId": A1, "timeout": 1500, "adUnits": []})
    _requested(b, T0 + 0.01, A1, "pubmatic")
    b.bid(T0 + 0.2, A1, "pubmatic", 1.0, "ad-1")
    _, auctions = _stitched(b)
    a = auctions[A1]
    assert a["partial"] == ["auctionEnd"] and a["ended"] is False
    assert a["time"] == T0 and a["timeout_ms"] == 1500
    assert [n["text"] for n in a["notes"] if "auctionEnd" in n["text"]]


def test_a_whole_auction_is_not_partial(built: dict[str, Any]) -> None:
    a = _auction(built, A1)
    assert "partial" not in a and list_row(a)["partial"] == []
