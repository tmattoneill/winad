"""Sites visited: top-level page loads per session, redirect hops and sub-frames left out."""

from __future__ import annotations

import sqlite3

from winad.analysis.sites import sites_by_session


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(
        """
        CREATE TABLE runs (id INTEGER PRIMARY KEY, session_id INTEGER);
        CREATE TABLE targets (run_id INTEGER, target_id TEXT, type TEXT, url TEXT,
                              attached_at REAL);
        CREATE TABLE requests (run_id INTEGER, url TEXT, host TEXT, resource_type TEXT,
                               frame_id TEXT, redirect_url TEXT, wall_time REAL);
        INSERT INTO runs VALUES (1, 10), (2, 11);
        INSERT INTO targets VALUES
            (1, 'TAB', 'page', 'https://medal.tv/', 0.9),
            (1, 'ADFRAME', 'iframe', 'https://creative.example/a.html', 2.4),
            (1, 'UI', 'browser_ui', 'chrome://omnibox-popup.top-chrome/', 0.1),
            (2, 'TAB2', 'page', 'https://x.example/', 4.9),
            -- a tab already open on a page when WinAd attached: its load was never seen
            (2, 'TAB3', 'page', 'https://already.example/home', 4.0);
        """
    )
    rows = [
        # session 10: medal.tv twice, then an ad click through a redirect to a landing page
        (1, "https://medal.tv/", "medal.tv", "Document", "TAB", None, 1.0),
        (1, "https://medal.tv/clips", "medal.tv", "Document", "TAB", None, 2.0),
        (
            1,
            "https://ad.example/click",
            "ad.example",
            "Document",
            "TAB",
            "https://shop.example/",
            3.0,
        ),
        (1, "https://shop.example/", "shop.example", "Document", "TAB", None, 3.5),
        # an ad iframe's document and a script in the page: not visits
        (
            1,
            "https://creative.example/a.html",
            "creative.example",
            "Document",
            "ADFRAME",
            None,
            2.5,
        ),
        (1, "https://medal.tv/app.js", "medal.tv", "Script", "TAB", None, 1.1),
        (1, "chrome://newtab/", "newtab", "Document", "TAB", None, 0.5),
        (2, "https://x.example/", "x.example", "Document", "TAB2", None, 5.0),
    ]
    db.executemany("INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    return db


def test_sites_in_order_first_visited() -> None:
    sites = sites_by_session(_db())
    assert [s["host"] for s in sites[10]] == ["medal.tv", "shop.example"]
    medal = sites[10][0]
    assert medal["visits"] == 2 and medal["first_url"] == "https://medal.tv/"
    # The tab that was already open counts once, from its URL at attach time.
    assert [(s["host"], s["visits"]) for s in sites[11]] == [
        ("already.example", 1),
        ("x.example", 1),
    ]


def test_one_session() -> None:
    assert list(sites_by_session(_db(), 11)) == [11]
