"""SQLite store: one file, WAL mode, one writer.

All writes go through `StoreWriter`: collectors call `submit()` (never blocks), a background
task batches records and hands them to a single DB thread that owns the connection, so the
CDP reader is never held up by disk or compression. Reads (CLI queries) open their own
connection; WAL lets them run while a capture is writing.

Records are insert-only: each request, frame, console entry and target is written once,
when complete.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

from winad.capture.records import AdEventRecord, ConsoleRecord, FrameRecord, RequestRecord
from winad.cdp.sessions import TargetState
from winad.core.images import image_size
from winad.core.text import scrub
from winad.storage.codec import DEFAULT_CODEC, compress, decompress

log = logging.getLogger(__name__)
T = TypeVar("T")

SCHEMA_V1 = """
CREATE TABLE sessions (
    id          INTEGER PRIMARY KEY,
    profile     TEXT NOT NULL,
    label       TEXT,
    started_at  REAL NOT NULL,
    ended_at    REAL,
    end_reason  TEXT,
    stats       TEXT
);
CREATE TABLE runs (
    id           INTEGER PRIMARY KEY,
    session_id   INTEGER NOT NULL REFERENCES sessions(id),
    started_at   REAL NOT NULL,
    ended_at     REAL,
    end_reason   TEXT,
    browser      TEXT,
    user_agent   TEXT,
    app_version  TEXT,
    exe_path     TEXT,
    record_path  TEXT,
    stats        TEXT
);
CREATE TABLE targets (
    id                 INTEGER PRIMARY KEY,
    run_id             INTEGER NOT NULL REFERENCES runs(id),
    cdp_session_id     TEXT NOT NULL,
    target_id          TEXT NOT NULL,
    parent_session_id  TEXT,
    type               TEXT,
    url                TEXT,
    title              TEXT,
    attached_at        REAL,
    detached_at        REAL,
    attached_late      INTEGER NOT NULL DEFAULT 0,
    paused_ms          REAL,
    setup_errors       TEXT,
    UNIQUE (run_id, cdp_session_id)
);
CREATE TABLE requests (
    id                       INTEGER PRIMARY KEY,
    run_id                   INTEGER NOT NULL REFERENCES runs(id),
    request_id               TEXT NOT NULL,
    seq                      INTEGER NOT NULL,
    hop                      INTEGER NOT NULL,
    kind                     TEXT NOT NULL,
    cdp_session_id           TEXT,
    response_cdp_session_id  TEXT,
    frame_id                 TEXT,
    loader_id                TEXT,
    document_url             TEXT,
    method                   TEXT,
    url                      TEXT NOT NULL,
    host                     TEXT,
    resource_type            TEXT,
    vendor                   TEXT,
    category                 TEXT,
    partial                  INTEGER NOT NULL DEFAULT 0,
    wall_time                REAL,
    start_ts                 REAL,
    response_ts              REAL,
    end_ts                   REAL,
    duration_ms              REAL,
    timing                   TEXT,
    initiator                TEXT,
    status                   INTEGER,
    status_text              TEXT,
    mime_type                TEXT,
    protocol                 TEXT,
    remote_ip                TEXT,
    remote_port              INTEGER,
    security                 TEXT,
    from_disk_cache          INTEGER NOT NULL DEFAULT 0,
    from_memory_cache        INTEGER NOT NULL DEFAULT 0,
    from_service_worker      INTEGER NOT NULL DEFAULT 0,
    from_prefetch_cache      INTEGER NOT NULL DEFAULT 0,
    outcome                  TEXT,
    encoded_data_length      INTEGER,
    data_length              INTEGER,
    error_text               TEXT,
    canceled                 INTEGER NOT NULL DEFAULT 0,
    blocked_reason           TEXT,
    cors_error               TEXT,
    redirect_url             TEXT,
    has_post_data            INTEGER NOT NULL DEFAULT 0,
    request_body_size        INTEGER,
    frames_sent              INTEGER,
    frames_received          INTEGER,
    frame_bytes              INTEGER,
    UNIQUE (run_id, request_id, seq)
);
CREATE INDEX requests_run_time ON requests (run_id, wall_time);
CREATE INDEX requests_vendor ON requests (vendor);
CREATE INDEX requests_category ON requests (category);
CREATE INDEX requests_host ON requests (host);
CREATE TABLE headers (
    request_row  INTEGER NOT NULL REFERENCES requests(id),
    direction    TEXT NOT NULL,
    source       TEXT NOT NULL,
    headers      TEXT NOT NULL,
    extra        TEXT,
    PRIMARY KEY (request_row, direction, source)
);
CREATE TABLE bodies (
    id           INTEGER PRIMARY KEY,
    request_row  INTEGER NOT NULL REFERENCES requests(id),
    direction    TEXT NOT NULL,
    mime_type    TEXT,
    size         INTEGER,
    sha256       TEXT,
    codec        TEXT,
    data         BLOB,
    truncated    INTEGER NOT NULL DEFAULT 0,
    base64       INTEGER NOT NULL DEFAULT 0,
    error        TEXT
);
CREATE INDEX bodies_request ON bodies (request_row);
CREATE TABLE websocket_frames (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES runs(id),
    request_id      TEXT NOT NULL,
    cdp_session_id  TEXT,
    direction       TEXT NOT NULL,
    ts              REAL,
    opcode          INTEGER,
    size            INTEGER,
    payload         TEXT,
    truncated       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE console (
    id                  INTEGER PRIMARY KEY,
    run_id              INTEGER NOT NULL REFERENCES runs(id),
    cdp_session_id      TEXT,
    kind                TEXT NOT NULL,
    level               TEXT,
    source              TEXT,
    text                TEXT,
    url                 TEXT,
    line                INTEGER,
    col                 INTEGER,
    stack               TEXT,
    network_request_id  TEXT,
    wall_time           REAL,
    truncated           INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX console_run_time ON console (run_id, wall_time);
"""

# v2 (Phase 2): ad context, Prebid/GPT hook events, parser output, content-addressed blobs.
SCHEMA_V2 = """
ALTER TABLE requests ADD COLUMN ad_context INTEGER NOT NULL DEFAULT 0;
CREATE TABLE blobs (
    sha256      TEXT PRIMARY KEY,
    mime_type   TEXT,
    size        INTEGER NOT NULL,
    width       INTEGER,
    height      INTEGER,
    codec       TEXT NOT NULL,
    data        BLOB NOT NULL,
    first_seen  REAL
);
ALTER TABLE bodies ADD COLUMN blob_sha256 TEXT REFERENCES blobs(sha256);
CREATE INDEX bodies_blob ON bodies (blob_sha256);
CREATE TABLE ad_events (
    id               INTEGER PRIMARY KEY,
    run_id           INTEGER NOT NULL REFERENCES runs(id),
    cdp_session_id   TEXT,
    library          TEXT NOT NULL,
    library_version  TEXT,
    instance         TEXT,
    type             TEXT NOT NULL,
    auction_id       TEXT,
    ad_unit          TEXT,
    bidder           TEXT,
    vendor           TEXT,
    cpm              REAL,
    currency         TEXT,
    size             TEXT,
    media_type       TEXT,
    source           TEXT,
    time_to_respond  REAL,
    status           TEXT,
    payload          TEXT,
    wall_time        REAL
);
CREATE INDEX ad_events_run_time ON ad_events (run_id, wall_time);
CREATE INDEX ad_events_vendor ON ad_events (vendor);
CREATE INDEX ad_events_auction ON ad_events (auction_id);
CREATE TABLE parsed (
    request_row  INTEGER NOT NULL REFERENCES requests(id),
    parser       TEXT NOT NULL,
    version      INTEGER NOT NULL,
    data         TEXT NOT NULL,
    PRIMARY KEY (request_row, parser)
);
"""

MIGRATIONS = [SCHEMA_V1, SCHEMA_V2]  # index i upgrades user_version i -> i + 1
SCHEMA_VERSION = len(MIGRATIONS)


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, separators=(",", ":"))


@dataclass(frozen=True)
class _Marker:
    done: asyncio.Future[None]
    stop: bool


@dataclass(frozen=True)
class Item:
    kind: str  # "request", "frame", "console", "target", "ad_event"
    run_id: int
    record: Any
    size: int = 0  # approximate bytes held while queued (see StoreWriter.submit)


class Store:
    """Synchronous access to one database file. Use from one thread."""

    def __init__(self, path: Path, *, codec: str = DEFAULT_CODEC):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.codec = codec
        self.db = sqlite3.connect(path, isolation_level=None)  # explicit transactions
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.migrate()

    def close(self) -> None:
        self.db.close()

    def migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"{self.path} has schema v{version}; this WinAd understands up to v{SCHEMA_VERSION}"
            )
        for target in range(version, SCHEMA_VERSION):
            with self.transaction():
                for statement in _statements(MIGRATIONS[target]):
                    self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version={target + 1}")

    @contextlib.contextmanager
    def transaction(self, mode: str = ""):
        """`mode` "IMMEDIATE" takes the write lock up front, so a busy database fails at
        BEGIN rather than part way through."""
        self.db.execute(f"BEGIN {mode}".strip())
        try:
            yield
        except BaseException:
            # SQLite rolls back by itself on some errors (disk full, I/O); a second
            # ROLLBACK would raise and hide the original error.
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    # -- sessions and runs ------------------------------------------------------------

    def begin_session(
        self, profile: str, label: str | None, started_at: float | None = None
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO sessions (profile, label, started_at) VALUES (?, ?, ?)",
            (profile, label, started_at or time.time()),
        )
        return int(cur.lastrowid or 0)

    def end_session(
        self,
        session_id: int,
        reason: str,
        stats: dict[str, Any] | None = None,
        ended_at: float | None = None,
    ) -> None:
        # Merge rather than overwrite: an analysis run during the capture has already written
        # its stamp (`analysed_at`, parser versions) into these stats.
        with self.transaction("IMMEDIATE"):
            self.db.execute(
                "UPDATE sessions SET ended_at = ?, end_reason = ? WHERE id = ?",
                (ended_at or time.time(), reason, session_id),
            )
            if stats:
                self._merge_session_stats(session_id, stats)

    def begin_run(self, session_id: int, **info: Any) -> int:
        cur = self.db.execute(
            "INSERT INTO runs (session_id, started_at, browser, user_agent, app_version, exe_path, record_path)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                info.get("started_at") or time.time(),
                info.get("browser"),
                info.get("user_agent"),
                info.get("app_version"),
                info.get("exe_path"),
                info.get("record_path"),
            ),
        )
        return int(cur.lastrowid or 0)

    def end_run(
        self,
        run_id: int,
        reason: str,
        stats: dict[str, Any] | None = None,
        ended_at: float | None = None,
    ) -> None:
        self.db.execute(
            "UPDATE runs SET ended_at = ?, end_reason = ?, stats = ? WHERE id = ?",
            (ended_at or time.time(), reason, _json(stats), run_id),
        )

    # -- writes -----------------------------------------------------------------------

    def write_batch(self, items: Iterable[Item]) -> int:
        """Insert a batch in one transaction. Returns the number of records that failed.

        Each record has its own savepoint, so a bad record costs only itself. A record with
        a lone UTF-16 surrogate is retried once with its strings repaired. An
        `OperationalError` (database locked, disk full) is about the database, not the
        record: the whole batch is rolled back and the error raised, so the caller can
        retry it.
        """
        failed = 0
        with self.transaction("IMMEDIATE"):
            for item in items:
                if not self._insert_item(item):
                    failed += 1
        return failed

    def _insert_item(self, item: Item) -> bool:
        self.db.execute("SAVEPOINT item")
        try:
            try:
                self._insert(item.kind, item.run_id, item.record)
            except UnicodeEncodeError:
                self.db.execute("ROLLBACK TO item")
                self._insert(item.kind, item.run_id, scrub(item.record))
        except sqlite3.OperationalError:
            raise
        except Exception:
            log.exception("Could not store %s", item.kind)
            self.db.execute("ROLLBACK TO item")
            self.db.execute("RELEASE item")
            return False
        self.db.execute("RELEASE item")
        return True

    def _insert(self, kind: str, run_id: int, record: Any) -> None:
        if kind == "request":
            self._insert_request(run_id, record)
        elif kind == "frame":
            self._insert_frame(run_id, record)
        elif kind == "console":
            self._insert_console(run_id, record)
        elif kind == "target":
            self._insert_target(run_id, record)
        elif kind == "ad_event":
            self._insert_ad_event(run_id, record)
        else:
            raise ValueError(f"unknown item kind {kind!r}")

    def _insert_request(self, run_id: int, r: RequestRecord) -> None:
        duration = None
        if r.start_ts is not None and r.end_ts is not None:
            duration = round((r.end_ts - r.start_ts) * 1000, 3)
        try:
            host = urlsplit(r.url).hostname
        except ValueError:
            host = None
        cur = self.db.execute(
            """INSERT INTO requests (
                run_id, request_id, seq, hop, kind, cdp_session_id, response_cdp_session_id,
                frame_id, loader_id, document_url, method, url, host, resource_type, vendor,
                category, partial, wall_time, start_ts, response_ts, end_ts, duration_ms, timing,
                initiator, status, status_text, mime_type, protocol, remote_ip, remote_port,
                security, from_disk_cache, from_memory_cache, from_service_worker,
                from_prefetch_cache, outcome, encoded_data_length, data_length, error_text,
                canceled, blocked_reason, cors_error, redirect_url, has_post_data,
                request_body_size, frames_sent, frames_received, frame_bytes, ad_context
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, r.request_id, r.seq, r.hop, r.kind, r.session_id, r.response_session_id,
                r.frame_id, r.loader_id, r.document_url, r.method, r.url, host, r.resource_type,
                r.vendor, r.category, int(r.partial), r.wall_time, r.start_ts, r.response_ts,
                r.end_ts, duration, _json(r.timing), _json(r.initiator), r.status,
                r.status_text, r.mime_type, r.protocol, r.remote_ip, r.remote_port,
                _json(r.security), int(r.from_disk_cache), int(r.from_memory_cache),
                int(r.from_service_worker), int(r.from_prefetch_cache), r.outcome,
                r.encoded_data_length, r.data_length, r.error_text, int(r.canceled),
                r.blocked_reason, _json(r.cors_error), r.redirect_url, int(r.has_post_data),
                len(r.post_data.encode("utf-8")) if r.post_data is not None else None,
                r.frames_sent if r.kind == "websocket" else None,
                r.frames_received if r.kind == "websocket" else None,
                r.frame_bytes if r.kind == "websocket" else None,
                int(r.ad_context),
            ),
        )  # fmt: skip
        row = int(cur.lastrowid or 0)
        header_sets = [
            ("request", "main", r.request_headers, None),
            ("request", "raw", r.request_headers_raw, r.request_extra),
            ("response", "main", r.response_headers, None),
            ("response", "raw", r.response_headers_raw, r.response_extra),
        ]
        for direction, source, headers, extra in header_sets:
            if headers is not None:
                self.db.execute(
                    "INSERT INTO headers (request_row, direction, source, headers, extra) VALUES (?, ?, ?, ?, ?)",
                    (row, direction, source, _json(headers), _json(extra)),
                )
        for body in r.bodies:
            blob = None
            if body.to_blob and body.data is not None and body.sha256:
                blob = self.put_blob(body.sha256, body.data, body.mime_type, r.wall_time)
            inline = body.data is not None and blob is None
            codec = self.codec if inline else None
            data = compress(body.data, self.codec) if inline and body.data is not None else None
            self.db.execute(
                "INSERT INTO bodies (request_row, direction, mime_type, size, sha256, codec, data,"
                " truncated, base64, error, blob_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row, body.direction, body.mime_type, body.size, body.sha256, codec, data,
                    int(body.truncated), int(body.base64), body.error, blob,
                ),
            )  # fmt: skip

    def put_blob(
        self, sha256: str, data: bytes, mime_type: str | None, seen_at: float | None = None
    ) -> str:
        """Store content once by its hash (a creative served 50 times is one row)."""
        size = image_size(data) if (mime_type or "").startswith("image/") else None
        self.db.execute(
            "INSERT OR IGNORE INTO blobs (sha256, mime_type, size, width, height, codec, data,"
            " first_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sha256, mime_type, len(data), size[0] if size else None,
                size[1] if size else None, self.codec, compress(data, self.codec), seen_at,
            ),
        )  # fmt: skip
        return sha256

    def _insert_frame(self, run_id: int, f: FrameRecord) -> None:
        self.db.execute(
            "INSERT INTO websocket_frames (run_id, request_id, cdp_session_id, direction, ts, opcode,"
            " size, payload, truncated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                f.request_id,
                f.session_id,
                f.direction,
                f.ts,
                f.opcode,
                f.size,
                f.payload,
                int(f.truncated),
            ),
        )

    def _insert_console(self, run_id: int, c: ConsoleRecord) -> None:
        self.db.execute(
            "INSERT INTO console (run_id, cdp_session_id, kind, level, source, text, url, line, col,"
            " stack, network_request_id, wall_time, truncated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id, c.session_id, c.kind, c.level, c.source, c.text, c.url, c.line, c.column,
                _json(c.stack), c.network_request_id, c.wall_time, int(c.truncated),
            ),
        )  # fmt: skip

    def _insert_target(self, run_id: int, t: TargetState) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO targets (run_id, cdp_session_id, target_id, parent_session_id, type,"
            " url, title, attached_at, detached_at, attached_late, paused_ms, setup_errors)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id, t.session_id, t.target_id, t.parent_session, t.type, t.url, t.title,
                t.attached_at, t.detached_at, int(t.attached_late), t.paused_ms,
                _json(t.setup_errors or None),
            ),
        )  # fmt: skip

    def _insert_ad_event(self, run_id: int, e: AdEventRecord) -> None:
        self.db.execute(
            "INSERT INTO ad_events (run_id, cdp_session_id, library, library_version, instance, type,"
            " auction_id, ad_unit, bidder, vendor, cpm, currency, size, media_type, source,"
            " time_to_respond, status, payload, wall_time)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id, e.session_id, e.library, e.library_version, e.instance, e.type,
                e.auction_id, e.ad_unit, e.bidder, e.vendor, e.cpm, e.currency, e.size,
                e.media_type, e.source, e.time_to_respond, e.status, _json(e.payload),
                e.wall_time,
            ),
        )  # fmt: skip

    # -- parser output ------------------------------------------------------------------

    def replace_parsed(self, rows: Iterable[tuple[int, str, int, Any]]) -> int:
        """(request_row, parser, version, data) rows; an existing row for the same request
        and parser is replaced. Returns the number written."""
        with self.transaction():
            return self._insert_parsed(rows)

    def clear_parsed(self, session_id: int) -> None:
        self._delete_session_parsed(session_id)

    def replace_session_parsed(
        self,
        session_id: int,
        rows: Iterable[tuple[int, str, int, Any]],
        session_stats: dict[str, Any] | None = None,
    ) -> int:
        """Swap a session's parsed rows for `rows` in one transaction, so a reader sees the
        old rows or the new ones and never the session with none. `session_stats` is merged
        into `sessions.stats` in the same transaction: its keys replace the same keys there
        and every other key stays. Returns the number of rows written."""
        # IMMEDIATE: a busy database fails here, before anything is deleted.
        with self.transaction("IMMEDIATE"):
            self._delete_session_parsed(session_id)
            count = self._insert_parsed(rows)
            if session_stats:
                self._merge_session_stats(session_id, session_stats)
        return count

    def _insert_parsed(self, rows: Iterable[tuple[int, str, int, Any]]) -> int:
        count = 0
        for request_row, parser, version, data in rows:
            self.db.execute(
                "INSERT OR REPLACE INTO parsed (request_row, parser, version, data)"
                " VALUES (?, ?, ?, ?)",
                (request_row, parser, version, _json(data)),
            )
            count += 1
        return count

    def _delete_session_parsed(self, session_id: int) -> None:
        self.db.execute(
            "DELETE FROM parsed WHERE request_row IN (SELECT q.id FROM requests q"
            " JOIN runs r ON q.run_id = r.id WHERE r.session_id = ?)",
            (session_id,),
        )

    def _merge_session_stats(self, session_id: int, updates: dict[str, Any]) -> None:
        row = self.db.execute("SELECT stats FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            return
        try:
            stats = json.loads(row["stats"]) if row["stats"] else {}
        except ValueError:
            log.warning("session %s has unreadable stats; replacing them", session_id)
            stats = {}
        if not isinstance(stats, dict):
            stats = {}
        stats.update(updates)
        self.db.execute("UPDATE sessions SET stats = ? WHERE id = ?", (_json(stats), session_id))

    def parsed(self, session_id: int, parser: str | None = None) -> list[dict[str, Any]]:
        """Parser output for a session, joined to its request's main columns."""
        where: list[str] = ["r.session_id = ?"]
        args: list[Any] = [session_id]
        if parser:
            where.append("p.parser = ?")
            args.append(parser)
        rows = self.db.execute(
            f"""SELECT p.request_row, p.parser, p.version, p.data, q.vendor, q.category, q.host,
                   q.url, q.status, q.wall_time, q.duration_ms, q.cdp_session_id, q.ad_context
                FROM parsed p JOIN requests q ON q.id = p.request_row JOIN runs r ON r.id = q.run_id
                WHERE {" AND ".join(where)} ORDER BY q.wall_time, q.id""",
            args,
        ).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    # -- retention --------------------------------------------------------------------

    def delete_session(self, session_id: int) -> list[str]:
        """Delete a session and everything captured in it; blobs no other session uses go too.
        Returns the raw recording paths its runs wrote (the caller decides about the files)."""
        runs = "SELECT id FROM runs WHERE session_id = ?"
        rows = f"SELECT id FROM requests WHERE run_id IN ({runs})"
        recordings = [
            r["record_path"]
            for r in self.db.execute(
                "SELECT record_path FROM runs WHERE session_id = ?", (session_id,)
            )
            if r["record_path"]
        ]
        with self.transaction():
            for table in ("parsed", "headers", "bodies"):
                self.db.execute(f"DELETE FROM {table} WHERE request_row IN ({rows})", (session_id,))
            for table in ("requests", "targets", "console", "websocket_frames", "ad_events"):
                self.db.execute(f"DELETE FROM {table} WHERE run_id IN ({runs})", (session_id,))
            self.db.execute("DELETE FROM runs WHERE session_id = ?", (session_id,))
            self.db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self.db.execute(
                "DELETE FROM blobs WHERE sha256 NOT IN"
                " (SELECT blob_sha256 FROM bodies WHERE blob_sha256 IS NOT NULL)"
            )
        return recordings

    def prunable(
        self, older_than: float, *, keep_labelled: bool = True, now: float | None = None
    ) -> list[int]:
        """Sessions that started more than `older_than` seconds ago. Labelled sessions are kept
        unless keep_labelled is False; a session still running (no end) in the last day is
        never pruned."""
        now = now or time.time()
        rows = self.db.execute(
            "SELECT id, label, started_at, ended_at FROM sessions WHERE started_at < ?",
            (now - older_than,),
        ).fetchall()
        return [
            r["id"]
            for r in rows
            if not (keep_labelled and r["label"])
            and not (r["ended_at"] is None and now - r["started_at"] < 86400)
        ]

    def vacuum(self) -> None:
        """Give freed space back to the disk (slow on a big database)."""
        self.db.execute("VACUUM")

    def resolve_session(self, session_id: int | None) -> int | None:
        """The given session, or the newest one."""
        return session_id if session_id is not None else self.latest_session_id()

    def ad_events(
        self,
        session_id: int,
        *,
        library: str | None = None,
        types: Iterable[str] | None = None,
        vendor: str | None = None,
    ) -> list[dict[str, Any]]:
        where: list[str] = ["r.session_id = ?"]
        args: list[Any] = [session_id]
        if library:
            where.append("e.library = ?")
            args.append(library)
        type_list = list(types or ())
        if type_list:
            where.append(f"e.type IN ({','.join('?' * len(type_list))})")
            args.extend(type_list)
        if vendor:
            where.append("e.vendor = ?")
            args.append(vendor)
        rows = self.db.execute(
            f"""SELECT e.* FROM ad_events e JOIN runs r ON r.id = e.run_id
                WHERE {" AND ".join(where)} ORDER BY e.wall_time, e.id""",
            args,
        ).fetchall()
        return [
            {**dict(row), "payload": json.loads(row["payload"]) if row["payload"] else None}
            for row in rows
        ]

    def blob(self, sha256: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM blobs WHERE sha256 = ?", (sha256,)).fetchone()
        if row is None:
            return None
        return {**dict(row), "data": decompress(row["data"], row["codec"])}

    def sessions(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.db.execute(
            """SELECT s.*,
                (SELECT COUNT(*) FROM runs r WHERE r.session_id = s.id) AS runs,
                (SELECT COUNT(*) FROM requests q JOIN runs r ON q.run_id = r.id
                  WHERE r.session_id = s.id) AS requests,
                (SELECT COUNT(*) FROM requests q JOIN runs r ON q.run_id = r.id
                  WHERE r.session_id = s.id AND q.category IS NOT NULL) AS ad_requests,
                (SELECT COUNT(*) FROM console c JOIN runs r ON c.run_id = r.id
                  WHERE r.session_id = s.id AND c.level = 'error') AS console_errors
               FROM sessions s ORDER BY s.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()

    def latest_session_id(self) -> int | None:
        row = self.db.execute("SELECT MAX(id) FROM sessions").fetchone()
        return row[0] if row else None

    def runs(self, session_id: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM runs WHERE session_id = ? ORDER BY id", (session_id,)
        ).fetchall()

    def requests(
        self,
        *,
        session_id: int | None = None,
        vendor: str | None = None,
        category: str | None = None,
        host: str | None = None,
        status: int | None = None,
        since: float | None = None,
        ads_only: bool = False,
        limit: int = 50,
    ) -> list[sqlite3.Row]:
        where, args = ["1=1"], []
        if session_id is not None:
            where.append("r.session_id = ?")
            args.append(session_id)
        if vendor:
            where.append("q.vendor LIKE ?")
            args.append(f"%{vendor}%")
        if category:
            where.append("q.category = ?")
            args.append(category)
        if host:
            where.append("q.host LIKE ?")
            args.append(f"%{host}%")
        if status is not None:
            where.append("q.status = ?")
            args.append(status)
        if since is not None:
            where.append("q.wall_time >= ?")
            args.append(since)
        if ads_only:
            where.append("q.category IS NOT NULL")
        args.append(limit)
        return self.db.execute(
            f"""SELECT q.*, r.session_id,
                  (SELECT COUNT(*) FROM bodies b WHERE b.request_row = q.id
                    AND (b.data IS NOT NULL OR b.blob_sha256 IS NOT NULL)) AS bodies
                FROM requests q JOIN runs r ON q.run_id = r.id
                WHERE {" AND ".join(where)}
                ORDER BY q.wall_time DESC, q.id DESC LIMIT ?""",
            args,
        ).fetchall()

    def bodies(self, request_row: int) -> list[dict[str, Any]]:
        out = []
        for row in self.db.execute(
            "SELECT * FROM bodies WHERE request_row = ? ORDER BY id", (request_row,)
        ):
            item = dict(row)
            if row["data"] is not None:
                item["data"] = decompress(row["data"], row["codec"])
            elif row["blob_sha256"]:
                blob = self.blob(row["blob_sha256"])
                item["data"] = blob["data"] if blob else None
            out.append(item)
        return out

    def run_counts(self, run_id: int) -> dict[str, Any]:
        """Counts comparable with winad.capture.reference.reference_counts."""
        q = "SELECT {} FROM requests WHERE run_id = ? AND kind = 'http' AND partial = 0"
        one = lambda expr: self.db.execute(q.format(expr), (run_id,)).fetchone()[0]  # noqa: E731
        by_type = dict(
            self.db.execute(
                """SELECT COALESCE(t.type, 'browser'), COUNT(*)
                   FROM requests q LEFT JOIN targets t
                     ON t.run_id = q.run_id AND t.cdp_session_id = q.cdp_session_id
                   WHERE q.run_id = ? AND q.kind = 'http' AND q.partial = 0 AND q.hop = 0
                   GROUP BY 1 ORDER BY 1""",
                (run_id,),
            ).fetchall()
        )
        return {
            # One row per hop; hop 0 starts a request. Not DISTINCT request_id: Chromium
            # reuses renderer request IDs for unrelated later requests.
            "requests": one("SUM(hop = 0)") or 0,
            "hops": one("COUNT(*)"),
            "redirects": one("SUM(hop > 0)") or 0,
            "finished": one("SUM(outcome = 'finished')") or 0,
            "failed": one("SUM(outcome = 'failed')") or 0,
            "incomplete": one("SUM(outcome = 'incomplete')") or 0,
            "websockets": self.db.execute(
                "SELECT COUNT(*) FROM requests WHERE run_id = ? AND kind = 'websocket'", (run_id,)
            ).fetchone()[0],
            "requests_by_target_type": by_type,
        }


def _statements(script: str) -> list[str]:
    return [s.strip() for s in script.split(";") if s.strip()]


# What a queued record costs besides its payload (the record object, headers, timings), and what
# an ad event costs (its payload is cut to 64 KB by the collector, and most are a few KB).
ITEM_OVERHEAD = 4 * 1024
AD_EVENT_BYTES = 8 * 1024


def approximate_bytes(kind: str, record: Any) -> int:
    """A cheap size estimate for the writer's memory bound. Bodies, frames and console text
    dominate, so they are counted by length; the rest is a flat amount."""
    if kind == "request":
        return ITEM_OVERHEAD + sum(len(b.data) for b in record.bodies if b.data is not None)
    if kind == "frame":
        return ITEM_OVERHEAD + len(record.payload)
    if kind == "console":
        return ITEM_OVERHEAD + len(record.text)
    if kind == "ad_event":
        return AD_EVENT_BYTES
    return ITEM_OVERHEAD


class StoreWriter:
    """Async front end to a Store running on its own thread."""

    def __init__(
        self,
        path: Path,
        *,
        max_queue: int = 50_000,
        max_bytes: int = 256 * 1024 * 1024,
        batch_size: int = 500,
        flush_interval: float = 0.25,
        codec: str = DEFAULT_CODEC,
        retry_delays: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0),
    ):
        self.path = path
        self.codec = codec
        # Waits between tries of a batch the database refused; each try can also wait
        # the 5 s busy_timeout, so the default gives up after about 45 s.
        self.retry_delays = retry_delays
        self.retries = 0
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.queue: asyncio.Queue[Item | _Marker] = asyncio.Queue(maxsize=max_queue)
        # Bodies dominate, so a count alone lets 50,000 items hold gigabytes. Items count
        # against this from `submit` until their batch is written (or given up on).
        self.max_bytes = max_bytes
        self.queued_bytes = 0
        self.dropped = 0
        self.written = 0
        self.failed = 0
        self.max_depth = 0
        self.max_queued_bytes = 0
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="winad-db")
        self._store: Store | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._store = await self._run(Store, self.path, codec=self.codec)
        self._task = asyncio.create_task(self._loop(), name="winad-db-writer")

    async def _run(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: fn(*args, **kwargs))

    async def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Run a Store method (begin_session, end_run, ...) on the DB thread."""
        assert self._store is not None, "StoreWriter.start() first"
        return await self._run(getattr(self._store, method), *args, **kwargs)

    def submit(self, kind: str, run_id: int, record: Any) -> None:
        """Queue a record without waiting. A full queue, by count or by bytes, drops it and
        counts the drop. A lone record over the byte bound is still taken: dropping it every
        time would lose that kind of record for good."""
        size = approximate_bytes(kind, record)
        if self.queued_bytes and self.queued_bytes + size > self.max_bytes:
            self.dropped += 1
            return
        try:
            self.queue.put_nowait(Item(kind, run_id, record, size))
        except asyncio.QueueFull:
            self.dropped += 1
            return
        self.queued_bytes += size
        self.max_depth = max(self.max_depth, self.queue.qsize())
        self.max_queued_bytes = max(self.max_queued_bytes, self.queued_bytes)

    async def _loop(self) -> None:
        # Markers (flush/stop) travel through the same queue, so everything submitted
        # before one is written before it is honoured. The task is never cancelled while
        # holding a partly collected batch.
        loop = asyncio.get_running_loop()
        while True:
            batch: list[Item] = []
            markers: list[_Marker] = []
            self._take(await self.queue.get(), batch, markers)
            deadline = loop.time() + self.flush_interval
            while len(batch) < self.batch_size and not markers:
                timeout = deadline - loop.time()
                if timeout <= 0:
                    break
                try:
                    item = await asyncio.wait_for(self.queue.get(), timeout)
                except TimeoutError:
                    break
                self._take(item, batch, markers)
            if batch:
                await self._write(batch)
                self.queued_bytes -= sum(item.size for item in batch)
            for marker in markers:
                if not marker.done.done():
                    marker.done.set_result(None)
                if marker.stop:
                    return

    @staticmethod
    def _take(item: Item | _Marker, batch: list[Item], markers: list[_Marker]) -> None:
        if isinstance(item, _Marker):
            markers.append(item)
        else:
            batch.append(item)

    async def _write(self, batch: list[Item]) -> None:
        assert self._store is not None
        failed = len(batch)
        for attempt, delay in enumerate((*self.retry_delays, None), start=1):
            try:
                failed = await self._run(self._store.write_batch, batch)
                break
            except sqlite3.OperationalError as exc:
                # Locked by another writer (a UI delete, `winad analyse`, a VACUUM) or a
                # full disk: the records are fine, so wait and write the batch again.
                if delay is None:
                    log.error(
                        "Batch of %d records not written after %d tries: %s",
                        len(batch), attempt, exc,
                    )  # fmt: skip
                    break
                log.warning("Database busy (%s); retrying batch in %.1fs", exc, delay)
                self.retries += 1
                await asyncio.sleep(delay)
            except Exception:
                log.exception("Batch of %d records could not be written", len(batch))
                break
        self.failed += failed
        self.written += len(batch) - failed

    async def _mark(self, stop: bool) -> None:
        if self._task is None or self._task.done():
            return
        marker = _Marker(asyncio.get_running_loop().create_future(), stop)
        await self.queue.put(marker)
        await marker.done

    async def flush(self) -> None:
        """Wait until everything submitted so far is written."""
        await self._mark(stop=False)

    async def close(self) -> None:
        await self._mark(stop=True)
        if self._task is not None:
            await self._task
        if self._store is not None:
            await self._run(self._store.close)
        self._executor.shutdown(wait=True)

    def stats(self) -> dict[str, Any]:
        return {
            "written": self.written,
            "dropped": self.dropped,
            "failed": self.failed,
            "retries": self.retries,
            "max_queue_depth": self.max_depth,
            "max_queued_bytes": self.max_queued_bytes,
        }
