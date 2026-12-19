"""Read-only access to the session store for the API.

Every request opens its own SQLite connection in read-only mode (`mode=ro`), so the UI can
never write to or migrate the store, and WAL lets it read while a capture writes.

Schema: the UI needs schema v2 (ad context, hook events, parser output, blobs). A v1 store
is not upgraded here (that would be a write); the API answers 409 with a message telling the
user to run any winad command once (opening the store with `Store` migrates it).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from winad.storage.codec import decompress

REQUIRED_SCHEMA = 2
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000


class ApiError(Exception):
    """An error with an HTTP status; app.py turns it into a JSON response."""

    def __init__(self, status: int, message: str, code: str = "error"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


class NotFound(ApiError):
    def __init__(self, message: str):
        super().__init__(404, message, "not_found")


class BadRequest(ApiError):
    def __init__(self, message: str):
        super().__init__(400, message, "bad_request")


def schema_version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


@contextlib.contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    """A read-only connection with `sqlite3.Row` rows. Raises ApiError when there is no
    usable store."""
    if not db_path.exists():
        raise ApiError(
            503, f"No YieldScope database at {db_path} yet. Run a capture first.", "no_database"
        )
    db = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA busy_timeout=5000")
        version = schema_version(db)
        if version < REQUIRED_SCHEMA:
            raise ApiError(
                409,
                f"This database has schema v{version}; the UI needs v{REQUIRED_SCHEMA}. "
                "Run any winad command once (for example `winad sessions`) to upgrade it.",
                "old_schema",
            )
        yield db
    finally:
        db.close()


def resolve_session(db: sqlite3.Connection, value: str | int | None) -> int:
    """A session id from a path or query value; None or "latest" means the newest session."""
    if value is None or value == "" or value == "latest":
        row = db.execute("SELECT MAX(id) FROM sessions").fetchone()
        if row is None or row[0] is None:
            raise NotFound("No sessions in this database yet.")
        return int(row[0])
    try:
        session_id = int(value)
    except (TypeError, ValueError):
        raise BadRequest(f"Not a session id: {value!r}") from None
    if db.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone() is None:
        raise NotFound(f"Session {session_id} not found.")
    return session_id


def loads(value: str | None) -> Any:
    """Decode a JSON column, tolerating NULL and bad JSON (returned as the raw text)."""
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


# -- pagination ----------------------------------------------------------------------------
# Cursors are opaque to clients: base64url of {"o": offset}. Offset paging works with any
# sort order; lists are append-only, so a page never shifts except while a capture is live.


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset}).encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        offset = int(json.loads(base64.urlsafe_b64decode(padded))["o"])
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise BadRequest("Invalid cursor.") from None
    if offset < 0:
        raise BadRequest("Invalid cursor.")
    return offset


def page_params(query: Any, default_limit: int = DEFAULT_LIMIT) -> tuple[int, int]:
    """(limit, offset) from a request's query params (`limit`, `cursor`)."""
    raw = query.get("limit")
    try:
        limit = int(raw) if raw not in (None, "") else default_limit
    except ValueError:
        raise BadRequest("limit must be a number.") from None
    limit = max(1, min(limit, MAX_LIMIT))
    return limit, decode_cursor(query.get("cursor"))


def page(items: list[Any], limit: int, offset: int) -> tuple[list[Any], str | None]:
    """Trim a fetch of limit + 1 rows to a page and give the next cursor (None at the end)."""
    if len(items) > limit:
        return items[:limit], encode_cursor(offset + limit)
    return items, None


# -- bodies --------------------------------------------------------------------------------

TEXT_CAP = 512 * 1024  # characters of a text body sent to the browser
BINARY_CAP = 256 * 1024  # bytes of a binary body sent as base64


def body_data(db: sqlite3.Connection, row: sqlite3.Row) -> bytes | None:
    """A body row's bytes: inline (compressed) or from the blob table."""
    if row["data"] is not None:
        return decompress(row["data"], row["codec"])
    sha = row["blob_sha256"]
    if sha:
        blob = db.execute("SELECT data, codec FROM blobs WHERE sha256 = ?", (sha,)).fetchone()
        if blob is not None:
            return decompress(blob["data"], blob["codec"])
    return None


def body_json(db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """A body for the drawer: decoded text where it is text, base64 where it is binary,
    capped in size. Never interpreted: the UI shows markup as text."""
    mime = row["mime_type"] or ""
    out: dict[str, Any] = {
        "mime_type": row["mime_type"],
        "size": row["size"],
        "sha256": row["sha256"],
        "blob_sha256": row["blob_sha256"],
        "truncated": bool(row["truncated"]),  # cut short at capture time
        "error": row["error"],
        "is_image": mime.startswith("image/"),
        "encoding": "none",
        "text": None,
        "base64": None,
        "clipped": False,  # cut short here for the browser
    }
    try:
        data = body_data(db, row)
    except (RuntimeError, ValueError) as exc:
        out["error"] = out["error"] or f"could not decompress: {exc}"
        return out
    if data is None:
        return out
    text: str | None = None
    if not row["base64"]:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
    if text is not None:
        out["encoding"] = "text"
        out["clipped"] = len(text) > TEXT_CAP
        out["text"] = text[:TEXT_CAP]
    else:
        out["encoding"] = "base64"
        out["clipped"] = len(data) > BINARY_CAP
        out["base64"] = base64.b64encode(data[:BINARY_CAP]).decode("ascii")
    return out
