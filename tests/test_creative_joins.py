"""Which bid drew an image: the rules that stop a wrong join (invented data)."""

from __future__ import annotations

import base64
import json
import sqlite3
from typing import Any

import pytest

from winad.api.creative_joins import Joiner, Sighting, readable

BOX = (300, 250)
CSS = "https://cdn.shared.example/adchoices.css"


Unjoined = dict[str, tuple[tuple[int, int] | None, list[Sighting], set[str]]]


def mark(sha: str, text: str, adv: str, size: str = "300x250", seen: float = 1.0) -> dict[str, Any]:
    return {"sha256": sha, "markup": text, "adomain": [adv], "size": size, "kind": "html",
            "first_seen": seen}  # fmt: skip


@pytest.fixture
def db() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.executescript(
        """CREATE TABLE runs (id, session_id);
           CREATE TABLE requests (id, run_id, frame_id, url);
           CREATE TABLE bodies (request_row, blob_sha256);
           INSERT INTO runs VALUES (1, 1);"""
    )
    return c


def frame(db: sqlite3.Connection, frame_id: str, *urls: str) -> None:
    db.execute("INSERT INTO bodies VALUES (?, 'x')", (frame_id,))
    db.executemany(
        "INSERT INTO requests VALUES (?, 1, ?, ?)", [(frame_id, frame_id, u) for u in urls]
    )


def test_a_url_shared_by_advertisers_proves_nothing(db: sqlite3.Connection) -> None:
    frame(db, "f", CSS)
    marks = [mark("a", f'<link href="{CSS}">', "a.example"), mark("b", CSS, "b.example")]
    joiner = Joiner(db, 1, marks, {"a": [10.0], "b": [10.0]})
    assert joiner.join({"https://img.example/banner.png"}, [(1, "f", 11.0)], BOX) == (None, [])


def test_frame_joins_the_winner_of_the_right_size(db: sqlite3.Connection) -> None:
    tag = "https://tags.example/creative/one.js"
    frame(db, "f", tag)
    marks = [
        mark("lost", tag, "a.example", seen=9.0),
        mark("won", tag, "a.example", seen=5.0),
        mark("leader", tag, "a.example", "728x90", seen=9.5),
    ]
    joiner = Joiner(db, 1, marks, {"won": [10.0], "leader": [10.5]})
    img = {"https://img.example/banner.png"}
    assert joiner.join(img, [(1, "f", 11.0)], BOX) == ("frame", ["won"])
    assert joiner.join(img, [(1, "f", 2.0)], BOX) == (None, [])  # before the win


def test_one_win_fills_one_frame(db: sqlite3.Connection) -> None:
    tag = "https://tags.example/creative/one.js"
    frame(db, "near", tag)
    frame(db, "far", tag)
    joiner = Joiner(db, 1, [mark("m", tag, "a.example")], {"m": [10.0]})
    near: list[Sighting] = [(1, "near", 10.5)]
    far: list[Sighting] = [(1, "far", 90.0)]
    for seen in (near, far):
        assert joiner.join({"https://img.example/b.png"}, seen, BOX) == ("frame", ["m"])
    assert joiner.keeps("m", near) and not joiner.keeps("m", far)


def test_likely_needs_exactly_one_image(db: sqlite3.Connection) -> None:
    joiner = Joiner(db, 1, [mark("m", "<b>opaque</b>", "a.example")], {"m": [10.0]})
    one: Unjoined = {"img": (BOX, [(1, "f", 11.0)], {"cdn.example"})}
    google: Unjoined = {"g": (BOX, [(1, "g", 11.0)], {"tpc.googlesyndication.com"})}
    assert joiner.likely({**one, **google}, set()) == {"img": ["m"]}  # Google fills don't count
    two: Unjoined = {"two": (BOX, [(1, "h", 12.0)], {"cdn.example"})}
    assert joiner.likely({**one, **two}, set()) == {}
    assert joiner.likely(one, {"m"}) == {}  # the win already has its image


def test_readable_decodes_base64_and_escapes() -> None:
    inner = json.dumps({"adm": '<img src="https://cdn.example/banner.png">' + "x" * 60})
    text = readable(
        f'<script>_c=["{base64.b64encode(inner.replace("/", "\\/").encode()).decode()}"]</script>'
    )
    assert "https://cdn.example/banner.png" in text
