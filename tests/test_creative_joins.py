"""Which bid drew an image: the rules that stop a wrong join (invented data)."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from typing import Any

import pytest

from winad.api.creative_joins import Joiner, Sighting, one_off_frames, readable
from winad.storage.codec import DEFAULT_CODEC, compress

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
           CREATE TABLE requests (id, run_id, frame_id, url, resource_type, cdp_session_id,
                                 wall_time);
           CREATE TABLE bodies (request_row, blob_sha256, direction, data, codec);
           INSERT INTO runs VALUES (1, 1);"""
    )
    return c


def frame(db: sqlite3.Connection, frame_id: str, *urls: str) -> None:
    db.execute("INSERT INTO bodies (request_row, blob_sha256) VALUES (?, 'x')", (frame_id,))
    db.executemany(
        "INSERT INTO requests (id, run_id, frame_id, url) VALUES (?, 1, ?, ?)",
        [(frame_id, frame_id, u) for u in urls],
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


def one_off(seed: str) -> str:
    """A 100-character value like an impression id."""
    raw = b"".join(hashlib.sha256(f"{seed}{i}".encode()).digest() for i in range(3))
    return base64.urlsafe_b64encode(raw).decode()[:100]


def beacon(value: str) -> str:
    return f"https://ads.example/view?ai={value}"


IMG = {"https://img.example/banner.png"}


def test_a_one_off_value_names_the_ad_whatever_its_size_or_win(db: sqlite3.Connection) -> None:
    frame(db, "f", beacon(one_off("a")))
    escaped = beacon(one_off("a")).replace("/", "\\/").replace("=", "\\x3d")
    marks = [
        mark("a", escaped, "a.example", "336x280"),
        mark("b", beacon(one_off("b")), "b.example"),
    ]
    joiner = Joiner(db, 1, marks, {"b": [10.0]})
    assert joiner.join(IMG, [(1, "f", 11.0)], BOX) == ("frame", ["a"])
    assert joiner.keeps("a", [(1, "f", 11.0)])


@pytest.mark.parametrize(
    "value",
    [
        "Brand_FY26_Student_Campaign_Prospecting_Display_300x250_Creative_Version_One_Final",
        one_off("a")[:45],  # one short value: could be a user id
    ],
)
def test_names_and_lone_short_values_name_no_ad(db: sqlite3.Connection, value: str) -> None:
    frame(db, "f", f"https://ads.example/view/{value}")
    joiner = Joiner(db, 1, [mark("a", f"https://other.example/{value}", "a.example")], {})
    assert joiner.join(IMG, [(1, "f", 11.0)], BOX) == (None, [])


def test_a_value_seen_in_two_frames_or_two_ads_names_no_ad(db: sqlite3.Connection) -> None:
    consent, shared = one_off("consent"), one_off("shared")
    frame(db, "f", f"https://x.example/1?c={consent}")
    frame(db, "g", f"https://y.example/2?c={consent}")
    frame(db, "h", f"https://z.example/3?c={shared}")
    marks = [
        mark("a", f"{consent} {shared}", "a.example"),
        mark("b", shared, "b.example"),
    ]
    joiner = Joiner(db, 1, marks, {})
    for f in "fgh":
        assert joiner.join(IMG, [(1, f, 11.0)], BOX) == (None, [])


def test_a_frame_that_names_another_kind_of_ad_is_left_alone(db: sqlite3.Connection) -> None:
    frame(db, "g", beacon(one_off("google")))
    bids = [mark("a", beacon(one_off("a")), "a.example")]
    google = mark("google", beacon(one_off("google")), "g.example")
    joiner = Joiner(db, 1, bids, {}, one_off_frames(db, 1, [*bids, google]))
    assert joiner.free([(1, "g", 11.0), (1, "f", 11.0)]) == [(1, "f", 11.0)]


@pytest.mark.parametrize(("second", "found"), [("a.example", ["a", "b"]), ("b.example", [])])
def test_a_nested_page_belongs_to_the_frames_that_name_it(
    db: sqlite3.Connection, second: str, found: list[str]
) -> None:
    page = "https://cdn.example/bundle/123/index.html"
    for sha in "ab":
        frame(db, sha, beacon(one_off(sha)))
        db.execute(
            "INSERT INTO requests VALUES (?, 1, ?, 'https://ads.example/js', 'Script', 's', 10.0)",
            (f"js-{sha}", sha),
        )
        data = compress(f"load('{page}')".replace("/", "\\/").encode())
        db.execute(
            "INSERT INTO bodies VALUES (?, NULL, 'response', ?, ?)",
            (f"js-{sha}", data, DEFAULT_CODEC),
        )
    db.execute(
        "INSERT INTO requests VALUES ('d', 1, 'inner', ?, 'Document', 's', 10.5)", (f"{page}?v=1",)
    )
    marks = [
        mark("a", beacon(one_off("a")), "a.example"),
        mark("b", beacon(one_off("b")), second),
    ]
    joiner = Joiner(db, 1, marks, {})
    kind = "nested" if found else None
    assert joiner.join(IMG, [(1, "inner", 11.0)], (600, 500)) == (kind, found)
