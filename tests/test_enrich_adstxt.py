"""ads.txt source, parser, vendor join and the three comparisons (E3).

Account IDs are invented. No test touches the network: fetches go through a fake fetcher.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from winad.analysis.run import analyse_session
from winad.capture.offline import replay_recording
from winad.cli.main import app
from winad.core.classifier import Classifier, Rule
from winad.enrich.adstxt import parse
from winad.enrich.cli import _ads_txt_comparisons, run_compare, run_fetch, run_map
from winad.enrich.compare_adstxt import (
    AUTHORISED,
    NO_DOMAIN,
    NOT_LISTED,
    NOT_LISTED_BY_HOST,
    compare,
)
from winad.enrich.config import EnrichConfig, SourceConfig, load_config
from winad.enrich.db import EnrichmentDB
from winad.enrich.http import Response
from winad.enrich.reference import Snapshot
from winad.enrich.session import SessionView, declared
from winad.enrich.sources import Context
from winad.enrich.sources.ads_txt import fetch as fetch_ads_txt
from winad.enrich.sources.ads_txt import targets
from winad.storage.db import Store

pytestmark = pytest.mark.usefixtures("no_network")

STARTUP = Path(__file__).parent / "fixtures" / "medal-startup-45s.redacted.jsonl.gz"

ADS_TXT = (
    "﻿"
    + """\
# Google AdX - DIRECT
google.com, pub-0000000000000001, DIRECT, f08c47fec0942fa0
# Index Exchange - DIRECT
indexexchange.com, 100001, DIRECT, 50b1c356f2c5c8fc
pubmatic.com, 100002, RESELLER, 5d62403b186f2ace
video.unrulymedia.com, 100003, DIRECT
flashb.id, 100004, DIRECT
amxrtb.com, 100005, DIRECT
newssp.example, 100006, DIRECT
example.org, 1, DIRECT  # the publisher's own OpenPath-style line
badseller.example 5001589, DIRECT
weird.example, 7, MAYBE
contact=ads@example.org
OWNERDOMAIN = example.org
colour=blue
"""
)


def fake_fetcher(responses: dict[str, Response]):
    calls: list[str] = []

    def fetcher(url: str, headers: dict[str, str]) -> Response:
        calls.append(url)
        return responses.get(url, Response(url, url, 404, b"", "HTTP 404"))

    fetcher.calls = calls  # type: ignore[attr-defined]
    return fetcher


# -- parser ------------------------------------------------------------------------------


def test_parser_reads_records_variables_sections_and_keeps_bad_lines() -> None:
    ads = parse(ADS_TXT)
    assert [r.domain for r in ads.records][:3] == [
        "google.com",
        "indexexchange.com",
        "pubmatic.com",
    ]
    assert len(ads.records) == 8
    first = ads.records[0]
    assert (first.line, first.relationship, first.cert_id, first.section) == (
        2, "DIRECT", "f08c47fec0942fa0", "Google AdX - DIRECT",
    )  # fmt: skip
    assert ads.records[3].section == "Index Exchange - DIRECT"  # carries down
    assert ads.records[3].cert_id is None
    assert ads.variable("ownerdomain") == ["example.org"]
    assert ads.variable("contact") == ["ads@example.org"]
    reasons = {p.line: p.reason for p in ads.problems}
    assert "expected 'domain, account id" in reasons[11]  # missing comma after the domain
    assert "not DIRECT or RESELLER" in reasons[12]
    assert "unknown variable 'colour'" in reasons[15]
    assert "line 11" in ads.problems[0].describe()
    assert ads.domains("RESELLER") == ["pubmatic.com"]


def test_parser_tolerates_empty_and_comment_only_files() -> None:
    assert parse("").records == []
    assert parse("# nothing\n\n").problems == []


# -- vendor join ---------------------------------------------------------------------------


def test_rules_join_ads_txt_domains_to_vendors() -> None:
    c = Classifier.load_default()
    assert c.vendor_for_ads_txt("indexexchange.com") == "Index Exchange"  # explicit
    assert c.vendor_for_ads_txt("pubmatic.com") == "PubMatic"  # own host
    assert c.vendor_for_ads_txt("video.unrulymedia.com") == "Nexxen (Unruly)"
    assert c.vendor_for_ads_txt("flashb.id") == "Sparteo"
    assert c.vendor_for_ads_txt("amxrtb.com") == "AMX"
    assert c.vendor_for_ads_txt("google.com") == "Google Ad Manager"
    assert c.vendor_for_ads_txt("newssp.example") is None
    assert c.vendor_for_ads_txt("adsafeprotected.com") is None  # measurement isn't a seller
    assert "casalemedia.com" in c.ads_txt_domains("Index Exchange")
    assert c.ads_txt_domains("Index Exchange")[0] == "indexexchange.com"
    # ads_txt never changes classification
    assert c.classify("https://indexexchange.com/x") is None


def test_rule_accepts_a_single_ads_txt_string() -> None:
    rule = Rule.from_dict(
        {"vendor": "X", "category": "ssp", "match": {"host_suffix": "x.test"}, "ads_txt": "X.com"}
    )
    assert rule.ads_txt == ("x.com",)


# -- declared domains ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"site": {"domain": "www.Example.org", "page": "https://other.test/"}},
            ("example.org", None),
        ),
        ({"site": {"page": "https://example.org/ads/x?y=1"}}, ("example.org", None)),
        ({"app": {"bundle": "com.x", "domain": "app.example"}}, (None, "app.example")),
        ({"app": {"bundle": "com.x"}}, (None, "(app without a domain)")),
        ({"imp": []}, (None, None)),
        ([1, 2], (None, None)),
    ],
)
def test_declared(body, expected) -> None:
    assert declared(body) == expected


# -- source --------------------------------------------------------------------------------


def test_source_follows_redirects_and_reports_bad_lines(tmp_path: Path) -> None:
    fetcher = fake_fetcher(
        {
            "https://example.org/ads.txt": Response(
                "https://example.org/ads.txt",
                "https://wrapper.example/x/ads.txt",
                200,
                ADS_TXT.encode(),
            ),  # fmt: skip
            "https://html.example/ads.txt": Response(
                "https://html.example/ads.txt", "https://html.example/", 200, b"<html>hi</html>"
            ),
        }
    )
    ctx = Context(home=tmp_path, fetcher=fetcher, now=1000.0, site_domains=["example.org"])
    cfg = SourceConfig("ads_txt", "ads_txt", {}, tmp_path)
    (snap,) = fetch_ads_txt(cfg, ctx)
    assert snap.ok and snap.final_url == "https://wrapper.example/x/ads.txt"
    assert snap.raw == ADS_TXT.encode() and snap.expires_at == 1000.0 + 24 * 3600
    assert len(snap.notes) == 3 and snap.notes[0].startswith("line 11")

    ctx.site_domains = ["html.example", "missing.example"]
    ctx.app_domains = ["app.example", "(app without a domain)"]
    html, missing, app_file = fetch_ads_txt(cfg, ctx)
    assert "not an ads.txt" in (html.error or "")
    assert missing.error == "HTTP 404"
    assert app_file.params == {"domain": "app.example", "file": "app-ads.txt"}

    override = SourceConfig("ads_txt", "ads_txt", {"domains": ["Example.org"]}, tmp_path)
    assert [s.params["domain"] for s in fetch_ads_txt(override, ctx)][0] == "example.org"


ODD_DOMAINS = [
    "bücher.example",  # internationalised name
    "exa mple.org",  # a space
    "https://example.org/",  # a URL, not a domain
    "example.org/ads.txt",
    "example.org:8080",
    "user@example.org",
    "[::1",  # urlsplit rejects it as a broken IPv6 literal
    "a" * 64 + ".example",  # a label over 63 characters
    ".".join(["abcdefghij"] * 26) + ".org",  # over 253 characters in all
    "double..dot.example",
    "-lead.example",
    "localhost",  # no dot: not a registrable name
    "10.0.0.1",  # an address, not a name
]


def test_unusable_domains_are_skipped_with_a_reason_and_the_rest_still_fetch(
    tmp_path: Path,
) -> None:
    fetcher = fake_fetcher(
        {"https://example.org/ads.txt": Response("u", "u", 200, ADS_TXT.encode())}
    )
    cfg = SourceConfig("ads_txt", "ads_txt", {"domains": [*ODD_DOMAINS, "example.org"]}, tmp_path)
    snaps = fetch_ads_txt(cfg, Context(home=tmp_path, fetcher=fetcher, now=1000.0))
    assert fetcher.calls == ["https://example.org/ads.txt"]  # type: ignore[attr-defined]
    *skipped, good = snaps
    assert good.ok and good.params["domain"] == "example.org"
    assert len(skipped) == len(ODD_DOMAINS)
    for snap in skipped:
        assert snap.error and snap.error.startswith("unusable domain"), snap.error
        assert snap.raw is None and len(str(snap.params["domain"])) <= 100


def test_a_declared_domain_urlsplit_rejects_still_reaches_the_source() -> None:
    # `_host` used to raise ValueError here, so one odd bid request aborted the whole run.
    site, app = declared({"site": {"domain": "[::1"}, "app": {"domain": "https://[x/"}})
    assert site == "[::1" and app == "https://[x/"
    assert declared({"site": {"domain": "x" * 1000}})[0] == "x" * 300  # kept short


def test_run_fetch_survives_odd_domains(tmp_path: Path) -> None:
    (tmp_path / "enrichment.yaml").write_text(
        "sources:\n  ads_txt:\n    type: ads_txt\n    domains: 'https://example.org/, [::1, example.org'\n",
        encoding="utf-8",
    )
    fetcher = fake_fetcher(
        {"https://example.org/ads.txt": Response("u", "u", 200, ADS_TXT.encode())}
    )
    con = Console(width=200, no_color=True, record=True)
    assert run_fetch(con, home=tmp_path, fetcher=fetcher) == 0
    text = con.export_text()
    assert "skipped (unusable domain" in text
    assert text.count("unusable domain") == 2
    assert fetcher.calls == ["https://example.org/ads.txt"]  # type: ignore[attr-defined]
    db = EnrichmentDB(tmp_path / "enrichment.db")
    assert len(db.snapshots("ads_txt")) == 3  # the two skips are recorded beside the fetch
    db.close()


# -- expiry --------------------------------------------------------------------------------


def test_ttl_hours_sets_the_expiry_and_a_bad_value_falls_back_to_a_day(tmp_path: Path) -> None:
    ctx = Context(home=tmp_path, fetcher=fake_fetcher({}), now=1000.0, site_domains=["example.org"])
    for ttl, hours in ((2, 2), (0.5, 0.5), ("soon", 24), (-3, 24), (None, 24)):
        cfg = SourceConfig("ads_txt", "ads_txt", {"ttl_hours": ttl}, tmp_path)
        (snap,) = fetch_ads_txt(cfg, ctx)
        assert snap.expires_at == 1000.0 + hours * 3600, ttl


def stored_comparison(tmp_path: Path, expires_at: float) -> str:
    db = EnrichmentDB(tmp_path / "enrichment.db")
    db.add(
        Snapshot(
            "ads_txt",
            "ads_txt",
            {"domain": "example.org", "file": "ads.txt"},
            1000.0,
            raw=ADS_TXT.encode(),
            url="https://example.org/ads.txt",
            final_url="https://example.org/ads.txt",
            status=200,
            expires_at=expires_at,
        )  # fmt: skip
    )
    db.close()
    cfg: EnrichConfig = load_config(tmp_path)
    src = SourceConfig("ads_txt", "ads_txt", {}, tmp_path)
    con = Console(width=200, no_color=True, record=True)
    assert _ads_txt_comparisons(
        con, cfg, src, view(site_domains=Counter({"example.org": 1})), Classifier.load_default()
    )
    return con.export_text()


def test_compare_flags_a_snapshot_past_its_expiry(tmp_path: Path) -> None:
    text = stored_comparison(tmp_path, expires_at=2000.0)
    assert "stale" in text and "winad enrich" in text


def test_compare_does_not_flag_a_snapshot_within_its_expiry(tmp_path: Path) -> None:
    assert "stale" not in stored_comparison(tmp_path, expires_at=time.time() + 3600)


def test_a_snapshot_with_no_expiry_is_never_stale(tmp_path: Path) -> None:
    assert "stale" not in stored_comparison(tmp_path, expires_at=None)  # type: ignore[arg-type]


def test_domain_options_given_as_one_comma_string_are_split(tmp_path: Path) -> None:
    ctx = Context(home=tmp_path, fetcher=fake_fetcher({}), site_domains=["seen.example"])
    cfg = SourceConfig(
        "ads_txt", "ads_txt",
        {"domains": "A.example,b.example", "app_domains": "c.example d.example"}, tmp_path,
    )  # fmt: skip
    assert targets(cfg, ctx) == [
        ("a.example", "ads.txt"),
        ("b.example", "ads.txt"),
        ("c.example", "app-ads.txt"),
        ("d.example", "app-ads.txt"),
    ]


# -- comparisons ---------------------------------------------------------------------------


def view(**kw) -> SessionView:
    v = SessionView(id=7, profile="medal")
    v.vendors = {
        "Index Exchange": Counter(ssp=10),
        "Sparteo": Counter(ssp=3),  # sync pixels only: not a bid request
        "AMX": Counter(ssp=2),
        "Cootlogix": Counter(ssp=3),
        "Google Ad Manager": Counter(ad_server=4),
    }
    v.bidders = Counter(
        {"Index Exchange": 10, "AMX": 2, "Cootlogix": 3, "Criteo": 1, "Unlisted SSP": 1}
    )
    v.unclassified_ad_hosts = Counter(
        {"a.amxrtb.com": 2, "cdn.newssp.example": 5, "rtb.newssp.io": 1, "cdn.unrelated.test": 9}
    )
    v.has_ad_context = True
    for k, val in kw.items():
        setattr(v, k, val)
    return v


def test_three_comparisons_and_work_list() -> None:
    c = compare("example.org", parse(ADS_TXT), view(), Classifier.load_default())
    status = {s.vendor: s.status for s in c.called}
    assert status == {
        "Index Exchange": AUTHORISED,
        "AMX": AUTHORISED,
        "Cootlogix": NOT_LISTED_BY_HOST,  # only its traffic host could be tried
        "Criteo": NOT_LISTED,  # criteo.com is its known seller domain
        "Unlisted SSP": NO_DOMAIN,  # no rule at all: can't check, not "unauthorised"
    }
    assert [s.vendor for s in c.not_authorised] == ["Criteo", "Cootlogix"]  # confident first
    unseen = {s.domain: s.seen for s in c.direct_unseen}
    assert unseen == {"video.unrulymedia.com": "", "flashb.id": "sync only"}
    seen = {s.domain: s.seen for s in c.systems}
    assert seen["google.com"] == "called" and seen["indexexchange.com"] == "bid requests"
    assert [s.domain for s in c.work_list] == ["newssp.example"]  # example.org is the publisher
    likely = {h.host: (h.ads_txt_domain, h.how, h.vendor) for h in c.likely_ssps}
    assert likely == {
        "a.amxrtb.com": ("amxrtb.com", "subdomain", "AMX"),
        "cdn.newssp.example": ("newssp.example", "subdomain", None),
        "rtb.newssp.io": ("newssp.example", "same name", None),
    }
    assert c.coverage() == (6, 7)  # all but newssp.example; the publisher is excluded
    assert len(c.problems) == 3


# -- end to end on a recorded Medal session -------------------------------------------------


@pytest.mark.skipif(not STARTUP.exists(), reason="fixture not generated")
def test_recorded_session_produces_all_three_lists(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    db = tmp_path / "winad.db"
    sid, _, _ = asyncio.run(
        replay_recording(STARTUP, db, ad_pages=("medal.tv/ads/",), profile="medal")
    )
    store = Store(db)
    analyse_session(store, sid)
    store.close()
    medal_txt = ADS_TXT.replace("example.org", "medal.tv")
    fetcher = fake_fetcher(
        {
            "https://medal.tv/ads.txt": Response(
                "https://medal.tv/ads.txt", "https://wrapper.example/medal.tv/ads.txt", 200,
                medal_txt.encode(),
            )
        }
    )  # fmt: skip
    con = Console(width=220, no_color=True, record=True)
    assert run_fetch(con, home=tmp_path, fetcher=fetcher) == 0
    assert fetcher.calls == ["https://medal.tv/ads.txt"]  # type: ignore[attr-defined]
    fetched = con.export_text()
    assert "from https://wrapper.example/medal.tv/ads.txt" in fetched
    assert "finding: line 11" in fetched

    con = Console(width=220, no_color=True, record=True)
    assert run_compare(con, home=tmp_path) == 0
    text = con.export_text()
    for heading in (
        "Sellers called in session",
        "Authorised DIRECT sellers never seen",
        "likely SSPs",
        "classifier work list",
        "ads.txt lines that don't parse",
    ):
        assert heading in text
    assert "a.amxrtb.com" in text  # AMX's amxrtb.com traffic isn't classified yet
    assert "newssp.example" in text

    con = Console(width=220, no_color=True, record=True)
    assert run_map(con, "ads_txt", home=tmp_path) == 0
    assert "ads.txt coverage:" in con.export_text()

    out = CliRunner().invoke(app, ["enrich", "compare", "--db", str(db)])
    assert out.exit_code == 0, out.output


def test_no_session_means_nothing_fetched(tmp_path: Path) -> None:
    fetcher = fake_fetcher({})
    con = Console(width=200, no_color=True, record=True)
    assert run_fetch(con, home=tmp_path, fetcher=fetcher) == 0
    assert "Nothing fetched" in con.export_text()
    assert fetcher.calls == []  # type: ignore[attr-defined]
    assert not (tmp_path / "enrichment.db").exists()


def test_ads_txt_can_be_disabled(tmp_path: Path) -> None:
    (tmp_path / "enrichment.yaml").write_text(
        "sources:\n  ads_txt: {type: ads_txt, enabled: false}\n", encoding="utf-8"
    )
    con = Console(width=200, no_color=True, record=True)
    assert run_compare(con, home=tmp_path) == 0
    assert "disabled" in con.export_text()
