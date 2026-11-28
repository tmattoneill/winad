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
