import pytest

from winad.core.classifier import Classifier, Match, Rule


@pytest.fixture(scope="module")
def clf() -> Classifier:
    return Classifier.load_default()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://securepubads.g.doubleclick.net/gampad/ads?iu_parts=1,abc",
            Match("Google Ad Manager", "ad_server"),
        ),
        (
            "https://securepubads.g.doubleclick.net/tag/js/gpt.js",
            Match("Google Publisher Tag", "ad_library"),
        ),
        (
            "https://pubads.g.doubleclick.net/gampad/ads?output=vast",
            Match("Google Ad Manager (video)", "video"),
        ),
        ("https://pbs.example.com/openrtb2/auction", Match("Prebid Server", "prebid_server")),
        ("https://pbs.example.com/cookie_sync", Match("Prebid Server user sync", "identity")),
        ("https://htlb.casalemedia.com/openrtb/pbjs", Match("Index Exchange", "ssp")),
        ("https://id5-sync.com/g/v2/123.json", Match("ID5", "identity")),
        ("https://api.rlcdn.com/api/identity/envelope", Match("LiveRamp", "identity")),
        ("https://prod.uidapi.com/v2/token/generate", Match("UID2", "identity")),
        ("https://cdn.example.com/js/prebid9.41.0.js", Match("Prebid.js", "ad_library")),
        ("https://ads.example.com/vast/tag.xml", Match("Unknown (VAST)", "video")),
    ],
)
def test_known_vendors(clf: Classifier, url: str, expected: Match) -> None:
    assert clf.classify(url) == expected


def test_specific_rule_wins_over_generic(clf: Classifier) -> None:
    # cm.g.doubleclick.net must hit the cookie-match rule, not the generic doubleclick one.
    assert clf.classify("https://cm.g.doubleclick.net/pixel?google_nid=x") == Match(
        "Google cookie match", "identity"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://medal.tv/api/clips",
        "https://notpubmatic.com/whatever",  # suffix match must be on a dot boundary
        "data:image/png;base64,AAAA",
        "chrome-extension://abc/script.js",
        "not a url at all",
    ],
)
def test_non_ad_traffic(clf: Classifier, url: str) -> None:
    assert clf.classify(url) is None


def test_host_suffix_is_case_insensitive(clf: Classifier) -> None:
    assert clf.classify("https://HB.PubMatic.com/translator") == Match("PubMatic", "ssp")


def test_fields_combine_with_and() -> None:
    rule = Rule.from_dict(
        {"vendor": "X", "category": "c", "match": {"host_suffix": "a.com", "path_contains": "/bid"}}
    )
    assert rule.matches("x.a.com", "/bid/1")
    assert not rule.matches("x.a.com", "/other")
    assert not rule.matches("b.com", "/bid/1")


def test_rejects_unknown_match_keys() -> None:
    with pytest.raises(ValueError, match="unknown match keys"):
        Rule.from_dict({"vendor": "X", "category": "c", "match": {"hostname": "a.com"}})


def test_rejects_empty_match() -> None:
    with pytest.raises(ValueError, match="empty match"):
        Rule.from_dict({"vendor": "X", "category": "c", "match": {}})


@pytest.mark.parametrize(
    ("url", "vendor"),
    [
        ("https://prebid-server.rubiconproject.com/openrtb2/auction", "Prebid Server"),
        ("https://amspbs.com/openrtb2/auction", "Prebid Server"),
        ("https://exchange.kueezrtb.com/prebid/multi/x", "Kueez"),
        ("https://prebid.smilewanted.com/", "SmileWanted"),
        ("https://ssl.p.jwpcdn.com/player/v/8.51.19/vast.js", "JW Player"),
        ("https://bid.g.doubleclick.net/dbm/vast", "Google DV360 (VAST)"),
        ("https://maestro-ew1.tps.dv.tech/x", "DoubleVerify"),
        ("https://prebid.newbidder.io/bid", "Unknown Prebid bidder"),
    ],
)
def test_vendors_seen_in_medal_probe(clf: Classifier, url: str, vendor: str) -> None:
    match = clf.classify(url)
    assert match is not None and match.vendor == vendor


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # The Trade Desk bids direct through its Prebid adapter; the rest of adsrvr.org is sync.
        ("https://direct.adsrvr.org/bid/bidder/abc123", ("The Trade Desk", "ssp")),
        ("https://vat-bid.adsrvr.org/bid/feedback/openx?t=1", ("The Trade Desk (bid feedback)", "ssp")),
        ("https://match.adsrvr.org/track/usersync?us_privacy=1", ("The Trade Desk", "identity")),
        ("https://exchange.omni-dex.io/prebid/multi/x", ("Omnidex", "ssp")),
        ("https://hb.yellowblue.io/hb-multi", ("Yellowblue", "ssp")),
        ("https://ads-2474f.iionads.com/hb", ("Iion", "ssp")),
        ("https://bids.newexchange.example/prebid/multi/1", ("Unknown Prebid bidder", "ssp")),
        ("https://bids.newexchange.example/hb-multi", ("Unknown Prebid bidder", "ssp")),
    ],
)  # fmt: skip
def test_bidders_seen_in_soak(clf: Classifier, url: str, expected: tuple[str, str]) -> None:
    match = clf.classify(url)
    assert match is not None and (match.vendor, match.category) == expected


def test_prebid_path_catch_all_is_anchored(clf: Classifier) -> None:
    assert clf.classify("https://x.example/hbx") is None
    assert clf.classify("https://x.example/assets/prebid-logo.png") is None


def test_first_party_hosts_ignored(clf: Classifier) -> None:
    assert clf.classify("https://api-v2.medal.tv/hls/x/master.m3u8") is None
    assert clf.is_ignored("cdn.medal.tv")
    assert not clf.is_ignored("notmedal.tv")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("ttd", ["The Trade Desk"]),  # Prebid bidder code
        ("TTD", ["The Trade Desk"]),
        ("rubicon", ["Magnite"]),
        ("kueezrtb", ["Kueez"]),  # code not listed: matched to the vendor by name
        ("media.net", ["Media.net"]),  # exact vendor name, punctuation ignored
        ("xandr", ["Microsoft (Xandr)"]),  # part of a name
        ("dv360", ["Google DV360 (VAST)", "Google DV360"]),  # vendor and buyer names
        ("no such vendor", []),
    ],
)
def test_resolve_finds_vendors_by_code_or_name(
    clf: Classifier, query: str, expected: list[str]
) -> None:
    assert clf.resolve(query) == expected


def test_vendor_for_code(clf: Classifier) -> None:
    assert clf.vendor_for_code("appnexus") == "Microsoft (Xandr)"
    assert clf.vendor_for_code("cootlogix") == "Cootlogix"  # by name
    assert clf.vendor_for_code("unknownbidder") is None
    assert clf.vendor_for_code(None) is None


def test_buyers_found_by_host_inside_bid_markup(clf: Classifier) -> None:
    adm = '<img src="https://insight.adsrvr.org/track/imp?x=1"><script src="https://x.criteo.net/a.js">'
    assert clf.buyers_in(adm) == ["The Trade Desk", "Criteo"]
    assert clf.buyers_in("https://bid.g.doubleclick.net/dbm/vast?x") == ["Google DV360"]
    # A host that only contains the name is not a match.
    assert clf.buyers_in("https://notadsrvr.org.example/x adsrvr.orgx") == []
    assert clf.buyers_in(None) == []


def test_s2s_codes_fold_into_their_vendor() -> None:
    c = Classifier.load_default()
    assert c.vendor_for_code("ix_s2s") == "Index Exchange"
    assert c.vendor_for_code("RUBICON_S2S") == "Magnite"
    assert c.vendor_for_code("rise_s2s") == "Rise"
    assert c.vendor_for_code("teal") == "Teal"
    assert c.vendor_for_code("league-m") == "LeagueM"
    assert c.vendor_for_code("_s2s") is None
    assert c.vendor_for_code("nothing_s2s") is None


def test_query_contains() -> None:
    clf = Classifier.load_default()
    rtis = "https://api.rlcdn.com/api/identity/envelope?pid=13310&gdpr=1"
    assert clf.classify(rtis) == Match("Amazon (LiveRamp RTIS)", "identity")
    own = "https://api.rlcdn.com/api/identity/v2/envelope?pid=14471&it=4"
    assert clf.classify(own) == Match("LiveRamp", "identity")
    # the query, not the path
    assert (
        Rule.from_dict(
            {"vendor": "x", "category": "ssp", "match": {"query_contains": "a=1"}}
        ).matches("h.example", "/a=1", "b=2")
        is False
    )
