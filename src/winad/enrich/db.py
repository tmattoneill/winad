"""enrichment.db: snapshots of outside reference data, separate from the session store.

Deleting this file loses nothing WinAd captured. Each fetch is one snapshot (source,
parameters, fetch time, expiry, raw response) with its normalised baseline rows and facts.
Comparisons read it at report time and write nothing back into sessions.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from winad.enrich.reference import BaselineRow, Fact, Snapshot

SCHEMA = """
CREATE TABLE snapshots (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    source_type  TEXT NOT NULL,
    params       TEXT NOT NULL,
    fetched_at   REAL NOT NULL,
    expires_at   REAL,
    url          TEXT,
    final_url    TEXT,
    status       INTEGER,
    error        TEXT,
    notes        TEXT,
    raw          BLOB
);
CREATE INDEX snapshots_source ON snapshots (source, fetched_at);
CREATE TABLE baseline_rows (
    snapshot_id   INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    window_start  TEXT NOT NULL,
    window_end    TEXT NOT NULL,
    bidder        TEXT NOT NULL DEFAULT '',
    ad_unit       TEXT NOT NULL DEFAULT '',
    size          TEXT NOT NULL DEFAULT '',
    media_type    TEXT NOT NULL DEFAULT '',
    country       TEXT NOT NULL DEFAULT '',
    metric        TEXT NOT NULL,
    value         REAL NOT NULL
);
CREATE INDEX baseline_snapshot ON baseline_rows (snapshot_id);
CREATE TABLE facts (
    snapshot_id  INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    subject      TEXT NOT NULL,
    key          TEXT NOT NULL,
    value        TEXT
);
CREATE INDEX facts_snapshot ON facts (snapshot_id);
"""
SCHEMA_VERSION = 1


class EnrichmentDB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"{path} has schema v{version}; expected up to v{SCHEMA_VERSION}")
        if version == 0:
            self.db.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version={SCHEMA_VERSION}; COMMIT;")

    def close(self) -> None:
        self.db.close()

    def add(self, snap: Snapshot) -> int:
        self.db.execute("BEGIN")
        try:
            cur = self.db.execute(
                """INSERT INTO snapshots (source, source_type, params, fetched_at, expires_at,
                       url, final_url, status, error, notes, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    snap.source, snap.source_type, json.dumps(snap.params, sort_keys=True),
                    snap.fetched_at, snap.expires_at, snap.url, snap.final_url, snap.status,
                    snap.error, json.dumps(snap.notes) if snap.notes else None, snap.raw,
                ),
            )  # fmt: skip
            sid = int(cur.lastrowid or 0)
            self.db.executemany(
                """INSERT INTO baseline_rows (snapshot_id, window_start, window_end, bidder,
                       ad_unit, size, media_type, country, metric, value)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (sid, r.window_start, r.window_end, r.bidder, r.ad_unit, r.size,
                     r.media_type, r.country, r.metric, r.value)
                    for r in snap.rows
                ],
            )  # fmt: skip
            self.db.executemany(
                "INSERT INTO facts (snapshot_id, subject, key, value) VALUES (?, ?, ?, ?)",
                [(sid, f.subject, f.key, json.dumps(f.value)) for f in snap.facts],
            )
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")
        return sid

    def latest(self, source: str, *, ok_only: bool = True, **params: Any) -> Snapshot | None:
        """The newest snapshot for a source, optionally matching some of its parameters."""
        q = "SELECT * FROM snapshots WHERE source = ?"
        if ok_only:
            q += " AND error IS NULL"
        for row in self.db.execute(q + " ORDER BY fetched_at DESC, id DESC", (source,)):
            stored = json.loads(row["params"])
            if all(stored.get(k) == v for k, v in params.items()):
                return self._load(row)
        return None

    def snapshots(self, source: str | None = None) -> list[sqlite3.Row]:
        q = "SELECT id, source, source_type, params, fetched_at, expires_at, status, error, final_url FROM snapshots"
        args: tuple[Any, ...] = ()
        if source:
            q += " WHERE source = ?"
            args = (source,)
        return self.db.execute(q + " ORDER BY fetched_at DESC, id DESC", args).fetchall()

    def _load(self, row: sqlite3.Row) -> Snapshot:
        sid = row["id"]
        rows = [
            BaselineRow(
                r["window_start"],
                r["window_end"],
                r["metric"],
                r["value"],
                r["bidder"],
                r["ad_unit"],
                r["size"],
                r["media_type"],
                r["country"],
            )  # fmt: skip
            for r in self.db.execute("SELECT * FROM baseline_rows WHERE snapshot_id = ?", (sid,))
        ]
        facts = [
            Fact(r["subject"], r["key"], json.loads(r["value"]))
            for r in self.db.execute("SELECT * FROM facts WHERE snapshot_id = ?", (sid,))
        ]
        return Snapshot(
            source=row["source"], source_type=row["source_type"],
            params=json.loads(row["params"]), fetched_at=row["fetched_at"], raw=row["raw"],
            url=row["url"], final_url=row["final_url"], status=row["status"],
            error=row["error"], expires_at=row["expires_at"], rows=rows, facts=facts,
            notes=json.loads(row["notes"]) if row["notes"] else [],
        )  # fmt: skip
