"""Enrichment source options keep their types: a string never stands in for a list or a flag.

The Admin form once saved every option as a string, so `enabled: 'false'` read as enabled and
`domains: 'a.com,b.com'` was walked one character at a time. All values are invented and no
test touches the network.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from rich.console import Console

from winad.core.classifier import Classifier
from winad.enrich.cli import _ads_txt_comparisons, effective_sources, run_fetch
from winad.enrich.config import (
    load_config,
    option_enabled,
    option_list,
    parse_bool,
    parse_list,
    parse_number,
)
from winad.enrich.http import Response
from winad.enrich.session import SessionView

pytestmark = pytest.mark.usefixtures("no_network")

DOMAINS_AS_TEXT = "sources:\n  ads_txt:\n    type: ads_txt\n    domains: 'a.example, b.example'\n"


def console() -> Console:
    return Console(width=200, no_color=True, record=True)


def write_config(home: Path, text: str) -> None:
    (home / "enrichment.yaml").write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, []),
        ("", []),
        ("a.example", ["a.example"]),
        ("a.example, b.example", ["a.example", "b.example"]),
        ("a.example b.example\nc.example", ["a.example", "b.example", "c.example"]),
        (["a.example", " b.example "], ["a.example", "b.example"]),
        ([], []),
        (5, []),
        ({"a": 1}, []),
    ],
)
def test_option_list_is_always_a_list_of_whole_values(value: object, expected: list[str]) -> None:
    assert option_list(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, True),
        (True, True),
        (False, False),
        ("false", False),
        ("False", False),
        (" no ", False),
        ("off", False),
        ("true", True),
        ("yes", True),
        ("anything else", True),
    ],
)
def test_option_enabled_reads_the_usual_spellings(value: object, expected: bool) -> None:
    assert option_enabled(value) is expected


def test_a_source_switched_off_with_a_string_is_off(tmp_path: Path) -> None:
    write_config(
        tmp_path,
        "sources:\n"
        "  quoted: {type: file, enabled: 'false'}\n"
        "  plain: {type: file, enabled: false}\n"
        "  active: {type: file, enabled: 'true'}\n",
    )
    cfg = load_config(tmp_path)
    assert [s.name for s in effective_sources(cfg)] == ["active", "ads_txt"]
    everything = effective_sources(cfg, include_disabled=True)
    assert [s.name for s in everything] == ["quoted", "plain", "active", "ads_txt"]


def test_sources_get_typed_options(tmp_path: Path) -> None:
    write_config(
        tmp_path,
        "sources:\n  ads_txt:\n    type: ads_txt\n    domains: 'a.example, b.example'\n"
        "    app_domains: c.example\n    ttl_hours: '12'\n    enabled: 'true'\n",
    )
    (src,) = effective_sources(load_config(tmp_path))
    assert src.options["domains"] == ["a.example", "b.example"]
    assert src.options["app_domains"] == ["c.example"]
    assert src.options["ttl_hours"] == 12
    assert src.options["enabled"] is True


def test_a_comma_string_of_domains_fetches_each_domain_once(tmp_path: Path) -> None:
    write_config(tmp_path, DOMAINS_AS_TEXT)
    calls: list[str] = []

    def fetcher(url: str, headers: dict[str, str]) -> Response:
        calls.append(url)
        return Response(url, url, 404, b"", "HTTP 404")

    assert run_fetch(console(), home=tmp_path, fetcher=fetcher) == 0
    assert calls == ["https://a.example/ads.txt", "https://b.example/ads.txt"]


def test_compare_looks_up_whole_domains_not_characters(tmp_path: Path) -> None:
    write_config(tmp_path, DOMAINS_AS_TEXT)
    cfg = load_config(tmp_path)
    (src,) = cfg.sources  # the raw source, as a caller that skipped effective_sources has it
    assert src.options["domains"] == "a.example, b.example"
    out = console()
    view = SessionView(id=1, profile="medal")
    assert _ads_txt_comparisons(out, cfg, replace(src), view, Classifier.load_default()) is not None
    text = out.export_text()
    assert "No ads.txt snapshot for a.example." in text
    assert "No ads.txt snapshot for b.example." in text
    assert text.count("No ads.txt snapshot for") == 2  # not one line per letter


def test_option_helpers_live_in_config_and_cli_does_not_re_export_them() -> None:
    from winad.enrich import cli, config

    for name in ("parse_bool", "parse_number", "parse_list", "option_enabled", "option_list"):
        assert getattr(config, name).__module__ == "winad.enrich.config"
    for name in ("FLAG_OPTIONS", "NUMBER_OPTIONS", "LIST_OPTIONS", "TEXT_OPTIONS"):
        assert hasattr(config, name) and not hasattr(cli, name)
    assert not any(hasattr(cli, n) for n in ("parse_bool", "parse_number", "parse_list"))


def test_parsers_reject_what_the_sources_could_not_read() -> None:
    assert parse_bool("maybe") is None and parse_bool(2) is None
    assert parse_number("-1") is None and parse_number("nan") is None
    assert parse_number(True) is None
    assert parse_number("12") == 12 and parse_number("1.5") == 1.5
    assert parse_list(5) is None and parse_list([1]) is None
