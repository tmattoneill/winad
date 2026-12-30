"""Parsers (bids, VAST, GAM, IDs) and the analysis runner."""

import asyncio
import json
from pathlib import Path

import pytest

from winad.analysis.bids import normalise_bids, parse_bid_request, parse_bid_response
from winad.analysis.gam import (
    is_gam_request,
    parse_gam_request,
    parse_ldjh,
    parse_served_headers,
)
from winad.analysis.ids import find_id_sources, provider
from winad.analysis.run import analyse_session
from winad.analysis.vast import looks_like_vast, parse_vast
from winad.capture.offline import replay_recording
from winad.core.classifier import Classifier
from winad.storage.db import Store

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"


@pytest.fixture(scope="module")
def clf() -> Classifier:
    return Classifier.load_default()


# -- bid requests ------------------------------------------------------------------------


def test_openrtb_request() -> None:
    body = {
        "id": "r1",
        "imp": [
            {"id": "1", "tagid": "/1/medal_400x300", "bidfloor": 0.02,
             "banner": {"format": [{"w": 400, "h": 300}, {"w": 300, "h": 250}]}},
            {"id": "2", "video": {"w": 640, "h": 360, "placement": 5, "plcmt": 4,
                                  "mimes": ["video/mp4"], "protocols": [2, 3]}},
        ],
        "user": {"ext": {"eids": [{"source": "id5-sync.com", "uids": [{"id": "x"}]},
                                  {"source": "liveramp.com", "uids": [{"id": "y"}]}]}},
    }  # fmt: skip
    r = parse_bid_request(json.dumps(body))
    assert r is not None
    assert r["format"] == "openrtb" and r["imps"] == 2
    assert r["media"] == ["banner", "video"]
    assert {"400x300", "300x250", "640x360"} <= set(r["sizes"])
    assert r["floors"] == [0.02]
    # Floors per imp, with the ids that place them on an ad unit; imps without one are left out.
    assert r["imp_floors"] == [{"id": "1", "tagid": "/1/medal_400x300", "floor": 0.02, "cur": None}]
    assert r["video"]["placement"] == [5] and r["video"]["plcmt"] == [4]
    assert r["id_sources"] == ["id5-sync.com", "liveramp.com"]


def test_custom_request_formats() -> None:
    kueez = {"bidId": "b1", "adUnitCode": "ad-1", "sizes": ["300x250"],
             "mediaTypes": {"video": {"context": "outstream", "placement": 5, "playerSize": [[640, 360]],
                                      "mimes": ["video/mp4"], "protocols": [2]}}}  # fmt: skip
    r = parse_bid_request(json.dumps(kueez))
    assert r is not None and r["format"] == "custom"
    assert r["media"] == ["video"] and r["video"]["context"] == ["outstream"]
    assert {"300x250", "640x360"} <= set(r["sizes"])
    assert parse_bid_request("not json at all") is None


AID = "a1a1a1a1-0000-4000-8000-000000000001"
TID = "7c7c7c7c-0000-4000-8000-00000000007c"


def _req_ids(body: object, url: str | None = None) -> tuple[list[str], list[str], list[str]]:
    r = parse_bid_request(json.dumps(body), url=url)
    assert r is not None
    return r["auction_ids"], r["transaction_ids"], r["bid_ids"]


def test_request_ids_openrtb_source_tid() -> None:
    """pubmatic, ix, openx, PBS...: source.tid is the auctionId; imp ids are bidIds."""
    body = {"id": "x", "source": {"tid": AID},
            "imp": [{"id": "2c3f1a9b8e7d6", "ext": {"tid": TID}, "banner": {"w": 300, "h": 250}},
                    {"id": "1", "banner": {"w": 728, "h": 90}}]}  # fmt: skip
    assert _req_ids(body) == ([AID], [TID], ["2c3f1a9b8e7d6"])  # "1" is too short to trust


def test_request_ids_ortb2_source_tid_and_auction_id() -> None:
    """omni-dex, kueezrtb, onetag: ortb2.source.tid and an explicit auctionId, per bid."""
    body = {"bids": [{"bidId": "4d5e6f7a8b9c", "auctionId": AID, "transactionId": TID,
                      "ortb2": {"source": {"tid": AID}}, "ortb2Imp": {"ext": {"tid": TID}}}]}  # fmt: skip
    assert _req_ids(body) == ([AID], [TID], ["4d5e6f7a8b9c"])


def test_request_ids_ad_unit_only() -> None:
    """smaato, 3lift: only ad-unit ids (imp ext.tid, fpd.context.tid): no auction id."""
    body = {"imp": [{"id": "1", "ext": {"tid": TID}}], "fpd": {"context": {"tid": TID}}}
    assert _req_ids(body) == ([], [TID], [])


def test_request_ids_none_and_aps_excluded() -> None:
    assert _req_ids({"slots": [{"sizes": [[300, 250]]}]}) == ([], [], [])
    aps = {"source": {"tid": AID}, "imp": [{"id": "aps-imp-12345"}]}
    assert _req_ids(aps, url="https://aax.amazon-adsystem.com/e/dtb/bid") == ([], [], [])
    assert _req_ids(aps, url="https://hbopenbid.pubmatic.com/translator")[0] == [AID]


def test_user_id_sources_from_userid_objects() -> None:
    medianet = {
        "ext": {"user_id": {"id5id": {"uid": "x"}, "idl_env": "y", "pubcid": "z", "criteoId": ""}}
    }
    assert find_id_sources(medianet) == ["id5-sync.com", "liveramp.com", "pubcid.org"]
    assert provider("id5-sync.com") == "ID5" and provider("adserver.org") == "TDID (Trade Desk)"


# -- bid responses -----------------------------------------------------------------------


def test_empty_and_204_responses_are_no_bids() -> None:
    assert parse_bid_response("", 200) == {"format": "empty", "no_bid": True, "bids": []}
    assert parse_bid_response(None, 204)["no_bid"] is True  # type: ignore[index]
    assert parse_bid_response("<html>", 200) is None


def test_openrtb_response_with_buyer_and_pbs_detail(clf: Classifier) -> None:
    body = {
        "id": "r1", "cur": "USD",
        "seatbid": [{"seat": "rubicon", "bid": [{
            "price": 0.42, "w": 300, "h": 250, "crid": "c1", "adomain": ["brand.example"],
            "adm": '<div><img src="https://insight.adsrvr.org/track/imp?x=1"></div>'}]}],
        "ext": {"responsetimemillis": {"rubicon_s2s": 120, "ix_s2s": 300},
                "errors": {"ix_s2s": [{"code": 1, "message": "timeout"}]}},
    }  # fmt: skip
    r = parse_bid_response(json.dumps(body), 200, clf)
    assert r is not None and r["format"] == "openrtb" and r["no_bid"] is False
    [bid] = r["bids"]
    assert (bid["price"], bid["size"], bid["seat"], bid["media"]) == (
        0.42,
        "300x250",
        "rubicon",
        "banner",
    )
    assert bid["buyers"] == ["The Trade Desk"] and bid["adomain"] == ["brand.example"]
    assert r["pbs"]["responsetimemillis"]["ix_s2s"] == 300
    nbr = parse_bid_response(json.dumps({"id": "r1", "nbr": 2}), 200)
    assert nbr is not None and nbr["no_bid"] and nbr["nbr"] == 2


@pytest.mark.parametrize(
    ("body", "bids"),
    [
        ({"results": [], "cid": "x"}, 0),  # Kueez family, no bid
        ({"results": [{"cpm": 0.31, "width": 300, "height": 250, "ad": "<div/>"}]}, 1),
        ({"creatives": [], "syncs": []}, 0),  # CPMStar
        ({"nobids": True}, 0),  # OneTag
        ({"bids": []}, 0),  # Unruly
        ({"r": {"ad-1": [{"b": [{"cpm": 0.0}]}]}}, 0),  # zero price is not a bid
        ({"bids": [{"cpm": "0.55", "vastXml": "<VAST version='4.0'/>", "mediaType": "video"}]}, 1),
    ],
)
def test_custom_response_formats(body: dict, bids: int) -> None:
    r = parse_bid_response(json.dumps(body), 200)
    assert r is not None and len(r["bids"]) == bids and r["no_bid"] is (bids == 0)
    if bids and "vastXml" in json.dumps(body):
        assert r["bids"][0]["media"] == "video" and r["bids"][0]["vast"]


# Invented Index Exchange client response (htlb.casalemedia.com/openrtb/pbjs): price is an
# integer in cents, seat is IX's numeric buyer seat, and the VAST bid has no w/h.
IX_URL = "https://htlb.casalemedia.com/openrtb/pbjs?s=1000001"
IX_REQUEST = {
    "id": "q1",
    "imp": [
        {"id": "imp-banner", "banner": {"format": [{"w": 300, "h": 250}]}},
        {"id": "imp-video", "video": {"w": 640, "h": 480, "mimes": ["video/mp4"]}},
    ],
}
IX_RESPONSE = {
    "id": "q1", "cur": "USD",
    "seatbid": [
        {"seat": "1234567", "bid": [{
            "id": "b1", "impid": "imp-video", "price": 9, "mtype": 2, "crid": "900001",
            "adomain": ["brand.example"], "adm": '<VAST version="4.0"><Ad id="x"/></VAST>'}]},
        {"seat": "42", "bid": [{
            "id": "b2", "impid": "imp-banner", "price": 23, "w": 300, "h": 250, "mtype": 1,
            "crid": "900002", "adm": "<div>ad</div>"}]},
    ],
}  # fmt: skip


def test_ix_client_bids_are_cents_with_buyer_seats() -> None:
    r = parse_bid_response(json.dumps(IX_RESPONSE), 200, url=IX_URL, request=json.dumps(IX_REQUEST))
    assert r is not None
    video, banner = r["bids"]
    assert (video["price"], video["seat"], video["buyer_seat"]) == (0.09, None, "1234567")
    assert (video["size"], video["media"], video["vast"], video["currency"]) == (
        "640x480",
        "video",
        True,
        "USD",
    )
    assert (banner["price"], banner["buyer_seat"], banner["size"]) == (0.23, "42", "300x250")
    assert "markup" not in video  # markup stays out of the stored parse


def test_same_body_elsewhere_is_not_rescaled() -> None:
    """Only IX's client endpoint is in cents; Prebid Server's ix_s2s seat is in dollars."""
    pbs = {
        "seatbid": [{"seat": "ix_s2s", "bid": [{"impid": "1", "price": 0.04, "adm": "<VAST/>"}]}]
    }
    r = parse_bid_response(json.dumps(pbs), 200, url="https://pbs.example/openrtb2/auction")
    assert r is not None
    [bid] = r["bids"]
    assert (bid["price"], bid["seat"], bid["buyer_seat"], bid["size"]) == (
        0.04,
        "ix_s2s",
        None,
        None,
    )


def test_pbs_cached_vast_url_and_string_price() -> None:
    body = {"cur": "USD", "seatbid": [{"seat": "rubicon", "bid": [{
        "impid": "v", "price": "0.14", "crid": "c", "ext": {"prebid": {"type": "video", "cache": {
            "vastXml": {"url": "https://pbs.example/cache?uuid=abc", "cacheId": "abc"}}}}}]}]}  # fmt: skip
    request = {"imp": [{"id": "v", "video": {"w": 640, "h": 360}}]}
    [bid] = normalise_bids(body, url="https://pbs.example/openrtb2/auction", request=request)
    assert (bid["price"], bid["seat"], bid["media"], bid["vast"]) == (
        0.14,
        "rubicon",
        "video",
        True,
    )
    assert (bid["markup"], bid["markup_source"], bid["size"]) == (
        "https://pbs.example/cache?uuid=abc",
        "vast_url",
        "640x360",
    )
    assert bid["has_adm"] is False


# -- VAST --------------------------------------------------------------------------------

INLINE = """<?xml version="1.0" encoding="UTF-8"?>
<VAST version="4.0"><Ad id="a1"><InLine>
  <AdSystem>DBM</AdSystem><AdTitle>Spot</AdTitle><Advertiser>Brand</Advertiser>
  <Impression><![CDATA[https://t.example/imp]]></Impression>
  <Error><![CDATA[https://t.example/err?code=[ERRORCODE]]]></Error>
  <Creatives><Creative id="c9"><Linear><Duration>00:00:15</Duration>
    <TrackingEvents><Tracking event="start"><![CDATA[https://t.example/start]]></Tracking>
      <Tracking event="firstQuartile"><![CDATA[https://t.example/q1]]></Tracking></TrackingEvents>
    <VideoClicks><ClickThrough><![CDATA[https://brand.example/]]></ClickThrough></VideoClicks>
    <MediaFiles><MediaFile delivery="progressive" type="video/mp4" width="1280" height="720" bitrate="2000">
      <![CDATA[https://media.example/v.mp4]]></MediaFile></MediaFiles>
  </Linear></Creative></Creatives></InLine></Ad></VAST>"""


def test_inline_vast() -> None:
    v = parse_vast(INLINE)
    assert v is not None and v["version"] == "4.0" and v["empty"] is False
    [ad] = v["ads"]
    assert (ad["kind"], ad["ad_system"], ad["advertiser"]) == ("inline", "DBM", "Brand")
    assert ad["creative_ids"] == ["c9"] and ad["durations"] == ["00:00:15"]
    assert ad["media_files"][0]["type"] == "video/mp4" and ad["media_files"][0]["url"].endswith(
        "v.mp4"
    )
    assert ad["tracking"]["firstQuartile"] == ["https://t.example/q1"]
    assert ad["impressions"] == ["https://t.example/imp"]


def test_vpaid_video_urls_come_from_ad_parameters() -> None:
    base = "https://m.example/a.mp4/mp4_180p.mp4"
    for params in (
        f"<![CDATA[<videoUrl>{base}</videoUrl><img>https://m.example/x.jpg</img>]]>",
        f"&lt;videoUrl&gt;{base}?a=1&lt;/videoUrl&gt;",
        '{"url":"' + base.replace("/", "\\/") + '"}',
    ):
        v = parse_vast(
            '<VAST version="4.2"><Ad id="1"><InLine><AdSystem>S</AdSystem><Creatives><Creative>'
            f"<Linear><AdParameters>{params}</AdParameters></Linear></Creative></Creatives>"
            "</InLine></Ad></VAST>"
        )
        assert v is not None and v["ads"][0]["parameter_media"] == [base]
        assert v["ads"][0]["media_files"] == []


def test_wrapper_empty_and_non_vast() -> None:
    wrapper = '<VAST version="3.0"><Ad><Wrapper><AdSystem>X</AdSystem><VASTAdTagURI>https://n.example/vast</VASTAdTagURI></Wrapper></Ad></VAST>'
    v = parse_vast(wrapper)
    assert v is not None and v["ads"][0]["kind"] == "wrapper"
    assert v["ads"][0]["wrapper_url"] == "https://n.example/vast"
    empty = parse_vast('<VAST version="4.0"><Error>https://t.example/e</Error></VAST>')
    assert empty is not None and empty["empty"] and empty["errors"] == ["https://t.example/e"]
    assert not looks_like_vast('var tpl = "<VAST version=4.0>";')  # a script mentioning VAST
    unsafe = parse_vast('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><VAST/>')
    assert unsafe is not None and "error" in unsafe


COMPANION_HTML = "<!DOCTYPE html><html><body><img src='https://c.example/banner.png'></body></html>"
VAST_WITH_COMPANION = f"""<VAST version="4.2"><Ad id="a1"><InLine>
  <AdSystem>GDFP</AdSystem>
  <Impression><![CDATA[https://t.example/imp]]></Impression>
  <Creatives>
    <Creative id="c1"><Linear><Duration>00:00:15</Duration>
      <TrackingEvents><Tracking event="start"><![CDATA[https://t.example/start]]></Tracking>
      </TrackingEvents>
      <MediaFiles><MediaFile delivery="progressive" type="video/mp4" width="1280" height="720">
        <![CDATA[https://media.example/v.mp4]]></MediaFile></MediaFiles>
    </Linear></Creative>
    <Creative id="c2"><CompanionAds><Companion width="300" height="250">
      <HTMLResource><![CDATA[{COMPANION_HTML}]]></HTMLResource>
    </Companion></CompanionAds></Creative>
  </Creatives></InLine></Ad></VAST>"""


def test_html_companion_with_doctype_does_not_reject_the_vast() -> None:
    v = parse_vast(VAST_WITH_COMPANION)
    assert v is not None and "error" not in v
    [ad] = v["ads"]
    assert ad["media_files"][0]["url"] == "https://media.example/v.mp4"
    assert ad["impressions"] == ["https://t.example/imp"]
    assert ad["tracking"]["start"] == ["https://t.example/start"]
    assert ad["creative_ids"] == ["c1", "c2"]


@pytest.mark.parametrize(
    "prolog",
    [
        "",
        "\ufeff",
        "  \n\t",
        '<?xml version="1.0" encoding="UTF-8"?>',
        '\ufeff <?xml version="1.0"?>\n<!-- served by an ad server -->\n',
        "<!-- a comment that names <VAST> and <!DOCTYPE html> and <!ENTITY a 'b'> -->",
    ],
)
def test_safe_prologs_before_the_vast_root(prolog: str) -> None:
    v = parse_vast(prolog + VAST_WITH_COMPANION)
    assert v is not None and "error" not in v
    assert v["ads"][0]["media_files"][0]["url"] == "https://media.example/v.mp4"


@pytest.mark.parametrize(
    "prolog",
    [
        '<!DOCTYPE x [<!ENTITY a "b">]>',
        '<!doctype x [<!entity a "b">]>',
        '\ufeff  <?xml version="1.0"?>\n<!-- c -->\n<!DOCTYPE VAST SYSTEM "http://evil.example/x.dtd">',
        # the XML declaration holds `<!--`, so removing comments first would hide the DOCTYPE
        '<?xml version="1.0" x="<!--"?><!DOCTYPE x [<!ENTITY a "b">]><!-- -->',
    ],
)
def test_doctype_or_entity_in_the_prolog_is_still_refused(prolog: str) -> None:
    v = parse_vast(prolog + VAST_WITH_COMPANION)
    assert v is not None and "DOCTYPE/ENTITY" in v["error"]
    assert "ads" not in v


def test_declarations_inside_the_vast_root_do_not_parse() -> None:
    # Outside CDATA, expat rejects a DOCTYPE in element content, so no entity can be defined.
    inside = '<VAST version="4.0"><!DOCTYPE x [<!ENTITY a "b">]><Ad/></VAST>'
    v = parse_vast(inside)
    assert v is not None and v["error"].startswith("XML parse error")
    undefined = parse_vast('<VAST version="4.0"><Error>&a;</Error></VAST>')
    assert undefined is not None and undefined["error"].startswith("XML parse error")


def test_a_document_without_a_vast_root_is_not_vast() -> None:
    for text in (
        "<html><body>" + COMPANION_HTML + "</body></html>",
        COMPANION_HTML,
        '<!DOCTYPE x [<!ENTITY a "b">]><other/>',
        "",
        None,
    ):
        assert not looks_like_vast(text) and parse_vast(text) is None


# -- GAM ---------------------------------------------------------------------------------


def test_gpt_display_request() -> None:
    url = (
        "https://securepubads.g.doubleclick.net/gampad/ads?iu_parts=22887417833,medal_400x300,medal_728"
        "&enc_prev_ius=/0/1,/0/2&prev_iu_szs=400x300|300x250,728x90"
        "&prev_scp=hb_bidder%3Dkueezrtb%26hb_pb%3D0.40%26tude%3Dtrue|refresh_count%3D2"
        "&cust_params=is_home%3Dtrue&correlator=123&output=ldjh&gdpr=1&gdpr_consent=CQ&ppid=p"
    )
    assert is_gam_request(url)
    g = parse_gam_request(url)
    assert g["kind"] == "display" and g["correlator"] == "123"
    first, second = g["slots"]
    assert first["ad_unit"] == "/22887417833/medal_400x300" and first["sizes"] == [
        "400x300",
        "300x250",
    ]
    assert first["hb"] == {"hb_bidder": "kueezrtb", "hb_pb": "0.40"}
    assert second["ad_unit"] == "/22887417833/medal_728" and second["hb"] == {}
    assert g["page_targeting"] == {"is_home": "true"}
    assert g["has_gdpr_consent"] and g["has_ppid"]
    assert g["single_request"] and not g["has_secure_signals"] and g["privacy"] == []
    # Every parameter's name is kept, so one WinAd doesn't know yet is still on record.
    assert g["params"] == sorted(
        ["iu_parts", "enc_prev_ius", "prev_iu_szs", "prev_scp", "cust_params", "correlator",
         "output", "gdpr", "gdpr_consent", "ppid"]
    )  # fmt: skip


def test_gam_privacy_identity_and_page() -> None:
    url = (
        "https://securepubads.g.doubleclick.net/gampad/ads?iu_parts=1,a&enc_prev_ius=/0/1"
        "&prev_iu_szs=300x250&npa=1&rdp=1&tfcd=0&ltd=1&a3p=EncryptedSignals&addtl_consent=1~1.2"
        "&gpp=DBAA&gpp_sid=2&us_privacy=1---&url=https%3A%2F%2Fmedal.tv%2Fgames%2Fprivate-slug%3Fu%3D1"
    )
    g = parse_gam_request(url)
    assert g["privacy"] == ["limited_ads", "non_personalized_ads", "restricted_data_processing"]
    assert g["has_secure_signals"] and g["has_addtl_consent"] and g["has_gpp"]
    assert g["consent"] == {"gpp_sid": "2", "us_privacy": "1---"}
    assert g["page_host"] == "medal.tv" and not g["single_request"] and g["video"] == {}
    assert "private-slug" not in json.dumps(g) and "EncryptedSignals" not in json.dumps(g)


def test_gam_served_headers() -> None:
    served = parse_served_headers(
        {"Google-LineItem-Id": "6543210,-2,-1", "google-creative-id": "138,-2,-1",
         "google-mediationgroup-id": "510750,-2,x", "content-type": "text/plain"}
    )  # fmt: skip
    assert served == {
        "line_item_ids": [6543210, -2, -1],
        "creative_ids": [138, -2, -1],
        "yield_group_ids": [510750, -2, None],
    }
    assert parse_served_headers({"content-type": "text/plain"}) is None
    assert parse_served_headers(None) is None


def test_video_request_and_ldjh_response() -> None:
    url = "https://pubads.g.doubleclick.net/gampad/ads?iu=/1/medal_video&sz=640x360&output=vast&cust_params=hb_bidder%3Dix%26hb_cache_id%3Dc1"
    g = parse_gam_request(
        url
        + "&vpos=preroll&vpmute=1&plcmt=2&sdkv=h.3.700.0&description_url=https%3A%2F%2Fmedal.tv%2Fx"
    )
    assert g["kind"] == "video" and g["slots"][0]["hb"] == {"hb_bidder": "ix", "hb_cache_id": "c1"}
    assert g["video"] == {"vpos": "preroll", "vpmute": "1", "plcmt": "2", "sdkv": "h.3.700.0"}
    assert g["page_host"] == "medal.tv" and not g["single_request"]
    body = '{"/1/medal_400x300":["html",0,null,null,0,280,336,1]}\n<html>creative</html>'
    assert parse_ldjh(body) == {
        "slots": [{"ad_unit": "/1/medal_400x300", "type": "html", "size": "336x280"}]
    }
    assert not is_gam_request("https://cm.g.doubleclick.net/pixel")


# -- runner ------------------------------------------------------------------------------


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_analyse_replayed_fixture_is_rerunnable(tmp_path: Path) -> None:
    db = tmp_path / "w.db"
    session_id, _, _ = asyncio.run(replay_recording(STARTUP, db))
    store = Store(db)
    first = analyse_session(store, session_id)
    assert first.get("bid_request", 0) > 20 and first.get("gam_request", 0) > 0
    again = analyse_session(store, session_id)
    assert {k: v for k, v in again.items() if k != "reclassified"} == {
        k: v for k, v in first.items() if k != "reclassified"
    }
    assert "reclassified" not in again  # nothing left to re-label the second time
    store.close()
