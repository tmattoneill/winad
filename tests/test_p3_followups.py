"""Follow-ups found while merging the P3 code-review branches."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from winad.capture.bus import ad_event_payload
from winad.storage.db import Store


def _payload(library: str, type_: str, payload: Any) -> dict[str, Any]:
    return ad_event_payload(
        row=1, run_id=1, t=1.0, library=library, type_=type_, auction_id=None, ad_unit=None,
        bidder=None, vendor=None, cpm=None, currency=None, size=None, media_type=None,
        source=None, ttr=None, status=None, payload=payload,
    )  # fmt: skip


def test_a_dropped_hook_stub_tells_the_live_tail_why() -> None:
    stub = {"reason": "oversized", "bytes": 5_000_000, "lib": "prebid", "type": "auctionEnd"}
    event = _payload("winad", "hookDropped", {**stub, "preview": "x"})
    assert event["dropped"] == stub
    assert "truncated" not in event


def test_a_cut_hook_event_says_what_was_cut() -> None:
    cut = {
        "original_bytes": 90_000,
        "limit_bytes": 65_536,
        "fields": ["data.bids"],
        "keys_dropped": 2,
    }
    event = _payload("prebid", "auctionEnd", {"data": {}, "truncated": cut})
    assert event["truncated"] == {
        "original_bytes": 90_000,
        "limit_bytes": 65_536,
        "fields": ["data.bids"],
    }
    assert "dropped" not in event


def test_an_ordinary_hook_event_carries_no_notes() -> None:
    event = _payload("prebid", "bidResponse", {"data": {"cpm": 1}})
    assert "dropped" not in event and "truncated" not in event


def test_ending_a_session_keeps_the_analysis_stamp(tmp_path: Path) -> None:
    store = Store(tmp_path / "w.db")
    sid = store.begin_session("chrome", "t")
    store.db.execute(
        "UPDATE sessions SET stats = ? WHERE id = ?",
        ('{"analysed_at": 100.0, "parser_versions": {"bids": 6}}', sid),
    )
    store.end_session(sid, "duration reached", {"runs": 1, "writer": {"dropped": 0}})
    row = store.db.execute("SELECT stats FROM sessions WHERE id = ?", (sid,)).fetchone()
    stats = json.loads(row["stats"])
    assert stats["analysed_at"] == 100.0
    assert stats["parser_versions"] == {"bids": 6}
    assert stats["runs"] == 1
