"""CLI fixes from the 2026-12-05 code review (P3): `winad tail` skips no row, and user text
never reads as Rich markup."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from winad.capture.records import RequestRecord
from winad.cli import checks_view
from winad.cli import main as cli
from winad.cli.tail import poll, start_state
from winad.storage.db import Item, Store

runner = CliRunner()
WIDE = {"COLUMNS": "240"}  # Rich wraps cells at the terminal width, which would split the text


def _request(request_id: str, url: str, t: float) -> RequestRecord:
    r = RequestRecord(request_id=request_id, seq=0, hop=0, session_id="s")
    r.url, r.method, r.status, r.wall_time = url, "GET", 200, t
    return r


# -- tail ------------------------------------------------------------------------------------


class RacyDb:
    """A connection that has another writer commit a row just before its Nth statement, as a
    live capture does between two of the poll's queries."""

    def __init__(self, real: Any, at: int, hook: Any):
        self.real, self.at, self.hook, self.calls = real, at, hook, 0

    def execute(self, sql: str, params: Any = ()) -> Any:
        self.calls += 1
        if self.calls == self.at:
            self.hook()
        return self.real.execute(sql, params)


@pytest.mark.parametrize("at", [1, 2, 3, 4])
def test_tail_shows_a_row_committed_during_a_poll_exactly_once(tmp_path: Path, at: int) -> None:
    path = tmp_path / "winad.db"
    store = Store(path)
    session_id = store.begin_session("medal", None)
    run = store.begin_run(session_id)
    store.write_batch(
        [
            Item("request", run, _request(f"old{i}", f"https://x.example/old{i}", 1.0 + i))
            for i in range(3)
        ]
    )
    state = start_state(store)
    writer = Store(path)

    def commit_new_row() -> None:
        writer.write_batch([Item("request", run, _request("new", "https://x.example/new", 9.0))])

    store.db = RacyDb(store.db, at, commit_new_row)  # type: ignore[assignment]
    seen = poll(store, state, ads_only=False) + poll(store, state, ads_only=False)
    urls = [text for _, _, text, _ in seen if "x.example/new" in text]
    assert len(urls) == 1, f"row committed before statement {at} shown {len(urls)} times"
    writer.close()


def test_tail_moves_on_when_nothing_matches_the_filter(tmp_path: Path) -> None:
    """Rows the filter drops must not be fetched again on every poll."""
    store = Store(tmp_path / "winad.db")
    session_id = store.begin_session("medal", None)
    run = store.begin_run(session_id)
    state = start_state(store)
    store.write_batch([Item("request", run, _request("a", "https://x.example/a", 1.0))])
    assert poll(store, state) == []  # not an ad request
    assert state.last_request > 0
    first = state.last_request
    assert poll(store, state) == [] and state.last_request == first
    store.close()


# -- Rich markup -----------------------------------------------------------------------------


def _store_with(path: Path, label: str | None = None) -> int:
    store = Store(path)
    session_id = store.begin_session("medal", label)
    run = store.begin_run(session_id)
    record = _request("a", "https://x.example/a?x=[/y]", 1.0)
    record.vendor = "Odd [/x] vendor"
    store.write_batch([Item("request", run, record)])
    store.end_session(session_id, "done [/x]")
    store.close()
    return session_id


def test_a_label_with_brackets_does_not_crash_sessions(tmp_path: Path) -> None:
    path = tmp_path / "winad.db"
    _store_with(path, "oops [/x]")
    result = runner.invoke(cli.app, ["sessions", "--db", str(path)], env=WIDE)
    assert result.exit_code == 0, result.output
    assert "oops [/x]" in result.output
    assert "done [/x]" in result.output  # the end reason is user-visible text as well


def test_vendor_with_brackets_does_not_crash_requests(tmp_path: Path) -> None:
    path = tmp_path / "winad.db"
    _store_with(path)
    result = runner.invoke(cli.app, ["requests", "--db", str(path)], env=WIDE)
    assert result.exit_code == 0, result.output
    assert "Odd [/x] vendor" in result.output


def _render(function: Any, *args: Any) -> str:
    console = Console(file=io.StringIO(), width=240, highlight=False)
    function(console, *args)
    return console.file.getvalue()  # type: ignore[attr-defined]


def test_check_tables_print_vendor_names_with_brackets() -> None:
    row = {
        "vendor": "Odd [/x] SSP", "category": "ssp [/c]", "bid_requests": 3, "bids": 1,
        "no_bids": 0, "hook_bids": 0, "hook_won": 0, "pbs_called": 0, "pbs_bids": 0,
        "bought_via_others": 0, "failed": 0, "median_ms": 12,
    }  # fmt: skip
    overview = {
        "session_id": 1,
        "totals": {
            "requests": 1, "ad_requests": 1, "ad_context_requests": 0, "bid_requests": 3,
            "bids": 1, "gam_requests": 0, "auctions": 0, "prebid_versions": [],
        },
        "vendors": [row],
        "other_vendors": [{"vendor": "Other [/o]", "category": "ssp [/c]", "requests": 2, "failed": 0}],
        "flags": [],
    }  # fmt: skip
    text = _render(checks_view.render_overview, overview)
    assert "Odd [/x] SSP" in text and "Other [/o]" in text and "ssp [/c]" in text
    ids = {
        "overall": {"id5": 10},
        "providers": {"id5": "ID5 [/p]"},
        "bidders": [{"vendor": "Bidder [/b]", "requests": 4, "sources": {"id5": 5}}],
    }
    text = _render(checks_view.render_ids, ids)
    assert "ID5 [/p]" in text and "Bidder [/b]" in text
    video = {
        "steps": [{"step": "vast [/s]", "count": 1, "detail": "got [/d]"}],
        "break": None,
    }
    text = _render(checks_view.render_video, video)
    assert "vast [/s]" in text and "got [/d]" in text
