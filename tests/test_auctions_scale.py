"""Auction stitching on synthetic sessions: its output stays put, and it scales with the session.

`tests/auction_scale.py` builds the sessions. The pinned output in
`tests/fixtures/auctions-synthetic.expected.json.gz` came from the stitcher before its scans
became windowed lookups (code review 2026-12-05, finding 14), so a match shows the faster code
joins every row the slower code did. When the stitcher's output changes on purpose, rewrite it:

    uv run python tests/test_auctions_scale.py --write
"""

from __future__ import annotations

import gzip
import json
import random
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from auction_scale import build_session

from winad.analysis import auctions as auctions_module
from winad.analysis.auctions import stitch_session
from winad.core.classifier import Classifier

EXPECTED = Path(__file__).parent / "fixtures" / "auctions-synthetic.expected.json.gz"
PINNED = {"auctions": 40, "targets": 2, "inferred_bursts": 4}
BIG_AUCTIONS = 1600  # the size of the session that took 14.4 s
# About 1 s with window lookups and 10 s with the old scans on an M4; the bound leaves room for
# a slower machine without letting the scans through.
BIG_LIMIT_S = 4.0


def _stitch(db: Path, session: int) -> list[dict[str, Any]]:
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return stitch_session(con, session, Classifier.load_default())
    finally:
        con.close()


def _plain(value: Any) -> Any:
    """What the output looks like after a trip through JSON (tuples become lists)."""
    return json.loads(json.dumps(value, sort_keys=True))


def _first_difference(got: Any, want: Any, path: str = "$") -> str | None:
    """Where two JSON values first differ, for a failure message a person can read."""
    if type(got) is not type(want):
        return f"{path}: {got!r} != {want!r}"
    if isinstance(got, dict):
        for key in sorted(set(got) | set(want)):
            if key not in got or key not in want:
                return f"{path}.{key}: present in only one"
            found = _first_difference(got[key], want[key], f"{path}.{key}")
            if found:
                return found
    elif isinstance(got, list):
        if len(got) != len(want):
            return f"{path}: {len(got)} items != {len(want)}"
        for n, (a, b) in enumerate(zip(got, want, strict=True)):
            found = _first_difference(a, b, f"{path}[{n}]")
            if found:
                return found
    elif got != want:
        return f"{path}: {got!r} != {want!r}"
    return None


def write_expected() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "winad.db"
        session = build_session(db, PINNED["auctions"], targets=PINNED["targets"],
                                inferred_bursts=PINNED["inferred_bursts"])  # fmt: skip
        text = json.dumps(_stitch(db, session), sort_keys=True, separators=(",", ":"))
    EXPECTED.write_bytes(gzip.compress(text.encode(), 9, mtime=0))
    print(f"wrote {EXPECTED} ({EXPECTED.stat().st_size:,d} bytes)")


def _pinned_session(tmp_path: Path) -> tuple[Path, int]:
    db = tmp_path / "winad.db"
    session = build_session(db, PINNED["auctions"], targets=PINNED["targets"],
                            inferred_bursts=PINNED["inferred_bursts"])  # fmt: skip
    return db, session


def test_stitched_output_matches_the_pinned_session(tmp_path: Path) -> None:
    db, session = _pinned_session(tmp_path)
    got = _plain(_stitch(db, session))
    want = json.loads(gzip.decompress(EXPECTED.read_bytes()))
    assert _first_difference(got, want) is None


def test_the_pinned_session_reaches_every_join(tmp_path: Path) -> None:
    """The pinned output is only worth something while it holds each way a row can join."""
    db, session = _pinned_session(tmp_path)
    auctions = _stitch(db, session)
    hook = [a for a in auctions if a["confidence"] == "hook"]
    assert len(hook) == PINNED["auctions"]
    assert len(auctions) - len(hook) == PINNED["inferred_bursts"]
    assert {b["join"] for a in hook for b in a["bidders"]} == {"bid_id", "tid", "vendor+time", None}
    assert {u["gam"]["join"] for a in hook for u in a["ad_units"] if u["gam"]} == {
        "hb_adid",
        "unit+time",
    }
    assert {c["join"] for a in hook for c in a["pbs"]} == {"tid", "time"}
    assert {a["summary"]["result"] for a in hook} >= {"viewable", "rendered", "empty"}
    refs = [r for a in hook for b in a["bidders"] for r in b["requests"]]
    assert any(r["failed"] for r in refs) and not all(r["failed"] for r in refs)


def test_stitching_does_not_depend_on_the_order_rows_are_read(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """`_load` sorts by time, and the lookups bisect on that order. The index sorts again, so
    a loader that returned requests in any other order would give the same auctions."""
    db, session = _pinned_session(tmp_path)
    want = _plain(_stitch(db, session))
    real_load = auctions_module._load

    def shuffled(con: sqlite3.Connection, session_id: int) -> dict[str, Any]:
        data = real_load(con, session_id)
        random.Random(11).shuffle(data["requests"])
        return data

    monkeypatch.setattr(auctions_module, "_load", shuffled)
    assert _first_difference(_plain(_stitch(db, session)), want) is None


def test_stitching_a_big_session_is_fast(tmp_path: Path) -> None:
    """1600 auctions on one page: each bidder's request join used to rescan every row of the
    page from the start, so the time grew with the square of the session."""
    db = tmp_path / "winad.db"
    session = build_session(db, BIG_AUCTIONS, targets=1)
    started = time.perf_counter()
    auctions = _stitch(db, session)
    elapsed = time.perf_counter() - started
    assert len(auctions) == BIG_AUCTIONS
    assert elapsed < BIG_LIMIT_S, f"{elapsed:.1f} s to stitch {BIG_AUCTIONS} auctions"


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        write_expected()
    else:
        raise SystemExit(__doc__)
