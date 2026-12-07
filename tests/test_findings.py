"""The findings engine (analysis/findings.py): every flag becomes a finding, evidence queries
return the rows behind them, hook-based rules, capture trust, insights, KPIs, baseline."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from winad.analysis import checks, findings
from winad.analysis.run import analyse_session
from winad.capture.offline import replay_recording
from winad.capture.records import AdEventRecord, BodyRecord, ConsoleRecord, RequestRecord
from winad.core.classifier import Classifier
from winad.storage.db import Item, Store

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"
PAGE = "P1"
EIDS = {"user": {"ext": {"eids": [{"source": "id5-sync.com"}]}}}

# -- a synthetic session with Prebid hook events (the redacted fixture has none) --------------


def req(rid: str, url: str, *, request: Any = None, response: Any = None, status: int | None = 200,
        method: str = "POST", t: float = 0.0, **kw: Any) -> RequestRecord:  # fmt: skip
    r = RequestRecord(request_id=rid, seq=0, hop=0, session_id=PAGE, url=url, method=method,
                      status=status, outcome=kw.pop("outcome", "finished"),
                      wall_time=time.time() + t, start_ts=1.0, end_ts=1.2,
                      mime_type="application/json", **kw)  # fmt: skip
    if request is not None:
        r.post_data = json.dumps(request)
        r.has_post_data = True
        r.bodies.append(BodyRecord("request", None, len(r.post_data), "h", r.post_data.encode()))
    if response is not None:
        text = response if isinstance(response, str) else json.dumps(response)
        r.bodies.append(BodyRecord("response", "application/json", len(text), "h", text.encode()))
    return r


def ev(type_: str, t: float, auction: str | None = None, bidder: str | None = None,
       ad_unit: str | None = None, data: dict | None = None, cpm: float | None = None,
       status: str | None = None, library: str = "prebid") -> AdEventRecord:  # fmt: skip
    return AdEventRecord(library, type_, PAGE, 1000.0 + t, "9.19.0", "pbjs", auction, ad_unit,
                         bidder, cpm=cpm, currency="USD" if cpm is not None else None,
                         status=status, payload={"data": data or {}})  # fmt: skip


def requested(auction: str, bidder: str, bids: list[tuple[str, str]], t: float) -> AdEventRecord:
    return ev("bidRequested", t, auction, bidder, data={
        "auctionId": auction, "bidder": bidder,
        "bids": [{"bidId": b, "adUnitCode": u} for b, u in bids],
    })  # fmt: skip


def outcome(
    type_: str, auction: str, bidder: str, bid: str, unit: str, t: float, **kw: Any
) -> AdEventRecord:
    data = {
        "auctionId": auction,
        "bidder": bidder,
        "bidId": bid,
        "adUnitCode": unit,
        **kw.pop("data", {}),
    }
    return ev(type_, t, auction, bidder, unit, data=data, **kw)


def build_session(store: Store, *, label: str = "test", lean: bool = False) -> int:
    """A session with Prebid and GPT hook events, failing ID calls with CORS console errors,
    a late bid, a failed render, an unknown host and capture-health problems. `lean` makes a
    smaller baseline-like session (fewer bidders, no OpenX)."""
    sid = store.begin_session("medal", label)
    run = store.begin_run(sid)
    banner = {"imp": [{"id": "1", "banner": {"format": [{"w": 300, "h": 250}]}}], **EIDS}
    kueez = {"results": [{"cpm": 0.3, "width": 300, "height": 250}]}
    records: list[RequestRecord] = [
        *[req(f"k{i}", "https://exchange.kueezrtb.com/prebid/multi/1",
              request={"bidId": "b", "sizes": ["300x250"]}, response=kueez) for i in range(10)],
    ]  # fmt: skip
    events: list[AdEventRecord] = []
    if not lean:
        records += [
            # OpenX: asked 6 times over HTTP, never bids
            *[req(f"o{i}", "https://rtb.openx.net/openrtbb/prebidjs", request=banner, response="")
              for i in range(6)],
            # LiveRamp envelope: 4 of 5 blocked by CORS
            *[req(f"l{i}", "https://api.rlcdn.com/api/identity/envelope?pid=1", method="GET",
                  status=None, outcome="failed", error_text="net::ERR_FAILED",
                  cors_error={"corsError": "MissingAllowOriginHeader"}) for i in range(4)],
            req("l9", "https://api.rlcdn.com/api/identity/envelope?pid=1", method="GET"),
            # an unclassified host the ad page posts to, and a partial row
            req("x1", "https://i.mystery.example/1a", ad_context=True),
            req("p1", "https://cdn.example/lib.js", method="GET", partial=True),
        ]  # fmt: skip
        events += [
            ev("auctionInit", 0, "A1"), ev("auctionInit", 10, "A2"),
            # A1: OpenX 3 bids requested, all no-bid, 2 timed out (Prebid fires noBid for
            # timed-out bids too); Kueez bids and wins; IX times out and answers late.
            requested("A1", "openx", [("o1", "ad-1"), ("o2", "ad-2"), ("o3", "ad-3")], 0.1),
            requested("A1", "kueezrtb", [("k1", "ad-1")], 0.1),
            requested("A1", "ix", [("x1", "ad-2")], 0.1),
            *[outcome("noBid", "A1", "openx", b, "ad-1", 1.0) for b in ("o1", "o2", "o3")],
            outcome("bidTimeout", "A1", "openx", "o1", "ad-1", 1.9),
            outcome("bidTimeout", "A1", "openx", "o2", "ad-2", 1.9),
            outcome("bidTimeout", "A1", "ix", "x1", "ad-2", 1.9),
            outcome("bidResponse", "A1", "kueezrtb", "k1", "ad-1", 0.8, cpm=1.5, data={
                "adId": "K1", "meta": {"advertiserDomains": ["brand.example"]}}),
            ev("auctionEnd", 2.0, "A1"),
            outcome("bidResponse", "A1", "ix", "x1", "ad-2", 2.5, cpm=2.5, data={"adId": "X1"}),
            outcome("bidWon", "A1", "kueezrtb", "k1", "ad-1", 2.1, cpm=1.5, data={
                "adId": "K1", "meta": {"advertiserDomains": ["brand.example"]}}),
            ev("adRenderSucceeded", 2.2, "A1", data={"adId": None, "bid": {"adId": "K1"}}),
            # A2: OpenX 3 more, one timeout; Kueez wins but the render fails
            requested("A2", "openx", [("o4", "ad-1"), ("o5", "ad-2"), ("o6", "ad-3")], 10.1),
            requested("A2", "kueezrtb", [("k2", "ad-1")], 10.1),
            *[outcome("noBid", "A2", "openx", b, "ad-1", 11.0) for b in ("o4", "o5", "o6")],
            outcome("bidTimeout", "A2", "openx", "o4", "ad-1", 11.9),
            outcome("bidResponse", "A2", "kueezrtb", "k2", "ad-1", 10.8, cpm=0.5, data={"adId": "K2"}),
            ev("auctionEnd", 12.0, "A2"),
            outcome("bidWon", "A2", "kueezrtb", "k2", "ad-1", 12.1, cpm=0.5, data={"adId": "K2"}),
            ev("adRenderFailed", 12.2, "A2", "kueezrtb", "ad-1", cpm=0.5, status="exception"),
            # GPT: two slots, one filled and viewable
            ev("slotRenderEnded", 2.3, library="gpt", status="filled", ad_unit="/1/a"),
            ev("slotRenderEnded", 12.3, library="gpt", status="empty", ad_unit="/1/b"),
            ev("impressionViewable", 3.0, library="gpt", ad_unit="/1/a"),
        ]  # fmt: skip
    else:
        events += [
            ev("auctionInit", 0, "B1"),
            requested("B1", "kueezrtb", [("k1", "ad-1"), ("k2", "ad-2")], 0.1),
            outcome("bidResponse", "B1", "kueezrtb", "k1", "ad-1", 0.5, cpm=1.0, data={"adId": "K1"}),
            outcome("noBid", "B1", "kueezrtb", "k2", "ad-2", 0.5),
            ev("auctionEnd", 1.0, "B1"),
            outcome("bidWon", "B1", "kueezrtb", "k1", "ad-1", 1.1, cpm=1.0, data={"adId": "K1"}),
            ev("adRenderSucceeded", 1.2, "B1", data={"adId": "K1"}),
            ev("slotRenderEnded", 1.3, library="gpt", status="filled", ad_unit="/1/a"),
        ]  # fmt: skip
    console: list[ConsoleRecord] = []
    if not lean:
        cors = ("Access to fetch at 'https://api.rlcdn.com/api/identity/envelope?pid=1' from origin "
                "'https://medal.tv' has been blocked by CORS policy: No 'Access-Control-Allow-Origin'")  # fmt: skip
        console = [
            *[ConsoleRecord("log", "error", cors, PAGE, time.time(), "javascript") for _ in range(4)],
            *[ConsoleRecord("log", "error", "Failed to load resource: net::ERR_FAILED", PAGE,
                            time.time(), "network", url="https://server.cpmstar.com/view.aspx?x=1")
              for _ in range(3)],
            ConsoleRecord("log", "error", "Uncaught TypeError: x is undefined", PAGE, time.time(),
                          "javascript", url="https://medal.tv/ads/page"),
        ]  # fmt: skip
    store.write_batch(
        [Item("request", run, r) for r in records]
        + [Item("ad_event", run, e) for e in events]
        + [Item("console", run, c) for c in console]
    )
    if not lean:
        store.db.execute(
            "INSERT INTO targets (run_id, cdp_session_id, target_id, type, attached_late)"
            " VALUES (?, 'T9', 'T9', 'iframe', 1)",
            (run,),
        )
        store.db.execute(
            "UPDATE runs SET stats = ? WHERE id = ?",
            (json.dumps({"late_attaches": 1, "pauses": {"median_ms": 1500, "p95_ms": 4000}}), run),
        )
    started = store.db.execute("SELECT started_at FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
    store.end_session(sid, "test", ended_at=started + 600)
    analyse_session(store, sid)
    return sid


@pytest.fixture
def synthetic(tmp_path: Path) -> tuple[sqlite3.Connection, int]:
    store = Store(tmp_path / "w.db")
    sid = build_session(store)
    store.close()
    db = sqlite3.connect(tmp_path / "w.db")
    db.row_factory = sqlite3.Row
    return db, sid


def by_rule(result: findings.Result) -> dict[str, list[findings.Finding]]:
    out: dict[str, list[findings.Finding]] = {}
    for f in result.findings:
        out.setdefault(f.rule, []).append(f)
    return out


# -- the over-100% fix, through the engine's inputs -----------------------------------------------


def test_hook_counts_are_per_bid_and_never_pass_100_percent(synthetic) -> None:
    db, sid = synthetic
    data = checks.SessionData.from_db(db, sid)
    rows = {r["vendor"]: r for r in checks.overview(data)["vendors"]}
    openx = rows["OpenX"]
    assert openx["hook_bidder_requests"] == 2  # one bidRequested per auction...
    assert openx["hook_requested"] == 6  # ...listing 3 bids each
    assert (openx["hook_timeouts"], openx["hook_no_bids"], openx["hook_bids"]) == (3, 3, 0)
    ix = rows["Index Exchange"]
    assert (ix["hook_requested"], ix["hook_timeouts"], ix["hook_bids"], ix["hook_late_bids"]) == (
        1,
        1,
        1,
        1,
    )
    for row in rows.values():
        c = checks.bidder_counts(row)
        assert c["bids"] <= c["asked"] and c["no_bids"] <= c["asked"]
        assert (c["timeouts"] or 0) <= c["asked"]
    timeout_flags = [f for f in checks.overview(data)["flags"] if f["rule"] == "bidder.timeouts"]
    assert [f["message"] for f in timeout_flags] == [
        "timed out on 3 of 6 bids requested (50.0%, Prebid hooks)"
    ]


# -- findings ---------------------------------------------------------------------------------


def test_every_flag_becomes_a_finding(synthetic) -> None:
    db, sid = synthetic
    result = findings.session_findings(db, sid, Classifier.load_default())
    carried = {m for f in result.findings for m in f.flags}
    for flag in result.context.flags:
        assert f"{flag['topic']}: {flag['message']}" in carried, flag


def test_rules_and_ranking(synthetic) -> None:
    db, sid = synthetic
    result = findings.session_findings(db, sid, Classifier.load_default())
    rules = by_rule(result)
    assert set(rules) >= {
        "ids.provider_failing", "bidder.silent", "bidder.timeouts", "bid.late", "render.failed",
        "console.vendor_errors", "host.unclassified_post", "capture.late_attach",
        "capture.slow_attach", "capture.partial", "insight.highest_bid", "insight.top_advertisers",
    }  # fmt: skip
    # LiveRamp's failures are reported once, as the ID provider failing (not vendor.failing)
    assert "vendor.failing" not in rules
    [lr] = rules["ids.provider_failing"]
    assert lr.severity == "critical" and lr.subject == "LiveRamp"
    assert lr.title == "LiveRamp ID calls blocked by CORS"
    assert "4 of 5 requests failed (80%)" in lr.detail and "4 requests blocked by CORS" in lr.detail
    assert lr.evidence["console"]["cors"] == 4 and lr.evidence["source"] == "network + console"
    assert lr.flags == ["LiveRamp: 4 of 5 requests failed (80.0%)"]
    # console errors attributed through the URL they mention, grouped by message
    [cpm] = rules["console.vendor_errors"]
    assert cpm.subject == "CPMStar" and cpm.evidence["count"] == 3
    assert "Failed to load resource: net::ERR_FAILED" in cpm.detail
    [t] = rules["bidder.timeouts"]
    assert t.subject == "OpenX" and t.severity == "critical" and t.confidence == "hook"
    assert t.title == "OpenX times out on 50% of bids requested"
    assert t.impact["auctions_share"] == 1.0  # timeouts in both auctions
    [late] = rules["bid.late"]
    assert late.subject == "Index Exchange" and late.auction == "A1"
    assert late.as_dict()["auction"] == "A1"
    assert "Prebid CPM $2.50, 500 ms late, higher than the bid that won" in late.detail
    assert late.impact["value_at_risk"] == [
        {"currency": "USD", "value": 0.0025, "upper_bound": True}
    ]
    [render] = rules["render.failed"]
    assert render.title == "Ad render failed 1 time" and "exception" in render.detail
    [best] = rules["insight.highest_bid"]
    assert best.title == "Highest Prebid CPM: $2.50 from Index Exchange"
    [adv] = rules["insight.top_advertisers"]
    assert adv.title == "Top advertiser: brand.example (1 win)"
    # ranked: severity first
    ranks = [findings.SEVERITIES.index(f.severity) for f in result.findings]
    assert ranks == sorted(ranks)
    assert result.findings[0].severity == "critical"


def test_evidence_queries_compile_and_return_the_rows(synthetic) -> None:
    db, sid = synthetic
    result = findings.session_findings(db, sid, Classifier.load_default())
    for f in result.findings:
        e = f.evidence
        assert e["query_errors"] == [], (f.rule, e["query"])
        if e["query"] and e["source"] in ("capture",):
            continue
        if e["query"]:
            assert e["rows"] is not None
    rules = by_rule(result)
    lr = rules["ids.provider_failing"][0].evidence
    assert lr["query"] == "vendor:LiveRamp is:failed" and lr["rows"] == 4 and lr["exact"]
    silent = rules["bidder.silent"][0].evidence
    assert silent["rows"] == 6 and silent["exact"]  # OpenX's 6 HTTP bid requests
    host = rules["host.unclassified_post"][0].evidence
    assert host["rows"] == 1 and host["exact"] and host["row"] is not None
    url = db.execute("SELECT url FROM requests WHERE id = ?", (host["row"],)).fetchone()[0]
    assert url == "https://i.mystery.example/1a"
    # hook counts are never "exact": hook events are not request rows
    assert rules["bidder.timeouts"][0].evidence["exact"] is False
    assert rules["bidder.timeouts"][0].evidence["note"]


def test_vendor_terms_exclude_longer_names() -> None:
    ctx = findings.Context.__new__(findings.Context)
    ctx.vendor_names = ["LiveRamp", "LiveRamp (Launchpad / Privacy Manager)", "OpenX"]
    assert ctx.vendor_terms(["LiveRamp"]) == (
        'vendor:LiveRamp -vendor:"LiveRamp (Launchpad / Privacy Manager)"'
    )
    assert ctx.vendor_terms(["OpenX", "The Trade Desk"]) == 'vendor:OpenX,"The Trade Desk"'


def test_capture_health_and_trust(synthetic) -> None:
    db, sid = synthetic
    result = findings.session_findings(db, sid, Classifier.load_default())
    h = result.health
    assert (h["late_attaches"], h["partial_rows"], h["pause_median_ms"]) == (1, 1, 1500)
    assert h["hooks"] and h["bid_pages"] == 1 and h["bid_pages_without_hooks"] == 0
    assert result.trust["level"] == "partly trusted"
    assert result.trust["reasons"][:2] == [
        "hooks attached on every page with bid requests", "1 late attach",
    ]  # fmt: skip


def test_kpis(synthetic) -> None:
    db, sid = synthetic
    k = findings.kpis(db, sid, Classifier.load_default())
    assert k["auctions"]["value"] == 2
    # 9 bids requested (OpenX 6, Kueez 2, IX 1); 3 bids; 2 wins; 4 timeouts
    assert k["bid_rate"]["value"] == 33.3 and k["bid_rate"]["source"] == "hook"
    assert k["win_rate"]["value"] == 66.7
    assert k["timeout_rate"]["value"] == 44.4
    assert (k["rendered"]["value"], k["rendered"]["of"]) == (1, 2)
    assert k["viewable"]["value"] == 100.0
    # only K1 rendered: observed eCPM 1.5, value $0.0015 over 10 minutes
    assert k["observed_ecpm"]["value"] == 1.5 and k["observed_ecpm"]["currency"] == "USD"
    assert k["observed_value_per_hour"]["value"] == 0.009
    assert "not revenue" in k["observed_ecpm"]["note"]


def test_brief_baseline_deltas_and_changes(tmp_path: Path) -> None:
    store = Store(tmp_path / "w.db")
    base = build_session(store, label="base", lean=True)
    sid = build_session(store, label="new")
    store.close()
    db = sqlite3.connect(tmp_path / "w.db")
    db.row_factory = sqlite3.Row
    b = findings.brief(db, sid, Classifier.load_default())
    assert b["baseline"]["session_id"] == base and b["baseline"]["auto"]
    assert b["kpis"]["auctions"]["delta"] == 1  # 2 vs 1
    assert b["kpis"]["bid_rate"]["delta"] == -16.7 and b["kpis"]["bid_rate"]["delta_unit"] == "pt"
    changes = {c["kind"]: c for c in b["changes"]}
    assert "OpenX" in changes["bidder"]["added"] and "Index Exchange" in changes["bidder"]["added"]
    assert changes["ad unit"]["added"] == ["/1/b", "ad-3"]
    assert b["verdict"]["headline"].startswith("Ads are serving, with ")
    assert b["verdict"]["tone"] == "crit"
    assert f"compared with #{base} (base)" in b["verdict"]["detail"]
    assert b["counts"]["critical"] == sum(1 for f in b["findings"] if f["severity"] == "critical")
    assert b["top_bidders"]["basis"] == "observed_value"
    assert b["top_bidders"]["items"] == [
        {"vendor": "Kueez", "value": 0.0015, "share": 1.0, "count": 1}
    ]
    # the baseline itself has no earlier session; an explicit "none" turns it off
    assert findings.brief(db, base, Classifier.load_default())["baseline"] is None
    assert findings.brief(db, sid, Classifier.load_default(), "none")["baseline"] is None
    with pytest.raises(LookupError):
        findings.brief(db, sid, Classifier.load_default(), "999")
    with pytest.raises(ValueError):
        findings.brief(db, sid, Classifier.load_default(), "abc")


def test_console_messages_are_grouped_by_shape() -> None:
    assert (
        findings._normalise(
            "Access to fetch at 'https://api.rlcdn.com/x?a=123' blocked, status 451"
        )
        == "Access to fetch at 'api.rlcdn.com' blocked, status N"
    )


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_redacted_fixture(tmp_path: Path) -> None:
    db_path = tmp_path / "w.db"
    sid, _, _ = asyncio.run(replay_recording(STARTUP, db_path, label="startup"))
    store = Store(db_path)
    analyse_session(store, sid)
    store.close()
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    result = findings.session_findings(db, sid, Classifier.load_default())
    rules = by_rule(result)
    carried = {m for f in result.findings for m in f.flags}
    assert all(f"{fl['topic']}: {fl['message']}" in carried for fl in result.context.flags)
    assert {"bidder.silent", "ids.provider_failing", "capture.hooks_missing"} <= set(rules)
    for f in result.findings:
        e = f.evidence
        assert e["query_errors"] == []
        if "network" in e["source"] and f.rule != "video.no_gam_request":
            assert e["exact"], (f.rule, e["query"], e["count"], e["rows"])
    b = findings.brief(db, sid, Classifier.load_default())
    assert b["verdict"]["trust"]["reasons"][0] == "no Prebid hook events"
    assert b["kpis"]["auctions"]["value"] is None and b["kpis"]["bid_rate"]["source"] == "network"


def _id_session(tmp_path: Path, *, rampid_share: float) -> findings.Result:
    """Amazon's RTIS calls all fail (401, CORS); 10 bid requests, a share carrying RampID."""
    store = Store(tmp_path / "ids.db")
    sid = store.begin_session("medal", "ids")
    run = store.begin_run(sid)
    with_ramp = {"user": {"ext": {"eids": [{"source": "liveramp.com"}]}}}
    banner = {"imp": [{"id": "1", "banner": {"format": [{"w": 300, "h": 250}]}}]}
    n_ramp = round(10 * rampid_share)
    records = [
        *[req(f"o{i}", "https://rtb.openx.net/openrtbb/prebidjs",
              request={**banner, **(with_ramp if i < n_ramp else {})}, response="")
          for i in range(10)],
        *[req(f"r{i}", "https://api.rlcdn.com/api/identity/envelope?pid=13310&gdpr=1",
              method="GET", status=401, outcome="failed", error_text="net::ERR_FAILED",
              cors_error={"corsError": "MissingAllowOriginHeader"}) for i in range(5)],
    ]  # fmt: skip
    store.write_batch([Item("request", run, r) for r in records])
    store.end_session(sid, "test")
    analyse_session(store, sid)
    store.close()
    db = sqlite3.connect(tmp_path / "ids.db")
    db.row_factory = sqlite3.Row
    return findings.session_findings(db, sid, Classifier.load_default())


def test_failing_id_provider_whose_id_still_reaches_bidders(tmp_path: Path) -> None:
    [f] = by_rule(_id_session(tmp_path, rampid_share=0.9))["ids.provider_failing"]
    assert f.subject == "Amazon (LiveRamp RTIS)"
    assert f.severity == "info"
    assert "RampID still reaches bidders: it is in 90% of 10 bid requests" in f.detail
    assert "unlikely" not in f.detail
    assert f.next_action.startswith("Low impact while RampID reaches bidders")
    assert f.impact["id_share"] == 90


def test_failing_id_provider_whose_id_is_missing(tmp_path: Path) -> None:
    [f] = by_rule(_id_session(tmp_path, rampid_share=0.0))["ids.provider_failing"]
    assert f.severity == "critical"
    assert "RampID is in only 0% of 10 bid requests" in f.detail


# -- late bids and the winner ---------------------------------------------------------------------


def _late_session(tmp_path: Path, *, winner_cpm: float | None) -> findings.Result:
    """One auction where Index Exchange answers 500 ms after auctionEnd with a $2.50 CPM.
    `winner_cpm` is the CPM of the bidWon event, or None for an auction nobody won."""
    store = Store(tmp_path / "late.db")
    sid = store.begin_session("medal", "late")
    run = store.begin_run(sid)
    events = [
        ev("auctionInit", 0, "A1"),
        requested("A1", "ix", [("x1", "ad-1")], 0.1),
        ev("auctionEnd", 2.0, "A1"),
        outcome("bidResponse", "A1", "ix", "x1", "ad-1", 2.5, cpm=2.5, data={"adId": "X1"}),
    ]
    if winner_cpm is not None:
        events.append(outcome("bidWon", "A1", "kueezrtb", "k1", "ad-1", 2.1, cpm=winner_cpm))
    store.write_batch([Item("ad_event", run, e) for e in events])
    store.end_session(sid, "test")
    analyse_session(store, sid)
    store.close()
    db = sqlite3.connect(tmp_path / "late.db")
    db.row_factory = sqlite3.Row
    return findings.session_findings(db, sid, Classifier.load_default())


def test_late_bid_in_an_auction_with_no_winner_is_not_higher_than_the_winner(
    tmp_path: Path,
) -> None:
    result = _late_session(tmp_path, winner_cpm=None)
    [late] = by_rule(result)["bid.late"]
    assert "higher than the bid that won" not in late.detail
    assert "no winning bid was recorded for that auction" in late.detail
    [item] = findings.late_bids(result.context)
    assert item["beats_winner"] is None


def test_late_bid_is_compared_with_the_winner_when_there_is_one(tmp_path: Path) -> None:
    higher = _late_session(tmp_path, winner_cpm=1.5)
    [late] = by_rule(higher)["bid.late"]
    assert "higher than the bid that won" in late.detail
    assert "no winning bid" not in late.detail
    [item] = findings.late_bids(higher.context)
    assert item["beats_winner"] is True


def test_late_bid_below_the_winner_says_nothing_about_the_winner(tmp_path: Path) -> None:
    lower = _late_session(tmp_path, winner_cpm=4.0)
    [late] = by_rule(lower)["bid.late"]
    assert "higher than the bid that won" not in late.detail
    assert "no winning bid" not in late.detail
    [item] = findings.late_bids(lower.context)
    assert item["beats_winner"] is False
