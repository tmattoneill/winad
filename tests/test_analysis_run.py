"""The analysis runner's write path: a session's parsed rows are swapped in one transaction,
the run is stamped in `sessions.stats`, and bodies are read one request at a time."""

import json
import sqlite3
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from winad.analysis import bids, gam, vast
from winad.analysis.run import analyse_session
from winad.capture.records import BodyRecord, RequestRecord
from winad.storage.db import Item, Store

KUEEZ_URL = "https://exchange.kueezrtb.com/prebid/multi/1"
KUEEZ_REQUEST = {"bidId": "bid-123456", "sizes": ["300x250"]}
KUEEZ_BID = {"results": [{"cpm": 0.3, "width": 300, "height": 250}]}


def rec(rid: str, *, response: str | None = None, mime: str = "application/json") -> RequestRecord:
    r = RequestRecord(
        request_id=rid, seq=0, hop=0, session_id="S1", url=KUEEZ_URL, method="POST", status=200,
        outcome="finished", wall_time=time.time(), start_ts=1.0, end_ts=1.1, mime_type=mime,
    )  # fmt: skip
    r.post_data = json.dumps(KUEEZ_REQUEST)
    r.has_post_data = True
    r.bodies.append(BodyRecord("request", None, len(r.post_data), "h", r.post_data.encode()))
    if response is not None:
        r.bodies.append(BodyRecord("response", mime, len(response), "h", response.encode()))
    return r


@pytest.fixture
def analysed(tmp_path: Path) -> Iterator[tuple[Store, int]]:
    """A session with two bid exchanges, analysed once, then ended with writer stats."""
    store = Store(tmp_path / "w.db")
    sid = store.begin_session("medal", "test")
    run = store.begin_run(sid)
    records = [rec("a", response=json.dumps(KUEEZ_BID)), rec("b", response="")]
    store.write_batch([Item("request", run, r) for r in records])
    store.end_session(sid, "test", {"runs": 1, "writer": {"dropped": 0}})
    analyse_session(store, sid)
    yield store, sid
    store.close()


def session_stats(store: Store, sid: int) -> dict[str, Any]:
    row = store.db.execute("SELECT stats FROM sessions WHERE id = ?", (sid,)).fetchone()
    return json.loads(row["stats"])


# -- one transaction -----------------------------------------------------------------------


def test_replacing_a_sessions_parsed_rows_is_all_or_nothing(analysed: tuple[Store, int]) -> None:
    store, sid = analysed
    before = [(p["request_row"], p["parser"], p["data"]) for p in store.parsed(sid)]
    stats_before = session_stats(store, sid)
    assert before
    row = before[0][0]
    with pytest.raises(TypeError):  # the second row cannot be written as JSON
        store.replace_session_parsed(
            sid, [(row, "bid_request", 1, {"ok": 1}), (row, "bid_response", 1, object())],
            {"analysed_at": 1.0},
        )  # fmt: skip
    assert not store.db.in_transaction
    assert [(p["request_row"], p["parser"], p["data"]) for p in store.parsed(sid)] == before
    assert session_stats(store, sid) == stats_before


def test_replace_session_parsed_leaves_other_sessions_alone(analysed: tuple[Store, int]) -> None:
    store, sid = analysed
    other = store.begin_session("medal", "other")
    other_run = store.begin_run(other)
    store.write_batch([Item("request", other_run, rec("z", response=json.dumps(KUEEZ_BID)))])
    analyse_session(store, other)
    other_rows = [(p["request_row"], p["parser"]) for p in store.parsed(other)]
    assert other_rows
    assert store.replace_session_parsed(sid, []) == 0
    assert store.parsed(sid) == []
    assert [(p["request_row"], p["parser"]) for p in store.parsed(other)] == other_rows


class _ReaderProbe:
    """Wraps a store's connection; on the first write to `parsed`, reads the session's parsed
    rows from a second connection, as a UI request would at that moment."""

    def __init__(self, real: sqlite3.Connection, path: Path, session_id: int) -> None:
        self._real = real
        self._path = path
        self._session_id = session_id
        self.seen: int | None = None

    def execute(self, sql: str, *args: Any) -> Any:
        if self.seen is None and sql.lstrip().upper().startswith("INSERT OR REPLACE INTO PARSED"):
            reader = sqlite3.connect(self._path)
            try:
                self.seen = reader.execute(
                    "SELECT COUNT(*) FROM parsed WHERE request_row IN (SELECT q.id FROM requests q"
                    " JOIN runs r ON r.id = q.run_id WHERE r.session_id = ?)",
                    (self._session_id,),
                ).fetchone()[0]
            finally:
                reader.close()
        return self._real.execute(sql, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def test_a_reader_never_sees_the_session_without_parsed_rows(
    analysed: tuple[Store, int],
) -> None:
    store, sid = analysed
    rows_before = len(store.parsed(sid))
    assert rows_before
    probe = _ReaderProbe(store.db, store.path, sid)
    store.db = probe  # type: ignore[assignment]
    try:
        analyse_session(store, sid)
    finally:
        store.db = probe._real
    assert probe.seen == rows_before  # the old rows, still committed, while the new ones go in
    assert len(store.parsed(sid)) == rows_before


# -- the analysis stamp ---------------------------------------------------------------------


def test_analyse_records_when_it_ran_and_with_which_parsers(analysed: tuple[Store, int]) -> None:
    store, sid = analysed
    stats = session_stats(store, sid)
    assert stats["runs"] == 1 and stats["writer"] == {"dropped": 0}  # merged, not replaced
    assert time.time() - stats["analysed_at"] < 60
    assert stats["parser_versions"] == {
        "bids": bids.VERSION,
        "gam": gam.VERSION,
        "vast": vast.VERSION,
    }
    first = stats["analysed_at"]
    analyse_session(store, sid)
    again = session_stats(store, sid)
    assert again["analysed_at"] >= first and again["runs"] == 1


def test_analyse_stamps_a_session_that_has_no_stats_yet(tmp_path: Path) -> None:
    store = Store(tmp_path / "w.db")
    sid = store.begin_session("medal", "live")  # not ended: stats is NULL
    run = store.begin_run(sid)
    store.write_batch([Item("request", run, rec("a", response=json.dumps(KUEEZ_BID)))])
    assert store.db.execute("SELECT stats FROM sessions").fetchone()["stats"] is None
    analyse_session(store, sid)
    assert set(session_stats(store, sid)) == {"analysed_at", "parser_versions"}
    store.close()


def test_analyse_stamps_only_the_session_it_analysed(analysed: tuple[Store, int]) -> None:
    store, sid = analysed
    other = store.begin_session("medal", "other")
    analyse_session(store, sid)
    assert (
        store.db.execute("SELECT stats FROM sessions WHERE id = ?", (other,)).fetchone()[0] is None
    )


# -- bodies are read one request at a time --------------------------------------------------


def test_analysis_does_not_hold_every_body_in_memory(tmp_path: Path) -> None:
    store = Store(tmp_path / "w.db")
    sid = store.begin_session("medal", "big")
    run = store.begin_run(sid)
    n, body_bytes = 120, 150_000
    # Not JSON, so the parser keeps nothing of it: whatever is still held is the join's doing.
    junk = "x" * body_bytes
    store.write_batch([Item("request", run, rec(f"r{i}", response=junk)) for i in range(n)])
    tracemalloc.start()
    try:
        counts = analyse_session(store, sid)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert counts["bid_request"] == n and counts["bid_unparsed"] == n
    # Holding every body would take n * body_bytes (18 MB); one at a time takes a few hundred KB.
    assert peak < n * body_bytes / 4
    store.close()
