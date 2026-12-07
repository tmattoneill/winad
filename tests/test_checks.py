"""`winad check`: overview and flags, one vendor, the video funnel, user IDs."""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from winad.analysis import checks
from winad.analysis.run import analyse_session
from winad.capture.records import AdEventRecord, BodyRecord, RequestRecord
from winad.cli.main import app
from winad.storage.db import Item, Store

EIDS = {"user": {"ext": {"eids": [{"source": "id5-sync.com"}, {"source": "liveramp.com"}]}}}
TTD_ADM = '<img src="https://insight.adsrvr.org/track/imp?x=1">'


def rec(rid: str, url: str, *, request: Any = None, response: Any = None, status: int | None = 200,
        method: str = "POST", mime: str = "application/json", **kw) -> RequestRecord:  # fmt: skip
    r = RequestRecord(request_id=rid, seq=0, hop=0, session_id="S1", url=url, method=method,
                      status=status, outcome="finished", wall_time=time.time(), start_ts=1.0,
                      end_ts=1.1, mime_type=mime, **kw)  # fmt: skip
    if request is not None:
        r.post_data = request if isinstance(request, str) else json.dumps(request)
        r.has_post_data = True
        r.bodies.append(BodyRecord("request", None, len(r.post_data), "h", r.post_data.encode()))
    if response is not None:
        text = response if isinstance(response, str) else json.dumps(response)
        r.bodies.append(BodyRecord("response", mime, len(text), "h", text.encode()))
    return r


def banner_req(**extra: Any) -> dict:
    return {
        "imp": [{"id": "1", "bidfloor": 0.02, "banner": {"format": [{"w": 300, "h": 250}]}}],
        **EIDS,
        **extra,
    }


@pytest.fixture
def session(tmp_path: Path) -> Iterator[tuple[Store, int]]:
    store = Store(tmp_path / "w.db")
    sid = store.begin_session("medal", "test")
    run = store.begin_run(sid)
    video_imp = {
        "imp": [{"id": "1", "video": {"placement": 5, "mimes": ["video/mp4"], "protocols": [2]}}],
        **EIDS,
    }
    vast = ('<VAST version="4.0"><Ad id="a"><InLine><AdSystem>DBM</AdSystem>'
            "<Impression>https://t.example/imp?cb=1</Impression>"
            '<Creatives><Creative id="c"><Linear><TrackingEvents>'
            '<Tracking event="start">https://t.example/start?cb=1</Tracking></TrackingEvents>'
            '<MediaFiles><MediaFile type="video/mp4">https://m.example/v.mp4</MediaFile></MediaFiles>'
            "</Linear></Creative></Creatives></InLine></Ad></VAST>")  # fmt: skip
    records = [
        # The Trade Desk: asked 6 times directly, never bids (empty 200s)...
        *[rec(f"t{i}", "https://direct.adsrvr.org/bid/bidder/abc", request=banner_req(), response="") for i in range(6)],
        # ...but buys through Prebid Server, which also reports per-bidder timings.
        rec("p1", "https://pbs.example/openrtb2/auction", request=video_imp, response={
            "id": "x", "seatbid": [{"seat": "rubicon", "bid": [{"price": 0.5, "w": 300, "h": 250, "adm": TTD_ADM}]},
                                   {"seat": "ix", "bid": [{"price": 1.2, "mtype": 2, "adm": vast}]}],
            "ext": {"responsetimemillis": {"rubicon_s2s": 120, "ix_s2s": 300, "ttd_s2s": 90}}}),
        # Kueez bids (custom format) without the IDs everyone else sends
        *[rec(f"k{i}", "https://exchange.kueezrtb.com/prebid/multi/1", request={"bidId": "b", "sizes": ["300x250"]},
              response={"results": [{"cpm": 0.3, "width": 300, "height": 250}]}) for i in range(10)],
        # syncs and a failing measurement vendor; one cancelled request doesn't count
        rec("s1", "https://match.adsrvr.org/track/usersync", method="GET", mime="image/gif", status=200),
        *[rec(f"l{i}", "https://api.rlcdn.com/x", method="GET", status=403) for i in range(5)],
        rec("c1", "https://cdn.doubleverify.com/x", method="GET", status=None, canceled=True),
        # video: the VAST's impression fired, its start pixel didn't; a media file loaded
        rec("i1", "https://t.example/imp?cb=2", method="GET", mime="image/gif", ad_context=True),
        rec("m1", "https://m.example/v.mp4", method="GET", mime="video/mp4", ad_context=True),
        rec("v1", "https://imasdk.googleapis.com/js/sdkloader/ima3.js", method="GET", mime="text/javascript"),
        # an unknown bidder and an unclassified host the ad page posts to
        rec("u1", "https://prebid.newbidder.example/bid", request={"imp": []}, response={}),
        rec("x1", "https://i.mystery.example/1a", method="POST", ad_context=True),
        # GAM display request with Prebid targeting
        rec("g1", "https://securepubads.g.doubleclick.net/gampad/ads?iu_parts=1,m&enc_prev_ius=/0/1"
                  "&prev_iu_szs=300x250&prev_scp=hb_bidder%3Dkueezrtb&output=ldjh", method="GET"),
    ]  # fmt: skip
    events = [
        AdEventRecord("prebid", "auctionInit", "S1", 1.0, "9.19.0", "pbjs", "A1"),
        AdEventRecord("prebid", "bidRequested", "S1", 1.0, "9.19.0", "pbjs", "A1", "ad-1", "ttd", source="client"),
        AdEventRecord("prebid", "noBid", "S1", 1.1, "9.19.0", "pbjs", "A1", "ad-1", "ttd"),
        AdEventRecord("prebid", "bidRequested", "S1", 1.0, "9.19.0", "pbjs", "A1", "ad-1", "kueezrtb"),
        AdEventRecord("prebid", "bidResponse", "S1", 1.2, "9.19.0", "pbjs", "A1", "ad-1", "kueezrtb",
                      cpm=0.3, size="300x250", media_type="banner", time_to_respond=200.0),
        AdEventRecord("prebid", "bidWon", "S1", 1.5, "9.19.0", "pbjs", "A1", "ad-1", "kueezrtb", cpm=0.3),
    ]  # fmt: skip
    store.write_batch(
        [Item("request", run, r) for r in records] + [Item("ad_event", run, e) for e in events]
    )
    analyse_session(store, sid)
    yield store, sid
    store.close()


def test_overview_rows_and_flags(session: tuple[Store, int]) -> None:
    store, sid = session
    o = checks.overview(checks.SessionData.load(store, sid))
    rows = {r["vendor"]: r for r in o["vendors"]}
    ttd = rows["The Trade Desk"]
    assert (ttd["bid_requests"], ttd["bids"], ttd["no_bids"], ttd["hook_requested"]) == (6, 0, 6, 1)
    assert ttd["bought_via_others"] == 1 and ttd["pbs_called"] == 1
    assert rows["Kueez"]["bids"] == 10 and rows["Kueez"]["hook_won"] == 1
    assert rows["Magnite"]["pbs_bids"] == 1 and rows["Index Exchange"]["pbs_bids"] == 1
    others = {r["vendor"]: r for r in o["other_vendors"]}
    assert others["LiveRamp"]["failed"] == 5 and others["DoubleVerify"]["failed"] == 0  # cancelled
    assert o["totals"]["auctions"] == 1 and o["totals"]["prebid_versions"] == ["9.19.0"]

    messages = [f"{f['topic']}: {f['message']}" for f in o["flags"]]
    assert any(
        "never bid" in m and "The Trade Desk (6, bought 1 via others)" in m for m in messages
    )
    assert any(m.startswith("LiveRamp: 5 of 5 requests failed") for m in messages)
    assert any(m.startswith("prebid.newbidder.example: unknown bidder") for m in messages)
    assert any(m.startswith("i.mystery.example: unclassified host") for m in messages)
    assert any(m.startswith("video: video slots offered") for m in messages)
    assert not any("bid requests lack" in m for m in messages)  # IDs in only 39% overall
    assert not any(m.startswith("hooks:") for m in messages)


def test_vendor_check_for_ttd(session: tuple[Store, int]) -> None:
    store, sid = session
    data = checks.SessionData.load(store, sid)
    v = checks.vendor(data, data.classifier.resolve("ttd")[0])
    assert v["vendor"] == "The Trade Desk" and "ttd" in v["codes"]
    assert (
        v["direct"]["bid_requests"] == 6
        and v["direct"]["no_bids"] == 6
        and v["direct"]["bids"] == 0
    )
    assert v["direct"]["media"] == {"banner": 6} and v["direct"]["floors"] == [0.02]
    assert v["hooks"]["requested"] == 1 and v["hooks"]["no_bids"] == 1
    assert v["via_prebid_server"]["called"] == 1
    assert v["as_buyer"] == {
        "bids": 1,
        "through": {"Prebid Server": 1},
        "prices": {"min": 0.5, "median": 0.5, "max": 0.5},
    }
    assert v["syncs"]["requests"] == 1 and v["syncs"]["statuses"] == {"200": 1}
    assert "never bid" in v["verdict"] and "bought 1 times through Prebid Server" in v["verdict"]


def test_video_funnel(session: tuple[Store, int]) -> None:
    store, sid = session
    v = checks.video(checks.SessionData.load(store, sid))
    steps = {s["step"]: s for s in v["steps"]}
    assert steps["video slots offered"]["count"] == 1
    assert steps["video bids returned"]["count"] == 1
    assert steps["GAM video request"]["count"] == 0
    assert steps["VAST responses"]["count"] == 0  # the VAST came inside the bid, not as a response
    assert steps["video player loaded"]["detail"] == {"Google IMA SDK": 1}
    assert steps["media files requested"]["count"] == 1
    # Nothing after the cache step except the player and media: those still happened, so
    # the empty cache / GAM / VAST steps are skipped, and the funnel ends at tracking.
    assert v["skipped"] == ["Prebid cache", "GAM video request", "VAST responses"]
    assert v["break"] is None


GAM_INTERACTION = "https://pubads.g.doubleclick.net/pagead/interaction/?ai=SYNTHAI&sigh=SYNTHSIG"
GAM_LABELS = {
    "start": "part2viewed",
    "firstQuartile": "videoplaytime25",
    "midpoint": "videoplaytime50",
    "thirdQuartile": "videoplaytime75",
    "complete": "videoplaytime100",
}


def vast_with(impression: str, events: dict[str, str]) -> str:
    tracking = "".join(
        f'<Tracking event="{e}"><![CDATA[{u}]]></Tracking>' for e, u in events.items()
    )
    return ('<VAST version="4.2"><Ad id="a"><InLine><AdSystem>GDFP</AdSystem>'
            f"<Impression><![CDATA[{impression}]]></Impression>"
            f'<Creatives><Creative id="c"><Linear><TrackingEvents>{tracking}</TrackingEvents>'
            "</Linear></Creative></Creatives></InLine></Ad></VAST>")  # fmt: skip


def tracking_detail(tmp_path: Path, vast: str, fired: list[str]) -> dict[str, str]:
    """Run the video check over one VAST response and the tracking URLs that fired after it."""
    store = Store(tmp_path / "w.db")
    try:
        sid = store.begin_session("medal", "test")
        run = store.begin_run(sid)
        records = [
            rec("v", "https://pubads.g.doubleclick.net/gampad/ads?output=vast", method="GET",
                mime="text/xml", response=vast),
            *[rec(f"f{i}", url, method="GET", mime="image/gif", ad_context=True)
              for i, url in enumerate(fired)],
        ]  # fmt: skip
        store.write_batch([Item("request", run, r) for r in records])
        analyse_session(store, sid)
        steps = {s["step"]: s for s in checks.video(checks.SessionData.load(store, sid))["steps"]}
        return steps["tracking fired"]["detail"]
    finally:
        store.close()


def test_gam_tracking_events_share_a_path_and_differ_by_label(tmp_path: Path) -> None:
    events = {e: f"{GAM_INTERACTION}&label={label}&cid=SYNTH1" for e, label in GAM_LABELS.items()}
    vast = vast_with(
        "https://securepubads.g.doubleclick.net/pagead/adview?ai=SYNTHAI&sigh=A", events
    )
    detail = tracking_detail(tmp_path, vast, [
        "https://securepubads.g.doubleclick.net/pagead/adview?ai=SYNTHAI&sigh=B",
        f"{GAM_INTERACTION}&label=part2viewed&cid=SYNTH2&cb=77",
        f"{GAM_INTERACTION}&label=videoplaytime25&cid=SYNTH2&cb=78",
    ])  # fmt: skip
    assert detail == {
        "impression": "1/1", "start": "1/1", "firstQuartile": "1/1",
        "midpoint": "0/1", "thirdQuartile": "0/1", "complete": "0/1",
    }  # fmt: skip


def test_one_gam_event_does_not_mark_the_others_fired(tmp_path: Path) -> None:
    events = {e: f"{GAM_INTERACTION}&label={label}" for e, label in GAM_LABELS.items()}
    detail = tracking_detail(
        tmp_path,
        vast_with("https://t.example/imp", events),
        [f"{GAM_INTERACTION}&label=part2viewed"],
    )
    assert detail["start"] == "1/1"
    assert [detail[e] for e in GAM_LABELS if e != "start"] == ["0/1"] * 4


@pytest.mark.parametrize("name", ["label", "event", "e"])
def test_shared_path_is_told_apart_by_label_event_or_e(tmp_path: Path, name: str) -> None:
    base = "https://t.example/px"
    vast = vast_with(f"{base}?{name}=imp&cb=1", {
        "start": f"{base}?{name}=start&cb=1", "complete": f"{base}?{name}=complete&cb=1",
    })  # fmt: skip
    detail = tracking_detail(
        tmp_path, vast, [f"{base}?{name}=start&cb=2", f"{base}?{name}=imp&cb=3"]
    )
    assert detail == {"impression": "1/1", "start": "1/1", "complete": "0/1"}


def test_fired_url_may_carry_event_parameters_the_template_lacked(tmp_path: Path) -> None:
    base = "https://pubads.g.doubleclick.net/pagead/interaction/"
    vast = vast_with(f"{base}?label=imp", {
        "start": f"{base}?label=start", "complete": f"{base}?label=complete",
    })  # fmt: skip
    detail = tracking_detail(tmp_path, vast, [f"{base}?label=start&e=1"])
    assert detail == {"impression": "0/1", "start": "1/1", "complete": "0/1"}


def test_distinct_paths_still_match_loosely_despite_cache_busters_and_macros(
    tmp_path: Path,
) -> None:
    vast = vast_with("https://t.example/imp?cb=[CACHEBUSTER]&u=${USER}", {
        "start": "https://t.example/start?cb=1", "complete": "https://t.example/complete?cb=1",
    })  # fmt: skip
    detail = tracking_detail(tmp_path, vast, ["https://t.example/imp?cb=998877&u=abc",
                                              "https://t.example/start?cb=2&extra=1"])  # fmt: skip
    assert detail == {"impression": "1/1", "start": "1/1", "complete": "0/1"}


def test_shared_path_without_event_parameters_still_matches_loosely(tmp_path: Path) -> None:
    vast = vast_with("https://t.example/p?cb=1", {"start": "https://t.example/p?cb=2"})
    detail = tracking_detail(tmp_path, vast, ["https://t.example/p?cb=3"])
    assert detail == {"impression": "1/1", "start": "1/1"}


def test_ids_table(session: tuple[Store, int]) -> None:
    store, sid = session
    table = checks.ids(checks.SessionData.load(store, sid))
    bidders = {r["vendor"]: r for r in table["bidders"]}
    assert bidders["The Trade Desk"]["sources"] == {"id5-sync.com": 100.0, "liveramp.com": 100.0}
    assert bidders["Kueez"]["sources"] == {}
    assert table["providers"]["id5-sync.com"] == "ID5"


def test_check_cli(session: tuple[Store, int], tmp_path: Path) -> None:
    store, sid = session
    db = str(store.path)
    runner = CliRunner()
    out = runner.invoke(app, ["check", "--db", db])
    assert out.exit_code == 0, out.output
    assert "The Trade Desk" in out.output and "never bid" in out.output
    out = runner.invoke(app, ["check", "ttd", "--db", db, "--json"])
    assert out.exit_code == 0 and json.loads(out.output)["vendor"] == "The Trade Desk"
    for target in ("video", "ids"):
        assert runner.invoke(app, ["check", target, "--db", db]).exit_code == 0
    assert runner.invoke(app, ["check", "nosuchvendor", "--db", db]).exit_code == 1


def test_id_gap_flag_when_an_id_is_common_but_one_bidder_lacks_it() -> None:
    from winad.core.classifier import Classifier

    def req(vendor: str, sources: list[str]) -> dict:
        return {"vendor": vendor, "request_row": 0, "data": {"id_sources": sources, "media": []}}

    parsed = {"bid_request": [req("OpenX", ["id5-sync.com"])] * 90 + [req("Kueez", [])] * 10}
    data = checks.SessionData(1, [], parsed, [], Classifier.load_default())
    [flag] = checks._id_gaps(data)
    assert flag["topic"] == "Kueez" and "ID5" in flag["message"]
    assert flag["rule"] == "ids.missing" and flag["facts"]["missing"] == ["ID5"]


def test_hook_rates_never_pass_100_percent() -> None:
    """Live sessions 4 and 5: bidRequested fires once per bidder per auction (listing a bid
    per ad unit and media type) while bidTimeout and noBid fire per bid, so counting events
    gave "timed out on 8 of 6 bid requests (133.3%)" and more no-bids than requests."""
    from winad.core.classifier import Classifier

    def event(type_: str, auction: str, data: dict) -> dict:
        return {"library": "prebid", "type": type_, "auction_id": auction, "bidder": "cpmstar",
                "ad_unit": data.get("adUnitCode"), "library_version": "9.19.0",
                "payload": {"data": data}}  # fmt: skip

    events = []
    for a in range(2):  # 2 auctions x 4 bids (2 units x banner/video) = 8 bids requested
        bids = [{"bidId": f"{a}-{i}", "adUnitCode": f"ad-{i % 2}"} for i in range(4)]
        events.append(event("bidRequested", f"A{a}", {"bids": bids}))
        for b in bids:  # every bid times out, and Prebid also fires noBid for each
            events.append(event("bidTimeout", f"A{a}", b))
            events.append(event("noBid", f"A{a}", b))
    data = checks.SessionData(1, [], {}, events, Classifier.load_default())
    [row] = checks.overview(data)["vendors"]
    assert row["hook_bidder_requests"] == 2
    assert (row["hook_requested"], row["hook_timeouts"], row["hook_no_bids"]) == (8, 8, 0)
    timeouts = [f for f in checks.overview(data)["flags"] if f["rule"] == "bidder.timeouts"]
    assert timeouts[0]["message"] == "timed out on 8 of 8 bids requested (100.0%, Prebid hooks)"
    # an outcome whose bidRequested was missed (late attach) still cannot pass 100%
    events.append(event("bidTimeout", "A9", {"bidId": "lost", "adUnitCode": "ad-0"}))
    data = checks.SessionData(1, [], {}, events, Classifier.load_default())
    [row] = checks.overview(data)["vendors"]
    assert row["hook_timeouts"] <= row["hook_requested"] == 9


def test_failure_kinds() -> None:
    def r(**kw: Any) -> dict:
        return {"canceled": False, "outcome": "finished", "status": 200, "error_text": None,
                "cors_error": None, **kw}  # fmt: skip

    assert checks.failure_kind(r()) is None
    assert checks.failure_kind(r(status=404)) == "http"
    assert (
        checks.failure_kind(r(outcome="failed", error_text="net::ERR_BLOCKED_BY_ORB")) == "blocked"
    )
    assert checks.failure_kind(r(outcome="failed", status=None, cors_error={"x": 1})) == "blocked"
    assert (
        checks.failure_kind(
            r(outcome="failed", status=None, error_text="net::ERR_NAME_NOT_RESOLVED")
        )
        == "network"
    )
    assert checks.failure_kind(r(outcome="failed", canceled=True)) is None


# -- P3: a bidder that bid through Prebid Server did not "never bid" -----------------------------

IX_DIRECT = "https://htlb.casalemedia.com/openrtb/pbjs"
OPENX_DIRECT = "https://rtb.openx.net/openrtbb/prebidjs"
PBS_AUCTION = "https://pbs.example/openrtb2/auction"


@pytest.fixture
def pbs_only_bidder(tmp_path: Path) -> Iterator[tuple[Store, int]]:
    """Index Exchange and OpenX each return nothing on their direct endpoints, six times.
    Prebid Server's answer carries an `ix` seat bid, and none for OpenX."""
    store = Store(tmp_path / "pbs.db")
    sid = store.begin_session("medal", "test")
    run = store.begin_run(sid)
    pbs_response = {
        "id": "x",
        "seatbid": [{"seat": "ix", "bid": [{"price": 1.2, "w": 300, "h": 250, "adm": "<div/>"}]}],
        "ext": {"responsetimemillis": {"ix_s2s": 300, "openx_s2s": 90}},
    }
    records = [
        *[rec(f"i{i}", IX_DIRECT, request=banner_req(), response="") for i in range(6)],
        *[rec(f"o{i}", OPENX_DIRECT, request=banner_req(), response="") for i in range(6)],
        rec("p1", PBS_AUCTION, request=banner_req(), response=pbs_response),
    ]
    store.write_batch([Item("request", run, r) for r in records])
    analyse_session(store, sid)
    yield store, sid
    store.close()


def test_a_bidder_that_bid_through_prebid_server_is_not_flagged_as_never_bidding(
    pbs_only_bidder: tuple[Store, int],
) -> None:
    store, sid = pbs_only_bidder
    overview = checks.overview(checks.SessionData.load(store, sid))
    rows = {r["vendor"]: r for r in overview["vendors"]}
    assert rows["Index Exchange"]["pbs_bids"] == 1 and rows["Index Exchange"]["bids"] == 0
    [silent] = [f for f in overview["flags"] if f["rule"] == "bidder.silent"]
    assert [b["vendor"] for b in silent["facts"]["bidders"]] == ["OpenX"]
    assert "Index Exchange" not in silent["message"]


def test_vendor_verdict_counts_prebid_server_bids_as_bids(
    pbs_only_bidder: tuple[Store, int],
) -> None:
    store, sid = pbs_only_bidder
    data = checks.SessionData.load(store, sid)
    ix = checks.vendor(data, "Index Exchange")
    assert ix["via_prebid_server"]["seat_bids"] == 1
    assert "never bid" not in ix["verdict"]
    assert "never bid" in checks.vendor(data, "OpenX")["verdict"]


# -- P3: the vendor check reads the "own requests" set once ------------------------------------


class _CountingRow(dict):
    """A parsed row that counts how often its request_row is read."""

    reads = 0

    def __getitem__(self, key: str) -> Any:
        if key == "request_row":
            _CountingRow.reads += 1
        return super().__getitem__(key)


def test_vendor_check_does_not_rebuild_the_direct_request_set_per_request(
    tmp_path: Path,
) -> None:
    store = Store(tmp_path / "many.db")
    sid = store.begin_session("medal", "test")
    run = store.begin_run(sid)
    n = 40
    records = [
        *[rec(f"o{i}", OPENX_DIRECT, request=banner_req(), response="") for i in range(n)],
        # not bid requests: these are what the "other requests" count walks over
        *[rec(f"t{i}", "https://rtb.openx.net/tag.js", method="GET") for i in range(n)],
    ]
    store.write_batch([Item("request", run, r) for r in records])
    analyse_session(store, sid)
    data = checks.SessionData.load(store, sid)
    data.parsed["bid_request"] = [_CountingRow(p) for p in data.p("bid_request")]
    store.close()
    _CountingRow.reads = 0
    result = checks.vendor(data, "OpenX")
    assert result["other_requests"] == {"ssp": n}
    # A few linear passes. Rebuilding the set for each of the n requests reads n * n rows.
    assert _CountingRow.reads <= 5 * n
