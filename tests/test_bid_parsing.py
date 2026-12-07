"""Bid responses at the edges: a body that was never stored, bidders that answer GET requests,
and Amazon APS bids whose price is encoded."""

import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from winad.analysis import checks, findings
from winad.analysis.auctions import price_step, stitch_session
from winad.analysis.bids import (
    normalise_bids,
    parse_bid_request,
    parse_bid_response,
    parse_get_bid_request,
)
from winad.analysis.creatives import markup
from winad.analysis.run import analyse_session
from winad.capture.records import BodyRecord, RequestRecord
from winad.core.classifier import Classifier
from winad.storage.db import Item, Store

KUEEZ_URL = "https://exchange.kueezrtb.com/prebid/multi/1"
SHARETHROUGH_URL = (
    "https://btlr.sharethrough.com/universal/v1?placement_key=abc123&bidId=bid-123456"
)
APS_URL = "https://aax.amazon-adsystem.com/e/dtb/bid"
EMPTY_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

# An invented APS response (no real one is in the repo): the price is an encoded string.
APS_FILLED = {
    "slots": [{"slotID": "div-gpt-1", "size": "300x250", "amznbid": "Mw==", "crid": "c1"}]
}
APS_NO_FILL = {"slots": [{"slotID": "div-gpt-1", "size": "300x250"}]}


def rec(
    rid: str,
    url: str,
    *,
    request: Any = None,
    response: Any = None,
    method: str = "POST",
    status: int | None = 200,
    resource_type: str = "Fetch",
    mime: str = "application/json",
    body: BodyRecord | None = None,
) -> RequestRecord:
    """A finished request. `response` None stores no response body; `body` stores that one."""
    r = RequestRecord(
        request_id=rid, seq=0, hop=0, session_id="S1", url=url, method=method, status=status,
        outcome="finished", wall_time=time.time(), start_ts=1.0, end_ts=1.1, mime_type=mime,
        resource_type=resource_type,
    )  # fmt: skip
    if request is not None:
        r.post_data = json.dumps(request)
        r.has_post_data = True
        r.bodies.append(BodyRecord("request", None, len(r.post_data), "h", r.post_data.encode()))
    if response is not None:
        text = response if isinstance(response, str) else json.dumps(response)
        r.bodies.append(BodyRecord("response", mime, len(text), "h", text.encode()))
    if body is not None:
        r.bodies.append(body)
    return r


Session = tuple[Store, int, dict[str, int]]


@pytest.fixture
def analyse(tmp_path: Path) -> Iterator[Callable[[list[RequestRecord]], Session]]:
    """Write requests to a fresh store and analyse them; returns (store, session id, counts)."""
    stores: list[Store] = []

    def run_analysis(records: list[RequestRecord]) -> Session:
        store = Store(tmp_path / f"w{len(stores)}.db")
        stores.append(store)
        sid = store.begin_session("medal", "test")
        run = store.begin_run(sid)
        store.write_batch([Item("request", run, r) for r in records])
        return store, sid, analyse_session(store, sid)

    yield run_analysis
    for store in stores:
        store.close()


def overview_rows(store: Store, sid: int) -> dict[str, dict[str, Any]]:
    overview = checks.overview(checks.SessionData.load(store, sid))
    return {r["vendor"]: r for r in overview["vendors"]}


def never_bid_flags(store: Store, sid: int) -> list[str]:
    overview = checks.overview(checks.SessionData.load(store, sid))
    return [f["message"] for f in overview["flags"] if f["rule"] == "bidder.silent"]


KUEEZ_REQUEST = {"bidId": "bid-123456", "sizes": ["300x250"]}


# -- finding 5: a missing body is not a no-bid -----------------------------------------------


def test_absent_body_is_unparsed_but_empty_and_204_stay_no_bids() -> None:
    assert parse_bid_response(None, 200) is None
    assert parse_bid_response("", 200) == {"format": "empty", "no_bid": True, "bids": []}
    assert parse_bid_response(None, 204) == {"format": "empty", "no_bid": True, "bids": []}


@pytest.fixture
def missing_bodies(analyse: Callable[[list[RequestRecord]], Session]) -> Session:
    stored_empty = [rec(f"e{i}", KUEEZ_URL, request=KUEEZ_REQUEST, response="") for i in range(2)]
    # An empty body kept as a hash only (no text content type), as the capture stores it.
    hashed_empty = rec(
        "h0", KUEEZ_URL, request=KUEEZ_REQUEST, mime="",
        body=BodyRecord("response", "", 0, EMPTY_SHA, None),
    )  # fmt: skip
    failed_fetch = rec(
        "f0", KUEEZ_URL, request=KUEEZ_REQUEST,
        body=BodyRecord("response", "application/json", 0, None, None, error="timed out"),
    )  # fmt: skip
    never_stored = [rec(f"m{i}", KUEEZ_URL, request=KUEEZ_REQUEST) for i in range(5)]
    no_content = rec("n0", KUEEZ_URL, request=KUEEZ_REQUEST, status=204)
    records = [*stored_empty, hashed_empty, failed_fetch, *never_stored, no_content]
    return analyse(records)


def test_missing_bodies_are_counted_not_turned_into_no_bids(
    missing_bodies: Session,
) -> None:
    store, sid, counts = missing_bodies
    assert counts["bid_request"] == 10
    # 2 stored empty + 1 hashed empty + 1 on 204: real no-bids. 6 have no readable body.
    assert counts["bid_response"] == 4
    assert counts["bid_unparsed"] == 6
    kueez = overview_rows(store, sid)["Kueez"]
    assert (kueez["bid_requests"], kueez["no_bids"], kueez["bids"]) == (10, 4, 0)


# -- finding 6: GET bidders are parsed -------------------------------------------------------

SHARETHROUGH_BID = {"bids": [{"cpm": 0.5, "width": 300, "height": 250, "ad": "<div>sold</div>"}]}


@pytest.fixture
def get_bidders(analyse: Callable[[list[RequestRecord]], Session]) -> Session:
    records = [
        rec("g1", SHARETHROUGH_URL, method="GET", response=SHARETHROUGH_BID),
        rec("g2", SHARETHROUGH_URL, method="GET", response={"bids": []}),
        # Not read as bids: an empty answer, a failure, a pixel-style request, a page.
        rec("g3", SHARETHROUGH_URL, method="GET", response="", status=204),
        rec("g4", SHARETHROUGH_URL, method="GET", response={"error": "no"}, status=403),
        rec("g5", SHARETHROUGH_URL, method="GET", response=SHARETHROUGH_BID, resource_type="Image"),
        rec("g6", SHARETHROUGH_URL, method="GET", response="<html>sync</html>", mime="text/html"),
    ]
    return analyse(records)


def test_get_bidders_json_responses_are_parsed(get_bidders: Session) -> None:
    store, sid, counts = get_bidders
    assert counts["bid_response"] == 2 and counts["bid_request"] == 2
    assert counts["bid_unparsed"] == 1  # the HTML page; the 204 and the 403 are not bids
    by_row = {p["request_row"]: p["data"] for p in store.parsed(sid, "bid_response")}
    assert sorted(len(d["bids"]) for d in by_row.values()) == [0, 1]
    sharethrough = overview_rows(store, sid)["Sharethrough"]
    assert (sharethrough["bid_requests"], sharethrough["bids"]) == (2, 1)
    assert sharethrough["no_bids"] == 1


def test_get_bid_markup_reaches_creatives(get_bidders: Session) -> None:
    store, sid, _ = get_bidders
    [creative] = markup(store, sid)
    assert creative["markup"] == "<div>sold</div>" and creative["price"] == 0.5
    assert creative["vendor"] == "Sharethrough"


# -- finding 7: Amazon APS bids have no readable price ---------------------------------------


def test_aps_slot_with_amznbid_is_a_bid_with_unknown_price() -> None:
    [bid] = normalise_bids(APS_FILLED, url=APS_URL)
    assert bid["price"] is None and bid["unpriced"] is True and bid["size"] is None
    assert bid["crid"] == "c1"
    parsed = parse_bid_response(json.dumps(APS_FILLED), 200, url=APS_URL)
    assert parsed is not None and parsed["no_bid"] is False and len(parsed["bids"]) == 1
    assert normalise_bids(APS_NO_FILL, url=APS_URL) == []
    no_fill = parse_bid_response(json.dumps(APS_NO_FILL), 200, url=APS_URL)
    assert no_fill is not None and no_fill["no_bid"] is True


def test_priced_bids_are_not_marked_unpriced() -> None:
    [bid] = normalise_bids({"results": [{"cpm": 0.31, "ad": "<div/>"}]})
    assert bid["unpriced"] is False


@pytest.fixture
def aps_session(analyse: Callable[[list[RequestRecord]], Session]) -> Session:
    aps_request = {"pubId": "1234", "slots": [{"slotID": "div-gpt-1", "sizes": [[300, 250]]}]}
    records = [
        *[rec(f"a{i}", APS_URL, request=aps_request, response=APS_FILLED) for i in range(5)],
        *[rec(f"b{i}", APS_URL, request=aps_request, response=APS_NO_FILL) for i in range(2)],
    ]
    return analyse(records)


def test_aps_is_not_reported_as_never_bidding(aps_session: Session) -> None:
    store, sid, _ = aps_session
    aps = overview_rows(store, sid)["Amazon Publisher Services"]
    assert (aps["bid_requests"], aps["bids"], aps["no_bids"]) == (7, 5, 2)
    assert never_bid_flags(store, sid) == []
    unpriced = [p for p in store.parsed(sid, "bid_response") if p["data"]["bids"]]
    assert len(unpriced) == 5 and all(p["data"]["bids"][0]["price"] is None for p in unpriced)


def test_unread_responses_never_make_a_bidder_silent(
    analyse: Callable[[list[RequestRecord]], Session],
) -> None:
    store, sid, _ = analyse([rec(f"m{i}", KUEEZ_URL, request=KUEEZ_REQUEST) for i in range(6)])
    assert never_bid_flags(store, sid) == []
    assert overview_rows(store, sid)["Kueez"]["bid_responses"] == 0


def test_read_no_bids_still_make_a_bidder_silent(
    analyse: Callable[[list[RequestRecord]], Session],
) -> None:
    records = [rec(f"e{i}", KUEEZ_URL, request=KUEEZ_REQUEST, response="") for i in range(5)]
    records.append(rec("m0", KUEEZ_URL, request=KUEEZ_REQUEST))
    store, sid, _ = analyse(records)
    [message] = never_bid_flags(store, sid)
    assert "5" in message


def test_a_response_with_no_bytes_at_all_is_an_empty_no_bid(
    analyse: Callable[[list[RequestRecord]], Session],
) -> None:
    r = rec("z0", KUEEZ_URL, request=KUEEZ_REQUEST)
    r.encoded_data_length, r.data_length = 0, 0  # capture fetched nothing: nothing came
    store, sid, counts = analyse([r])
    assert "bid_unparsed" not in counts
    [resp] = store.parsed(sid, "bid_response")
    assert resp["data"]["no_bid"] is True


# -- downstream: every consumer copes with unread and unpriced bids --------------------------


def test_kpi_bid_rate_counts_read_responses_only(
    analyse: Callable[[list[RequestRecord]], Session],
) -> None:
    bid = {"results": [{"cpm": 0.3, "width": 300, "height": 250}]}
    records = [
        *[rec(f"b{i}", KUEEZ_URL, request=KUEEZ_REQUEST, response=bid) for i in range(2)],
        *[rec(f"e{i}", KUEEZ_URL, request=KUEEZ_REQUEST, response="") for i in range(2)],
        *[rec(f"m{i}", KUEEZ_URL, request=KUEEZ_REQUEST) for i in range(3)],
    ]
    store, sid, counts = analyse(records)
    assert counts["bid_unparsed"] == 3
    rate = findings.kpis(store.db, sid, Classifier.load_default())["bid_rate"]
    assert rate["value"] == 50.0 and "2 of 4" in rate["note"]


def test_brief_handles_unpriced_bids(aps_session: Session) -> None:
    store, sid, _ = aps_session
    brief = findings.brief(store.db, sid, Classifier.load_default())
    silent = [
        f for f in brief["findings"] if f["rule"] in ("bidder.silent", "bidder.silent_direct")
    ]
    assert silent == []
    assert brief["kpis"]["bid_rate"]["value"] == pytest.approx(100 * 5 / 7, abs=0.1)


def test_get_and_unpriced_bids_reach_the_stitched_auction(
    analyse: Callable[[list[RequestRecord]], Session],
) -> None:
    aps_request = {"pubId": "1234", "slots": [{"slotID": "div-gpt-1", "sizes": [[300, 250]]}]}
    records = [
        rec("k1", KUEEZ_URL, request=KUEEZ_REQUEST, response={"results": [{"cpm": 0.3}]}),
        rec("a1", APS_URL, request=aps_request, response=APS_FILLED),
        rec("g1", SHARETHROUGH_URL, method="GET", response=SHARETHROUGH_BID),
    ]
    store, sid, _ = analyse(records)
    [auction] = stitch_session(store.db, sid)
    bidders = {b["vendor"]: b for b in auction["bidders"]}
    assert bidders["Sharethrough"]["outcome"] == "bid"
    assert [b["cpm"] for b in bidders["Sharethrough"]["bids"]] == [0.5]
    aps = bidders["Amazon Publisher Services"]
    assert aps["outcome"] == "bid" and [b["cpm"] for b in aps["bids"]] == [None]
    assert aps["top"] is None


# -- P3: a missing OpenRTB `cur` means USD ---------------------------------------------------


def _openrtb_response(**top: Any) -> dict[str, Any]:
    bid = {"impid": "1", "price": 0.5, "adm": "<div>sold</div>"}
    return {"id": "r1", "seatbid": [{"seat": "x", "bid": [bid]}], **top}


def test_openrtb_response_without_cur_defaults_to_usd_and_says_so() -> None:
    [bid] = normalise_bids(_openrtb_response())
    assert bid["currency"] == "USD" and bid["currency_defaulted"] is True


def test_openrtb_response_with_cur_is_declared_not_defaulted() -> None:
    [bid] = normalise_bids(_openrtb_response(cur="EUR"))
    assert bid["currency"] == "EUR" and bid["currency_defaulted"] is False


def test_custom_response_without_currency_stays_unknown() -> None:
    # Only OpenRTB says what a missing cur means; a custom format says nothing.
    [bid] = normalise_bids({"results": [{"cpm": 0.31, "ad": "<div/>"}]})
    assert bid["currency"] is None and bid["currency_defaulted"] is False
    [declared] = normalise_bids({"results": [{"cpm": 0.31, "currency": "GBP"}]})
    assert declared["currency"] == "GBP" and declared["currency_defaulted"] is False


def test_stored_openrtb_bid_carries_the_defaulted_currency() -> None:
    parsed = parse_bid_response(json.dumps(_openrtb_response()), 200)
    assert parsed is not None
    assert parsed["bids"][0]["currency"] == "USD"
    assert parsed["bids"][0]["currency_defaulted"] is True


def test_a_defaulted_usd_lets_a_price_change_read_as_adjusted_not_unclear() -> None:
    [bid] = normalise_bids(_openrtb_response())
    step = price_step(bid["price"], bid["currency"], 0.45, "USD")
    assert step["kind"] == "adjusted" and step["pct"] == -10.0


# -- P3: ad sizes come from ad objects, not the device or coordinates --------------------------

BANNER_IMP = {"id": "1", "banner": {"format": [{"w": 300, "h": 250}]}}


def _sizes(body: dict[str, Any]) -> list[str]:
    parsed = parse_bid_request(json.dumps(body))
    assert parsed is not None
    return parsed["sizes"]


def test_device_dimensions_are_not_ad_sizes() -> None:
    body = {
        "id": "r",
        "imp": [BANNER_IMP],
        "device": {"w": 1920, "h": 1080, "ext": {"w": 7, "h": 9}},
    }
    assert _sizes(body) == ["300x250"]


def test_geo_and_other_non_ad_objects_are_not_ad_sizes() -> None:
    body = {
        "imp": [BANNER_IMP],
        "device": {"geo": {"lat": 51.5, "lon": -0.12, "w": 3, "h": 4}},
        "screen": {"w": 2560, "h": 1440},
        "user": {"ext": {"window": {"w": 800, "h": 600}}},
    }
    assert _sizes(body) == ["300x250"]


def test_coordinate_pairs_are_not_ad_sizes() -> None:
    body = {
        "imp": [BANNER_IMP],
        "geo": {"track": [[51, 1], [52, 2]]},  # whole numbers, but inside geo
        "ext": {
            "route": [[51.5, -0.12], [52.2, 0.12]],  # fractions
            "origin": [[0, 0], [10, 20000]],  # zero, and too large for an ad
        },
    }
    assert _sizes(body) == ["300x250"]


def test_the_viewport_at_the_root_of_a_json_body_is_not_an_ad_size() -> None:
    body = {"w": 1140, "h": 742, "m": {"abc": {"au": "ad-1", "sizes": [{"w": 400, "h": 300}]}}}
    assert _sizes(body) == ["400x300"]


def test_a_custom_format_may_keep_its_sizes_under_its_own_key() -> None:
    # The shape a minified bidder uses: lists of [w, h] pairs under `ms`.
    body = {"m": {"abc": {"ms": [[[400, 300], [300, 250]], []], "aw": 400, "ah": 300}}}
    assert _sizes(body) == ["300x250", "400x300"]


def test_a_form_encoded_get_keeps_its_root_size() -> None:
    parsed = parse_get_bid_request("https://ads.example/bid?bidId=bid-123456&w=300&h=250")
    assert parsed is not None and parsed["sizes"] == ["300x250"]


def test_sizes_still_come_from_impression_banner_video_and_size_lists() -> None:
    openrtb = {
        "imp": [
            {"id": "1", "w": 160, "h": 600},
            {"id": "2", "banner": {"w": 728, "h": 90}},
            {"id": "3", "video": {"w": 640, "h": 360, "mimes": ["video/mp4"], "protocols": [2]}},
            BANNER_IMP,
        ],
        "device": {"w": 1920, "h": 1080},
    }
    assert _sizes(openrtb) == ["160x600", "300x250", "640x360", "728x90"]
    custom = {
        "bidId": "b1",
        "sizes": [[970, 250], "320x50"],
        "mediaTypes": {"video": {"playerSize": [[1280, 720]]}, "banner": {"sizes": [[300, 600]]}},
    }
    assert _sizes(custom) == ["1280x720", "300x600", "320x50", "970x250"]


def test_stored_bids_keep_the_id_they_answer() -> None:
    # Auction stitching pairs a Prebid hook bid with its network bid on this id.
    body = json.dumps(
        {"seatbid": [{"seat": "x", "bid": [{"impid": "2ab3", "price": 1.2, "w": 300, "h": 250}]}]}
    )
    parsed = parse_bid_response(body, 200)
    assert parsed is not None
    [bid] = parsed["bids"]
    assert bid["bid_id"] == "2ab3"
    assert "markup" not in bid and "markup_source" not in bid
