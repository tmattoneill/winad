"""The local rules overlay (rules.local.yaml) over the packaged rules."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from winad.core.classifier import Classifier
from winad.core.rules_overlay import (
    OVERRIDE,
    PACKAGED,
    OverlayError,
    base_mode,
    load_base,
    merge_rules,
    normalise_overlay,
)

BASE = {
    "ignore_hosts": ["medal.tv"],
    "bidder_codes": {"ttd": "The Trade Desk", "IX": "Index Exchange", "old": "Old Co"},
    "buyers": [
        {"buyer": "Google DV360", "hosts": ["googlesyndication.com"]},
        {"buyer": "Amazon DSP", "hosts": ["amazon-adsystem.com"]},
    ],
    "rules": [
        {
            "vendor": "Index Exchange",
            "category": "ssp",
            "match": {"host_suffix": "casalemedia.com"},
        },
        {"vendor": "Old Co", "category": "ssp", "match": {"host_suffix": "old.example"}},
    ],
}


def test_empty_overlay_changes_nothing() -> None:
    merged = merge_rules(BASE, {})
    assert merged["rules"] == BASE["rules"]
    assert merged["ignore_hosts"] == ["medal.tv"]
    assert merged["bidder_codes"] == {
        "ttd": "The Trade Desk",
        "ix": "Index Exchange",
        "old": "Old Co",
    }
    assert [b["buyer"] for b in merged["buyers"]] == ["Google DV360", "Amazon DSP"]


def test_bidder_codes_update_and_null_deletes() -> None:
    merged = merge_rules(
        BASE, {"bidder_codes": {"rise": "Rise", "TTD": "TTD Inc", "old": None, "nope": None}}
    )
    assert merged["bidder_codes"] == {"ttd": "TTD Inc", "ix": "Index Exchange", "rise": "Rise"}


def test_ignore_hosts_union_without_duplicates() -> None:
    merged = merge_rules(BASE, {"ignore_hosts": ["Example.com", "medal.tv"]})
    assert merged["ignore_hosts"] == ["medal.tv", "example.com"]


def test_buyers_replaced_by_name_added_and_removed() -> None:
    merged = merge_rules(
        BASE,
        {
            "buyers": [
                {"buyer": "Amazon DSP", "hosts": ["AAX.amazon-adsystem.com"]},
                {"buyer": "Google DV360", "hosts": []},
                {"buyer": "Acme DSP", "hosts": ["acme.example"]},
            ]
        },
    )
    assert merged["buyers"] == [
        {"buyer": "Amazon DSP", "hosts": ["aax.amazon-adsystem.com"]},
        {"buyer": "Acme DSP", "hosts": ["acme.example"]},
    ]


def test_local_rules_come_first_and_disable_drops_packaged_rules() -> None:
    local = {"vendor": "Acme", "category": "ssp", "match": {"host_suffix": "casalemedia.com"}}
    merged = merge_rules(BASE, {"rules": [local], "disable": ["Old Co"]})
    assert [r["vendor"] for r in merged["rules"]] == ["Acme", "Index Exchange"]
    c = Classifier.from_dict(merged)
    m = c.classify("https://htlb.casalemedia.com/cygnus")
    assert m is not None and m.vendor == "Acme"  # first match wins
    assert c.classify("https://x.old.example/") is None


def test_disable_does_not_drop_local_rules() -> None:
    local = {"vendor": "Old Co", "category": "ssp", "match": {"host_suffix": "new.example"}}
    merged = merge_rules(BASE, {"rules": [local], "disable": ["Old Co"]})
    assert [r["vendor"] for r in merged["rules"]] == ["Old Co", "Index Exchange"]


def test_merge_does_not_mutate_inputs() -> None:
    before = copy.deepcopy(BASE)
    overlay = {"bidder_codes": {"ttd": None}, "rules": [BASE["rules"][0]], "disable": ["Old Co"]}
    overlay_before = copy.deepcopy(overlay)
    merge_rules(BASE, overlay)
    assert before == BASE
    assert overlay == overlay_before


@pytest.mark.parametrize(
    ("overlay", "message"),
    [
        ([], "mapping at the top level"),
        ({"bogus": 1}, "unknown sections"),
        ({"bidder_codes": ["ix"]}, "bidder_codes"),
        ({"buyers": [{"hosts": ["a.com"]}]}, "buyer"),
        ({"buyers": [{"buyer": "A"}, {"buyer": "A"}]}, "twice"),
        ({"ignore_hosts": [""]}, "empty"),
        ({"rules": ["x"]}, "list of rules"),
    ],
)
def test_bad_overlays_are_rejected(overlay: object, message: str) -> None:
    with pytest.raises(OverlayError, match=message):
        normalise_overlay(overlay)


@pytest.mark.parametrize(
    "bad",
    [
        {"category": "ssp", "match": {"host_suffix": "a.com"}},
        {"vendor": "A", "category": "ssp", "match": {}},
        {"vendor": "A", "category": "ssp", "match": {"path_regex": "("}},
        {"vendor": "A", "category": "ssp", "match": {"host_glob": "a"}},
    ],
)
def test_bad_rule_bodies_fail_validation(bad: dict) -> None:
    with pytest.raises(ValueError):
        Classifier.validated(merge_rules(BASE, {"rules": [bad]}))


def test_load_default_applies_the_overlay(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    assert base_mode() == PACKAGED
    assert Classifier.load_default().vendor_for_code("zzcode") is None
    (tmp_path / "rules.local.yaml").write_text(
        "bidder_codes: {zzcode: Zed Media}\n"
        "rules:\n  - {vendor: Zed Media, category: ssp, match: {host_suffix: zed.example}}\n",
        encoding="utf-8",
    )
    c = Classifier.load_default()
    assert c.vendor_for_code("zzcode") == "Zed Media"
    assert c.classify("https://a.zed.example/bid") is not None
    assert c.rules[0].vendor == "Zed Media"
    assert c.vendor_for_code("ttd") == "The Trade Desk"  # packaged codes still there


def test_full_override_is_the_base_and_the_overlay_applies_on_top(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    (tmp_path / "rules.yaml").write_text(
        "bidder_codes: {abc: ABC}\n"
        "rules:\n  - {vendor: ABC, category: ssp, match: {host_suffix: abc.example}}\n",
        encoding="utf-8",
    )
    (tmp_path / "rules.local.yaml").write_text("bidder_codes: {def: DEF}\n", encoding="utf-8")
    assert base_mode() == OVERRIDE
    assert load_base()["bidder_codes"] == {"abc": "ABC"}
    c = Classifier.load_default()
    assert c.vendor_for_code("abc") == "ABC" and c.vendor_for_code("def") == "DEF"
    assert c.vendor_for_code("ttd") is None  # packaged rules replaced
