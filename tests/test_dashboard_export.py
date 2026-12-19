"""Auction detection and failure counts used by tools/dashboard_export.py."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from dashboard_export import export, find_auctions  # noqa: E402

from winad.core.outcome import FAILED_SQL  # noqa: E402
from winad.storage.db import Store  # noqa: E402


def req(t, vendor, category, *, method="POST", rtype="Fetch", url="https://x.test/bid", target="A"):
    return {
        "wall_time": t,
        "vendor": vendor,
        "category": category,
        "method": method,
        "resource_type": rtype,
        "url": url,
        "outcome": "finished",
        "cdp_session_id": target,
    }


GAM = "https://securepubads.g.doubleclick.net/gampad/ads?iu=x"


def test_bursts_become_auctions_with_refresh_and_page_load():
    rows = [
        req(8.6, "InMobi", "ssp", method="GET", rtype="XHR"),  # before the burst: not a bid
        req(9.3, "Prebid Server", "prebid_server"),
        req(9.5, "Kueez", "ssp"),
        req(9.5, "Kueez", "ssp"),
        req(9.6, "Magnite", "ssp", method="GET"),  # GET bid inside the burst counts
        req(10.3, "Google Ad Manager", "ad_server", method="GET", url=GAM),
        req(11.5, "Magnite", "ssp", method="GET"),  # within the tail
        req(13.8, "Sparteo", "ssp", method="GET", rtype="Image"),  # sync pixel
        req(34.7, "Prebid Server", "prebid_server"),
        req(35.0, "Kueez", "ssp"),
        req(35.5, "Google Ad Manager", "ad_server", method="GET", url=GAM),
        req(40.8, "Google Ad Manager", "ad_server", method="GET", url=GAM, target="B"),
        req(41.8, "Kueez", "ssp", target="B"),
    ]
    auctions = find_auctions(rows)
    assert [a["trigger"] for a in auctions] == ["page_load", "refresh", "page_load"]
    assert [a["start"] for a in auctions] == [9.3, 34.7, 40.8]
    assert auctions[0]["bids"] == {
        "Prebid Server": {"n": 1, "failed": 0},
        "Kueez": {"n": 2, "failed": 0},
        "Magnite": {"n": 2, "failed": 0},
    }
    assert [a["gam_calls"] for a in auctions] == [1, 1, 1]
    assert auctions[2]["target"] == "B"


def test_no_bid_traffic_means_no_auctions():
    rows = [req(1.0, "Criteo", "ssp", method="GET"), req(2.0, None, None, method="GET")]
    assert find_auctions(rows) == []


# -- "failed" means core/outcome.py's definition ------------------------------------------------


def test_find_auctions_counts_failures_by_the_shared_rule():
    """A cancelled request is not a failure (Medal reloads its ad page often); a 5xx answer,
    a blocked or a network failure is; a 451 is an answer; an open request is not."""

    def bid(t, **fields):
        return {**req(t, "Kueez", "ssp"), **fields}

    rows = [
        bid(1.0),  # ok
        bid(1.1, outcome="failed", canceled=1, status=None),  # cancelled by the page
        bid(1.2, outcome="finished", status=503),  # HTTP error
        bid(1.3, outcome="failed", canceled=0, status=None),  # network failure
        bid(1.4, outcome="finished", status=451),  # declined for legal reasons
        bid(1.5, outcome="incomplete", status=None),  # still open when the capture ended
        bid(1.6, outcome="failed", canceled=1, status=500),  # 5xx arrived before the abort
    ]
    (auction,) = find_auctions(rows)
    assert auction["bids"] == {"Kueez": {"n": 7, "failed": 3}}


def test_export_failed_counts_agree_with_the_shared_rule(tmp_path):
    store = Store(tmp_path / "winad.db")
    session = store.begin_session("test", "failed-definition")
    run = store.begin_run(session, started_at=1000.0)
    cases = [  # (outcome, status, canceled)
        ("finished", 200, 0),
        ("failed", None, 1),  # cancelled by the page: not failed
        ("finished", 503, 0),  # HTTP error: failed
        ("failed", None, 0),  # no answer: failed
        ("finished", 451, 0),  # declined: not failed
        ("incomplete", None, 0),  # open at the end: not failed
    ]
    for n, (outcome, status, canceled) in enumerate(cases):
        store.db.execute(
            """INSERT INTO requests (run_id, request_id, seq, hop, kind, cdp_session_id, method,
               url, host, resource_type, vendor, category, wall_time, duration_ms, status,
               outcome, canceled)
               VALUES (?, ?, 0, 0, 'http', 'T', 'POST', 'https://bid.example/x', 'bid.example',
                       'Fetch', 'Kueez', 'ssp', ?, 50, ?, ?, ?)""",
            (run, f"r{n}", 1001.0 + n * 0.1, status, outcome, canceled),
        )
    expected = store.db.execute(
        f"SELECT COUNT(*) FROM requests q WHERE {FAILED_SQL} AND q.run_id = ?", (run,)
    ).fetchone()[0]
    store.close()
    assert expected == 2

    out = tmp_path / "dashboard"
    export(tmp_path / "winad.db", out, None)

    def column(name: str, header: str) -> list[str]:
        with (out / name).open(encoding="utf-8", newline="") as fh:
            return [row[header] for row in csv.DictReader(fh)]

    assert column("runs.csv", "failed") == ["2"]
    assert column("sessions.csv", "failed") == ["2"]
    assert column("vendors.csv", "failed") == ["2"]
    assert column("hosts.csv", "failed") == ["2"]
    assert column("auctions.csv", "bid_failed") == ["2"]


# -- the store is opened by a properly quoted, read-only URI -----------------------------------


def make_store(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    store = Store(path)
    store.begin_session("test", "uri")
    store.close()


def test_a_hash_or_question_mark_in_the_path_still_opens_that_store(tmp_path):
    # Windows forbids literal question marks. Keep the URI fragment delimiter everywhere.
    folder = tmp_path / ("run #1 what%3F" if sys.platform == "win32" else "run #1 what?")
    make_store(folder / "winad.db")
    export(folder / "winad.db", tmp_path / "out", None)
    assert (tmp_path / "out" / "sessions.csv").is_file()
    # An unquoted `#` cuts the URI at "run ", dropping `mode=ro` and creating a stray file there.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out", folder.name]


def test_a_missing_store_is_an_error_and_is_not_created(tmp_path):
    missing = tmp_path / "gone" / "winad.db"
    with pytest.raises(SystemExit, match="No store at"):
        export(missing, tmp_path / "out", None)
    assert not missing.exists() and not missing.parent.exists()
    assert not (tmp_path / "out").exists()


def test_the_store_is_opened_read_only(tmp_path):
    make_store(tmp_path / "winad.db")
    before = (tmp_path / "winad.db").read_bytes()
    export(tmp_path / "winad.db", tmp_path / "out", None)
    assert (tmp_path / "winad.db").read_bytes() == before
