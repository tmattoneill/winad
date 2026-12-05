"""The filter language compiler (core/query.py): parsing, errors and SQL semantics."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from winad.core.query import compile_query, tokenize
from winad.storage.db import Store

ROWS = [
    # id, url, host, method, vendor, category, status, outcome, canceled, ms, type, adctx
    (1, "https://ib.adnxs.com/ut/v3/prebid", "ib.adnxs.com", "POST", "Xandr", "ssp", 200, "finished", 0, 120.0, "XHR", 1),
    (2, "https://api.rlcdn.com/api/identity/envelope?pid=1", "api.rlcdn.com", "GET", "LiveRamp", "identity", None, "failed", 0, 30.0, "Fetch", 1),
    (3, "https://medal.tv/api/feed", "medal.tv", "GET", None, None, 200, "finished", 0, 900.0, "Fetch", 0),
    (4, "https://pbs.example.com/openrtb2/auction", "pbs.example.com", "POST", "Prebid Server", "prebid_server", 204, "finished", 0, 1500.0, "Fetch", 1),
    (5, "https://ads.ttd.com/bid?x=100%", "ads.ttd.com", "GET", "The Trade Desk", "ssp", 404, "finished", 0, 50.0, "Image", 1),
    (6, "https://cdn.example.com/a_b.js", "cdn.example.com", "GET", None, None, 200, "failed", 1, None, "Script", 0),
]  # fmt: skip


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    path: Path = tmp_path_factory.mktemp("q") / "q.db"
    store = Store(path)
    sid = store.begin_session("test", None)
    run = store.begin_run(sid)
    for r in ROWS:
        store.db.execute(
            """INSERT INTO requests (id, run_id, request_id, seq, hop, kind, url, host, method,
               vendor, category, status, outcome, canceled, duration_ms, resource_type,
               ad_context) VALUES (?, ?, ?, 0, 0, 'http', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (r[0], run, f"r{r[0]}", *r[1:]),
        )
    store.db.execute(
        "INSERT INTO parsed (request_row, parser, version, data) VALUES (1, 'bid_request', 1, '{}')"
    )
    store.db.execute(
        "INSERT INTO parsed (request_row, parser, version, data) VALUES (4, 'bid_request', 1, '{}')"
    )
    return store.db


def resolve(name: str) -> list[str]:
    return {"ttd": ["The Trade Desk"], "liveramp": ["LiveRamp"]}.get(name.lower(), [])


def ids(db: sqlite3.Connection, q: str) -> list[int]:
    c = compile_query(q, resolve)
    assert not c.errors, c.errors
    return [
        r[0]
        for r in db.execute(f"SELECT q.id FROM requests q WHERE {c.where} ORDER BY q.id", c.params)
    ]


def test_empty_query_matches_everything(db: sqlite3.Connection) -> None:
    for q in ("", "   ", None):
        c = compile_query(q)
        assert c.where == "1=1" and c.params == [] and c.errors == []
    assert ids(db, "") == [1, 2, 3, 4, 5, 6]


def test_tokenize_keeps_quoted_text() -> None:
    assert tokenize('buyer:"Google DV360" foo') == ["buyer:Google DV360", "foo"]
    assert tokenize('"a b"  c') == ["a b", "c"]
    assert tokenize('host:"unbalanced') == ["host:unbalanced"]


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("rlcdn", [2]),  # host / url
        ("liveramp", [2]),  # vendor
        ("openrtb2", [4]),
        ('"trade desk"', [5]),
        ("-medal", [1, 2, 4, 5, 6]),
        ("vendor:xandr", [1]),
        ("bidder:ttd", [5]),  # code resolved to the vendor
        ("vendor:Prebid*", [4]),
        ("cat:ssp", [1, 5]),
        ("cat:ssp,prebid_server", [1, 4, 5]),
        ("cat:none", [3, 6]),
        ("-cat:ssp", [2, 3, 4, 6]),  # NULL categories survive the negation
        ("host:rlcdn", [2]),
        ("host:*.example.com", [4, 6]),
        ("host:example.com", [4, 6]),
        ("path:/openrtb2/auction", [4]),
        ("path:/api", [2, 3]),
        ("path:/api/*/envelope", [2]),
        ("path:api/feed", [3]),
        ("method:post", [1, 4]),
        ("method:GET,POST", [1, 2, 3, 4, 5, 6]),
        ("status:200", [1, 3, 6]),
        ("status:2xx", [1, 3, 4, 6]),
        ("status:4xx,204", [4, 5]),
        ("status:none", [2]),
        ("type:fetch", [2, 3, 4]),
        ("type:xhr,image", [1, 5]),
        ("ms>100", [1, 3, 4]),
        ("ms>=120", [1, 3, 4]),
        ("ms<50", [2]),
        ("ms<=50", [2, 5]),
        ("-ms>100", [2, 5, 6]),  # NULL duration survives
        ("is:failed", [2, 5]),  # 6 was cancelled by the page
        ("-is:failed", [1, 3, 4, 6]),
        ("is:adctx", [1, 2, 4, 5]),
        ("is:bid", [1, 4]),
        ("is:bid cat:ssp", [1]),
        ("is:adctx -cat:identity ms>100", [1, 4]),
        ("100%", [5]),  # LIKE wildcards in values are literal
        ("a_b", [6]),
    ],
)
def test_semantics(db: sqlite3.Connection, q: str, expected: list[int]) -> None:
    assert ids(db, q) == expected


def test_values_are_parameters_not_sql(db: sqlite3.Connection) -> None:
    evil = "x' OR 1=1 --"
    c = compile_query(f'host:"{evil}" "{evil}"')
    assert evil not in c.where
    assert any(evil in str(p) for p in c.params)
    assert (
        db.execute(f"SELECT COUNT(*) FROM requests q WHERE {c.where}", c.params).fetchone()[0] == 0
    )


@pytest.mark.parametrize(
    ("q", "reason"),
    [
        ("cpm>0.5", "unknown field 'cpm'"),
        ("size:300x250", "unknown field 'size'"),
        ("host>3", "host does not take >"),
        ("ms:5", "use ms>N or ms<N"),
        ("ms>fast", "ms needs a number"),
        ("status:abc", "status needs a code"),
        ("is:won", "is: takes failed, declined, adctx, bid"),
        ("cat:", "cat needs a value"),
    ],
)
def test_errors_are_reported_and_left_out(db: sqlite3.Connection, q: str, reason: str) -> None:
    c = compile_query(f"{q} cat:ssp")
    assert len(c.errors) == 1
    assert c.errors[0].term == q
    assert reason in c.errors[0].reason
    assert c.terms == ["cat:ssp"]
    rows = db.execute(f"SELECT q.id FROM requests q WHERE {c.where}", c.params).fetchall()
    assert sorted(r[0] for r in rows) == [1, 5]


def test_urls_are_free_text_not_fields(db: sqlite3.Connection) -> None:
    c = compile_query("https://ib.adnxs.com")
    assert not c.errors
    assert ids(db, "https://ib.adnxs.com") == [1]


def test_terms_and_errors_round_trip() -> None:
    c = compile_query("cat:ssp nope:1 -host:x")
    assert c.terms == ["cat:ssp", "-host:x"]
    assert [e.as_dict() for e in c.errors] == [{"term": "nope:1", "reason": "unknown field 'nope'"}]


def test_vendor_without_resolver_uses_contains(db: sqlite3.Connection) -> None:
    c = compile_query("vendor:trade")
    rows = db.execute(f"SELECT q.id FROM requests q WHERE {c.where}", c.params).fetchall()
    assert [r[0] for r in rows] == [5]


def test_api_query_reexports_the_core_compiler() -> None:
    from winad.api import query as legacy

    assert legacy.compile_query is compile_query
    assert legacy.tokenize is tokenize


def test_is_declined_and_failed_are_disjoint() -> None:
    from winad.core.query import compile_query

    failed = compile_query("is:failed")
    declined = compile_query("is:declined")
    assert not failed.errors and not declined.errors
    assert "451" in failed.where and "451" in declined.where
