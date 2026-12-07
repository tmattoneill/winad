"""Mapping layer and `winad enrich map` (E2), against a synthetic wrapper file.

Bidder values, mappings and numbers are invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from rich.console import Console

from winad.core.classifier import Classifier
from winad.enrich.cli import bidder_weights, map_report, run_fetch, run_map
from winad.enrich.mapping import (
    BUILT_IN,
    CHANNEL,
    FILE,
    IGNORED,
    NAME,
    UNMAPPED,
    Mapping,
    MappingError,
    add_stubs,
    coverage,
    load_mapping,
)
from winad.enrich.reference import BaselineRow

pytestmark = pytest.mark.usefixtures("no_network")

RULES = """
bidder_codes:
  ix: Index Exchange
  rubicon: Magnite
rules:
  - { vendor: Index Exchange, category: ssp, match: { host_suffix: [casalemedia.com] } }
  - { vendor: Magnite, category: ssp, match: { host_suffix: [rubiconproject.com] } }
  - { vendor: Cootlogix, category: ssp, match: { host_suffix: [cootlogix.com] } }
  - { vendor: Alpha Exchange, category: ssp, match: { host_suffix: [alpha.test] } }
"""

MAPPING = {
    "bidder": {
        "suffixes": {"_s2s": "server"},
        "map": {"zeta": "Alpha Exchange", "ix": "Alpha Exchange", "blank": None},
        "channels": {"adx": "Google AdX", "direct": "Direct"},
        "ignore": ["other", "ix_s2s_test"],
    },
    "ad_unit": {"map": {"/1/desk_*": "/1/desk_*", "/1/exact": "/1/observed"}},
    "media_type": {"map": {"banner": "display"}},
}

WRAPPER_CSV = """window_start,window_end,bidder,metric,value
d1,d7,rubicon,impressions,400
d1,d7,rubicon_s2s,impressions,100
d1,d7,cootlogix,impressions,100
d1,d7,zeta,impressions,100
d1,d7,mystery,impressions,200
d1,d7,mystery_s2s,impressions,100
d1,d7,adx,impressions,500
d1,d7,other,impressions,50
d1,d7,rubicon,requests,99999
"""


@pytest.fixture
def classifier() -> Classifier:
    return Classifier.from_yaml(RULES)


@pytest.fixture
def mapping() -> Mapping:
    return Mapping.from_dict(MAPPING)


@pytest.mark.parametrize(
    ("value", "how", "vendor", "path"),
    [
        ("other", IGNORED, None, None),
        ("ix_s2s_test", IGNORED, None, None),  # ignore beats the suffix
        ("ADX", CHANNEL, "Google AdX", None),
        ("zeta", FILE, "Alpha Exchange", "client"),
        ("zeta_s2s", FILE, "Alpha Exchange", "server"),
        ("ix", FILE, "Alpha Exchange", "client"),  # the file beats the built-in code
        ("rubicon_s2s", BUILT_IN, "Magnite", "server"),
        ("cootlogix", NAME, "Cootlogix", "client"),
        ("blank", UNMAPPED, None, "client"),  # an empty stub entry is not a mapping
        ("mystery_s2s", UNMAPPED, None, "server"),
        ("_s2s", UNMAPPED, None, "client"),  # a bare suffix is not stripped to nothing
    ],
)
def test_resolution_order(
    mapping: Mapping, classifier: Classifier, value: str, how: str, vendor, path
) -> None:
    res = mapping.resolve_bidder(value, classifier)
    assert (res.how, res.vendor, res.path) == (how, vendor, path)
    assert res.value == value  # the original spelling is kept


def test_empty_mapping_still_uses_built_ins_and_names(classifier: Classifier) -> None:
    empty = load_mapping(None)
    assert empty.resolve_bidder("rubicon", classifier).how == BUILT_IN
    s2s = empty.resolve_bidder("rubicon_s2s", classifier)  # "_s2s" is built in
    assert (s2s.how, s2s.vendor, s2s.path) == (BUILT_IN, "Magnite", "server")
    assert empty.resolve_bidder("mystery_s2s", classifier).how == UNMAPPED
    assert empty.resolve_bidder("cootlogix", classifier).how == NAME


def test_ad_unit_and_media_type(mapping: Mapping) -> None:
    assert mapping.resolve_ad_unit("/1/exact") == "/1/observed"
    assert mapping.resolve_ad_unit("/1/desk_top") == "/1/desk_*"
    assert mapping.resolve_ad_unit("/2/other") is None
    assert mapping.resolve_media_type("Banner") == "display"
    assert mapping.resolve_media_type("video") is None


@pytest.mark.parametrize(
    "raw", [{"bidder": []}, {"bidder": {"ignore": "other"}}, {"bidder": {"map": ["ix"]}}]
)
def test_bad_mapping(raw) -> None:
    with pytest.raises(MappingError):
        Mapping.from_dict(raw)


def test_weights_prefer_impressions() -> None:
    rows = [
        BaselineRow("a", "b", "requests", 10, bidder="x"),
        BaselineRow("a", "b", "impressions", 3, bidder="x"),
        BaselineRow("a", "b", "impressions", 2, bidder="y"),
    ]
    assert bidder_weights(rows) == {"x": 3, "y": 2}
    assert bidder_weights(rows[:1]) == {"x": 10}
    assert bidder_weights([BaselineRow("a", "b", "cpm", 1, bidder="z")]) == {"z": 1}


def test_bidders_with_no_rows_for_the_chosen_metric_stay_at_zero() -> None:
    rows = [
        BaselineRow("a", "b", "impressions", 3, bidder="x"),
        BaselineRow("a", "b", "requests", 40, bidder="y"),  # no impressions row
        BaselineRow("a", "b", "cpm", 1.2, bidder="z"),  # only a price
        BaselineRow("a", "b", "impressions", 9),  # no bidder: not a bidder
    ]
    assert bidder_weights(rows) == {"x": 3, "y": 0, "z": 0}
    assert bidder_weights(rows[1:3]) == {"y": 40, "z": 0}


def test_map_report_lists_a_bidder_that_has_no_impressions(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    (tmp_path / "rules.yaml").write_text(RULES, encoding="utf-8")
    (tmp_path / "w.csv").write_bytes((WRAPPER_CSV + "d1,d7,newcomer,cpm,2.5\n").encode())
    (tmp_path / "mappings").mkdir()
    (tmp_path / "mappings" / "wrapper.yaml").write_text(yaml.safe_dump(MAPPING), encoding="utf-8")
    (tmp_path / "enrichment.yaml").write_text(
        "sources:\n  wrapper: {type: file, path: w.csv}\n", encoding="utf-8"
    )
    assert run_fetch(Console(quiet=True), home=tmp_path) == 0
    report = map_report("wrapper", home=tmp_path, classifier=Classifier.from_yaml(RULES))
    by_value = {row["value"]: row for row in report["rows"]}
    assert by_value["newcomer"]["share"] == 0 and by_value["newcomer"]["how"] == UNMAPPED
    assert "newcomer" in report["unmapped"]  # so `--stub` can offer it
    assert report["coverage"]["share"] == pytest.approx(0.7)  # no volume, no effect on coverage


def test_coverage_excludes_channels_and_ignored(mapping: Mapping, classifier: Classifier) -> None:
    rows = [
        BaselineRow("d1", "d7", "impressions", float(r.split(",")[4]), bidder=r.split(",")[2])
        for r in WRAPPER_CSV.strip().splitlines()[1:]
        if ",impressions," in r
    ]
    weights = bidder_weights(rows)
    cov = coverage((mapping.resolve_bidder(v, classifier), w) for v, w in weights.items())
    # bidders: rubicon 400 + rubicon_s2s 100 + cootlogix 100 + zeta 100 resolved = 700;
    # mystery 200 + mystery_s2s 100 unmapped = 300. adx (channel) and other (ignored) apart.
    assert (cov.resolved, cov.unmapped, cov.channel, cov.ignored) == (700, 300, 500, 50)
    assert cov.share == pytest.approx(0.7)
    assert "70.0%" in cov.describe()
    assert coverage([]).share is None


def test_add_stubs_keeps_existing_entries_and_backs_up(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump(MAPPING), encoding="utf-8")
    assert add_stubs(path, ["mystery", "Zeta", "mystery", "new_one"]) == ["mystery", "new_one"]
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["bidder"]["map"]["zeta"] == "Alpha Exchange"
    assert data["bidder"]["map"]["mystery"] is None and "new_one" in data["bidder"]["map"]
    assert (tmp_path / "m.yaml.bak").exists()
    assert add_stubs(path, ["mystery"]) == []
    fresh = tmp_path / "sub" / "new.yaml"
    assert add_stubs(fresh, ["a"]) == ["a"]
    assert yaml.safe_load(fresh.read_text(encoding="utf-8")) == {"bidder": {"map": {"a": None}}}


def test_map_command_lists_values_coverage_and_stubs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    (tmp_path / "rules.yaml").write_text(RULES, encoding="utf-8")  # user override of the rules
    (tmp_path / "w.csv").write_bytes(WRAPPER_CSV.encode())
    (tmp_path / "mappings").mkdir()
    (tmp_path / "mappings" / "wrapper.yaml").write_text(yaml.safe_dump(MAPPING), encoding="utf-8")
    (tmp_path / "enrichment.yaml").write_text(
        "sources:\n  wrapper: {type: file, path: w.csv}\n", encoding="utf-8"
    )
    quiet = Console(width=200, no_color=True, record=True)
    assert run_map(quiet, "wrapper", home=tmp_path) == 1  # nothing fetched yet
    assert run_fetch(quiet, home=tmp_path) == 0

    con = Console(width=200, no_color=True, record=True)
    assert run_map(con, "wrapper", home=tmp_path) == 0
    text = con.export_text()
    for expected in ("rubicon_s2s", "built-in", "Magnite", "server", "mystery", "unmapped"):
        assert expected in text
    assert "mapping coverage: 70.0%" in text
    assert "2 unmapped" in text
    rows = [line for line in text.splitlines() if "│" in line and "%" in line]
    assert rows[0].split("│")[1].strip() == "adx"  # largest share first

    con = Console(width=200, no_color=True, record=True)
    assert run_map(con, "wrapper", stub=True, home=tmp_path) == 0
    assert "Added 2 empty entries" in con.export_text()
    stubbed = yaml.safe_load((tmp_path / "mappings" / "wrapper.yaml").read_text(encoding="utf-8"))
    assert {"mystery", "mystery_s2s"} <= set(stubbed["bidder"]["map"])

    assert run_map(quiet, "nope", home=tmp_path) == 2


def test_map_is_wired_into_the_cli(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from winad.cli.main import app

    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    out = CliRunner().invoke(app, ["enrich", "map", "nope"])
    assert out.exit_code == 2 and "No source named 'nope'" in out.output
