"""Enrichment skeleton: config, reference store, file source, `winad enrich` (E1).

All values are invented. No test touches the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from winad.cli.main import app
from winad.enrich.cli import run_fetch
from winad.enrich.config import ConfigError, load_config
from winad.enrich.db import EnrichmentDB
from winad.enrich.reference import BaselineRow, Fact, Snapshot
from winad.enrich.sources.file import parse_baseline

pytestmark = pytest.mark.usefixtures("no_network")

CSV = """window_start,window_end,bidder,country,metric,value
2026-11-01,2026-11-07,alpha,GB,impressions,1000
2026-11-01,2026-11-07,alpha_s2s,GB,impressions,250
2026-11-01,2026-11-07,beta,GB,revenue,99
2026-11-01,2026-11-07,beta,GB,cpm,not-a-number
2026-11-01,,gamma,GB,requests,5
"""


def console() -> Console:
    return Console(width=200, no_color=True, record=True)


def write_config(home: Path, text: str) -> None:
    (home / "enrichment.yaml").write_text(text, encoding="utf-8")


def test_no_config_means_no_sources(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    assert cfg.path is None and cfg.sources == ()


def test_config_reads_sources_and_resolves_paths(tmp_path: Path, monkeypatch) -> None:
    write_config(
        tmp_path,
        "sources:\n  wrapper:\n    type: file\n    path: baselines/w.csv\n    key_env: FAKE_KEY\n",
    )
    monkeypatch.setenv("FAKE_KEY", "secret")
    (src,) = load_config(tmp_path).sources
    assert (src.name, src.type) == ("wrapper", "file")
    assert src.path("path") == tmp_path / "baselines" / "w.csv"
    assert src.api_key() == "secret"
    monkeypatch.delenv("FAKE_KEY")
    assert src.api_key() is None


@pytest.mark.parametrize(
    "text", ["sources: [1, 2]", "sources:\n  x: {path: a.csv}\n", "- not a mapping", "a: [b"]
)
def test_bad_config_is_an_error(tmp_path: Path, text: str) -> None:
    write_config(tmp_path, text)
    with pytest.raises(ConfigError):
        load_config(tmp_path)


def test_baseline_rows_reject_revenue_and_bad_rows_without_dropping_silently() -> None:
    rows, problems = parse_baseline(CSV.encode(), ".csv")
    assert [(r.bidder, r.metric, r.value) for r in rows] == [
        ("alpha", "impressions", 1000.0),
        ("alpha_s2s", "impressions", 250.0),
    ]
    assert len(problems) == 3
    assert "'revenue' is not used" in problems[0]
    assert "not a number" in problems[1]
    assert "missing window_end" in problems[2]


def test_baseline_json() -> None:
    data = [{"window_start": "a", "window_end": "b", "metric": "CPM", "value": "1.5"}]
    rows, problems = parse_baseline(json.dumps(data).encode(), ".json")
    assert rows == [BaselineRow("a", "b", "cpm", 1.5)] and problems == []
    assert parse_baseline(b'{"x": 1}', ".json") == ([], ["JSON baseline must be a list of objects"])


def test_db_round_trip(tmp_path: Path) -> None:
    db = EnrichmentDB(tmp_path / "e.db")
    snap = Snapshot(
        "s", "file", {"domain": "example.test"}, 100.0, raw=b"raw", notes=["n1"],
        rows=[BaselineRow("a", "b", "requests", 3.0, bidder="x")],
        facts=[Fact("example.test", "refresh", 30.5)],
    )  # fmt: skip
    db.add(snap)
    db.add(Snapshot("s", "file", {"domain": "other.test"}, 200.0))
    db.add(Snapshot("s", "file", {"domain": "example.test"}, 300.0, error="HTTP 500"))
    got = db.latest("s", domain="example.test")
    assert got is not None
    assert (got.raw, got.rows, got.facts, got.notes) == (snap.raw, snap.rows, snap.facts, ["n1"])
    assert db.latest("s", ok_only=False, domain="example.test").error == "HTTP 500"  # type: ignore[union-attr]
    assert db.latest("nope") is None
    db.close()


def test_enrich_without_config_is_a_no_op(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    out = CliRunner().invoke(app, ["enrich"])
    assert out.exit_code == 0, out.output
    assert "Nothing fetched" in out.output
    assert not (tmp_path / "enrichment.db").exists()


def test_enrich_file_source_saves_a_snapshot(tmp_path: Path) -> None:
    (tmp_path / "baselines").mkdir()
    (tmp_path / "baselines" / "w.csv").write_bytes(CSV.encode())
    write_config(
        tmp_path,
        "sources:\n  wrapper: {type: file, path: baselines/w.csv}\n  odd: {type: nope}\n",
    )
    con = console()
    assert run_fetch(con, home=tmp_path) == 0
    text = con.export_text()
    assert "wrapper: 2 baseline rows" in text and "finding:" in text
    assert "odd: unknown type 'nope'" in text
    db = EnrichmentDB(tmp_path / "enrichment.db")
    snap = db.latest("wrapper")
    assert snap is not None and len(snap.rows) == 2 and len(snap.notes) == 3
    assert snap.raw == CSV.encode()
    db.close()


def test_missing_file_is_skipped_quietly(tmp_path: Path) -> None:
    write_config(tmp_path, "sources:\n  wrapper: {type: file, path: gone.csv}\n")
    con = console()
    assert run_fetch(con, home=tmp_path) == 0
    assert "wrapper: skipped (file not found" in con.export_text()
