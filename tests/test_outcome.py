"""One definition of a failed request (winad.core.outcome), in Python and in SQL."""

from __future__ import annotations

import sqlite3

import pytest

from winad.core import outcome

CASES = [
    # outcome, status, canceled, cors_error, error_text -> kind
    (("finished", 200, 0, None, None), "ok"),
    (("finished", 204, 0, None, None), "ok"),
    (("failed", None, 1, None, "net::ERR_ABORTED"), "canceled"),
    (("failed", 404, 1, None, "net::ERR_ABORTED"), "http"),  # the 404 came before the abort
    (("finished", 451, 0, None, None), "declined"),
    (("failed", 451, 0, '{"corsError": "x"}', None), "declined"),  # refusal, body withheld
    (("failed", 401, 0, '{"corsError": "x"}', None), "blocked"),
    (("failed", 200, 0, None, "net::ERR_BLOCKED_BY_ORB"), "blocked"),
    (("finished", 401, 0, None, None), "http"),
    (("finished", 502, 0, None, None), "http"),
    (("failed", None, 0, None, "net::ERR_NAME_NOT_RESOLVED"), "network"),
]


@pytest.mark.parametrize(("args", "expected"), CASES)
def test_kind(args: tuple, expected: str) -> None:
    assert outcome.kind(*args) == expected
    assert outcome.is_failed(args[0], args[1], args[2]) == (expected in outcome.FAILED_KINDS)


def test_sql_matches_python() -> None:
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE requests (id INTEGER, outcome TEXT, status INTEGER, canceled INTEGER,"
        " cors_error TEXT, error_text TEXT)"
    )
    db.executemany(
        "INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?)",
        [(i, *a) for i, (a, _) in enumerate(CASES)],
    )
    failed = {r[0] for r in db.execute(f"SELECT id FROM requests q WHERE {outcome.FAILED_SQL}")}
    declined = {r[0] for r in db.execute(f"SELECT id FROM requests q WHERE {outcome.DECLINED_SQL}")}
    assert failed == {i for i, (_, k) in enumerate(CASES) if k in outcome.FAILED_KINDS}
    assert declined == {i for i, (_, k) in enumerate(CASES) if k == "declined"}


def test_row_helpers_take_dicts_and_rows() -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT 'finished' AS outcome, 451 AS status, 0 AS canceled").fetchone()
    assert outcome.row_kind(row) == "declined" and not outcome.row_failed(row)
    assert outcome.row_failed({"outcome": "failed", "status": None, "canceled": 0})
