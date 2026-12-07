"""Follow-ups found while merging the P3 code-review branches."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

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


@pytest.mark.skipif(sys.platform == "win32", reason="TIME_WAIT does not block bind on Windows")
def test_ui_keeps_its_port_after_a_restart() -> None:
    # A stopped `winad ui` leaves the browser's connections in TIME_WAIT on its port. The real
    # server binds with SO_REUSEADDR, so the probe must too, or a restart hops to the next port
    # and strands every open tab.
    from winad.cli.main import _free_port

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        client = socket.create_connection(("127.0.0.1", port))
        conn, _ = listener.accept()
        conn.close()  # the server side closes first, so its end sits in TIME_WAIT
        client.close()
    assert _free_port("127.0.0.1", port) == port
