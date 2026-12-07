"""Console entries for the UI: levels, message grouping, vendor attribution and request links.

Read-only helpers for `api/routes/console.py`.

Levels. CDP reports many console types; the UI shows four buckets:

    error     error, assert (console API), exceptions, Log entries at "error"
    warning   warning, warn
    verbose   debug, verbose, startGroup, startGroupCollapsed, endGroup, clear
    info      everything else (log, info, dir, table, trace, timeEnd, count, ...)

Request links. A Log entry from the network source carries `network_request_id`; it resolves to
the `requests` row with that request id in the same run (request ids are reused, so the latest
chain that started before the message, last hop). Messages without one, such as Chrome's CORS
error ("Access to fetch at 'URL' from origin ... has been blocked by CORS policy"), link by the
URL they quote: the latest request in the same run with exactly that URL that started before
the message. `link` says which rule matched.

Grouping. Repeats of one message group together: the first line of the text is normalised
(URL query strings and fragments dropped, UUIDs, long hex strings and numbers replaced) and
keyed with the level bucket and the attributed vendor, so "Failed to load resource" splits per
vendor. Each group is attributed to a vendor from, in order: its linked request's vendor, the
URL in the message, the stack frames, the entry's own URL (rules.yaml via the classifier).

Filter (`q`), a console subset of the filter language (spec section 6):

    free text            text, source URL, vendor or linked request URL contains it
    vendor:X  bidder:X   attributed vendor (bidder codes and names resolve as in requests)
    level:X              error, warning (warn), info, verbose (debug); commas OR
    is:error is:warning  shorthand for level:
    is:linked            has a linked request
    is:adctx             logged by an ad page target, or attributed to an ad vendor
    is:exception         an uncaught exception
    source:X             CDP source: console-api, javascript, network, security, rendering...
    host:X               host of the linked request or of the URL in the message
    -term                negates any term; a,b ORs values within a field

Unknown fields and bad values come back in `errors`, never silently ignored.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from winad.api.store import loads
from winad.core import outcome
from winad.core.classifier import Classifier
from winad.core.query import QueryError, tokenize

BUCKETS = ("error", "warning", "info", "verbose")
_ERROR = {"error", "assert"}
_WARNING = {"warning", "warn"}
_VERBOSE = {"debug", "verbose", "startgroup", "startgroupcollapsed", "endgroup", "clear"}
LEVEL_ALIASES = {
    "error": "error",
    "errors": "error",
    "err": "error",
    "warning": "warning",
    "warnings": "warning",
    "warn": "warning",
    "info": "info",
    "log": "info",
    "verbose": "verbose",
    "debug": "verbose",
}
FIELDS = ("vendor", "bidder", "level", "is", "source", "host")
IS_VALUES = ("error", "warning", "linked", "adctx", "exception")
MAX_ROWS = 200_000  # console rows read for one call (a 2-hour soak has ~4k)
LINK_SLACK_S = 2.0  # a request may start this long after the message that names it


def bucket(kind: str | None, level: str | None) -> str:
    if kind == "exception":
        return "error"
    lv = (level or "").lower()
    if lv in _ERROR:
        return "error"
    if lv in _WARNING:
        return "warning"
    if lv in _VERBOSE:
        return "verbose"
    return "info"


# -- normalisation ---------------------------------------------------------------------------

_URL_TAIL = re.compile(r"(https?://[^\s'\"<>()?#]+)[?#][^\s'\"<>()]*")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{8,}\b", re.I)
_NUM = re.compile(r"\d+(?:\.\d+)?")
_SPACE = re.compile(r"\s+")
_QUOTED_URL = re.compile(r"""(?:at|resource|URL|url)\s+['"](https?://[^'"\s]+)['"]""")
_ANY_URL = re.compile(r"https?://[^\s'\"<>()]+")
KEY_CHARS = 300


def first_line(text: str | None) -> str:
    return (text or "").strip().split("\n", 1)[0].strip()


def normalise(text: str | None) -> str:
    """The message shape repeats share: first line, URL queries dropped, ids and numbers
    replaced. "Access to fetch at 'https://x/a?pid=1' ..." -> "Access to fetch at
    'https://x/a?…' ..."."""
    line = first_line(text)
    line = _URL_TAIL.sub(r"\1?…", line)
    line = _UUID.sub("<id>", line)
    line = _HEX.sub("<hex>", line)
    line = _NUM.sub("<n>", line)
    return _SPACE.sub(" ", line)[:KEY_CHARS]


def message_url(text: str | None) -> str | None:
    """The URL a browser message is about ("Access to fetch at 'URL'"), else the first URL."""
    if not text:
        return None
    m = _QUOTED_URL.search(text)
    if m:
        return m.group(1)
    m = _ANY_URL.search(first_line(text))
    return m.group(0).rstrip(".,;:'\"") if m else None


def group_key(level_bucket: str, vendor: str | None, norm: str) -> str:
    raw = f"{level_bucket}\x1f{vendor or ''}\x1f{norm}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _host(url: str | None) -> str | None:
    if not url:
        return None
    try:
        return (urlsplit(url).hostname or "").lower() or None
    except ValueError:
        return None


def _path(url: str | None) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    return parts.path or "/"


# -- loading -----------------------------------------------------------------------------------


@dataclass
class Entry:
    row: dict[str, Any]
    bucket: str
    norm: str
    msg_url: str | None
    stack: Any
    target: dict[str, Any] | None = None
    request: dict[str, Any] | None = None
    link: str | None = None
    vendor: str | None = None
    category: str | None = None
    ad_context: bool = False
    key: str = ""

    def as_dict(self) -> dict[str, Any]:
        r = self.row
        return {
            "id": r["id"],
            "run_id": r["run_id"],
            "kind": r["kind"],
            "level": r["level"],
            "bucket": self.bucket,
            "source": r["source"],
            "text": r["text"],
            "url": r["url"],
            "line": r["line"],
            "col": r["col"],
            "stack": self.stack,
            "wall_time": r["wall_time"],
            "truncated": bool(r["truncated"]),
            "network_request_id": r["network_request_id"],
            "target": self.target,
            "vendor": self.vendor,
            "category": self.category,
            "ad_context": self.ad_context,
            "request": self.request,
            "link": self.link,
            "group": self.key,
        }


def _chunks(items: list[Any], n: int = 500) -> Iterable[list[Any]]:
    for i in range(0, len(items), n):
        yield items[i : i + n]


_REQ_COLS = """id, run_id, request_id, seq, hop, wall_time, method, url, host, vendor, category,
    status, outcome, canceled, error_text, cors_error, resource_type"""


def _request_json(r: sqlite3.Row) -> dict[str, Any]:
    failed = outcome.is_failed(r["outcome"], r["status"], r["canceled"])
    cors = loads(r["cors_error"])
    return {
        "row": r["id"],
        "method": r["method"],
        "url": r["url"],
        "host": r["host"],
        "path": _path(r["url"]),
        "status": r["status"],
        "failed": failed,
        "canceled": bool(r["canceled"]),
        "error_text": r["error_text"],
        "cors_error": cors.get("corsError") if isinstance(cors, dict) else cors,
        "vendor": r["vendor"],
        "category": r["category"],
        "resource_type": r["resource_type"],
    }


def _pick(cands: list[sqlite3.Row], t: float | None) -> sqlite3.Row | None:
    """The latest candidate that started before the message (with a little slack), last hop
    first; otherwise the earliest one."""
    if not cands:
        return None
    if t is None:
        return max(cands, key=lambda r: (r["seq"], r["id"]))
    before = [r for r in cands if r["wall_time"] is not None and r["wall_time"] <= t + LINK_SLACK_S]
    if before:
        return max(before, key=lambda r: (r["wall_time"], r["seq"]))
    return min(cands, key=lambda r: (r["wall_time"] or 0, r["seq"]))


def _resolve_links(db: sqlite3.Connection, entries: list[Entry]) -> None:
    by_run_id: dict[int, set[str]] = {}
    by_run_url: dict[int, set[str]] = {}
    for e in entries:
        run = e.row["run_id"]
        if e.row["network_request_id"]:
            by_run_id.setdefault(run, set()).add(e.row["network_request_id"])
        elif e.msg_url or (e.row["source"] == "network" and e.row["url"]):
            by_run_url.setdefault(run, set()).add(e.msg_url or e.row["url"])
    rid_rows: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for run, ids in by_run_id.items():
        for chunk in _chunks(sorted(ids)):
            marks = ",".join("?" * len(chunk))
            for r in db.execute(
                f"SELECT {_REQ_COLS} FROM requests WHERE run_id = ? AND request_id IN ({marks})",
                (run, *chunk),
            ):
                rid_rows.setdefault((run, r["request_id"]), []).append(r)
    url_rows: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for run, urls in by_run_url.items():
        for chunk in _chunks(sorted(urls)):
            marks = ",".join("?" * len(chunk))
            for r in db.execute(
                f"SELECT {_REQ_COLS} FROM requests WHERE run_id = ? AND url IN ({marks})",
                (run, *chunk),
            ):
                url_rows.setdefault((run, r["url"]), []).append(r)
    for e in entries:
        run, t = e.row["run_id"], e.row["wall_time"]
        picked: sqlite3.Row | None = None
        if e.row["network_request_id"]:
            picked = _pick(rid_rows.get((run, e.row["network_request_id"]), []), t)
            e.link = "network_request_id" if picked is not None else None
        else:
            url = e.msg_url or (e.row["url"] if e.row["source"] == "network" else None)
            if url:
                picked = _pick(url_rows.get((run, url), []), t)
                e.link = "url" if picked is not None else None
        if picked is not None:
            e.request = _request_json(picked)


def _stack_urls(stack: Any) -> list[str]:
    frames = stack if isinstance(stack, list) else []
    return [f["url"] for f in frames if isinstance(f, dict) and isinstance(f.get("url"), str)]


def _attribute(e: Entry, classify: Callable[[str], Any]) -> None:
    if e.request and e.request.get("vendor"):
        e.vendor, e.category = e.request["vendor"], e.request.get("category")
        return
    candidates = [e.msg_url, *_stack_urls(e.stack), e.row["url"]]
    for url in candidates:
        if not url:
            continue
        match = classify(url)
        if match is not None:
            e.vendor, e.category = match.vendor, match.category
            return


def load_entries(
    db: sqlite3.Connection, session_id: int, classifier: Classifier, run: int | None = None
) -> list[Entry]:
    where = "u.session_id = ?"
    args: list[Any] = [session_id]
    if run is not None:
        where += " AND c.run_id = ?"
        args.append(run)
    rows = db.execute(
        f"""SELECT c.id, c.run_id, c.cdp_session_id, c.kind, c.level, c.source, c.text, c.url,
                   c.line, c.col, c.stack, c.network_request_id, c.wall_time, c.truncated
            FROM console c JOIN runs u ON u.id = c.run_id
            WHERE {where} ORDER BY c.wall_time IS NULL, c.wall_time, c.id LIMIT ?""",
        (*args, MAX_ROWS),
    ).fetchall()
    targets: dict[tuple[int, str], dict[str, Any]] = {}
    adctx: set[tuple[int, str]] = set()
    runs = sorted({r["run_id"] for r in rows})
    for chunk in _chunks(runs):
        marks = ",".join("?" * len(chunk))
        for t in db.execute(
            f"SELECT run_id, cdp_session_id, type, url, title FROM targets WHERE run_id IN ({marks})",
            chunk,
        ):
            targets[(t["run_id"], t["cdp_session_id"])] = {
                "type": t["type"],
                "url": t["url"],
                "title": t["title"],
            }
        for a in db.execute(
            f"""SELECT DISTINCT run_id, cdp_session_id FROM requests
                WHERE run_id IN ({marks}) AND ad_context = 1 AND cdp_session_id IS NOT NULL""",
            chunk,
        ):
            adctx.add((a["run_id"], a["cdp_session_id"]))
    entries: list[Entry] = []
    for r in rows:
        d = dict(r)
        e = Entry(
            row=d,
            bucket=bucket(d["kind"], d["level"]),
            norm=normalise(d["text"]),
            msg_url=message_url(d["text"]),
            stack=loads(d["stack"]),
        )
        key = (d["run_id"], d["cdp_session_id"])
        target = targets.get(key)
        in_adctx = key in adctx
        if target is not None:
            e.target = {**target, "ad_context": in_adctx}
        e.ad_context = in_adctx
        entries.append(e)
    _resolve_links(db, entries)
    memo: dict[str, Any] = {}  # the same few script and page URLs repeat thousands of times

    def classify(url: str) -> Any:
        if url not in memo:
            memo[url] = classifier.classify(url)
        return memo[url]

    for e in entries:
        _attribute(e, classify)
        if e.vendor:
            e.ad_context = True
        e.key = group_key(e.bucket, e.vendor, e.norm)
    return entries


# -- filtering ---------------------------------------------------------------------------------

_TERM = re.compile(r"^(?P<neg>-?)(?P<field>[a-z_]+):(?P<value>.*)$", re.S)


@dataclass
class ConsoleFilter:
    predicates: list[Callable[[Entry], bool]] = field(default_factory=list)
    errors: list[QueryError] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)

    def __call__(self, e: Entry) -> bool:
        return all(p(e) for p in self.predicates)


def _contains(hay: str | None, needle: str) -> bool:
    return bool(hay) and needle in (hay or "").lower()


def compile_console_query(
    q: str | None, resolve_vendor: Callable[[str], list[str]] | None = None
) -> ConsoleFilter:
    out = ConsoleFilter()
    if not q or not q.strip():
        return out
    for token in tokenize(q):
        if not token or token == "-":
            continue
        m = _TERM.match(token)
        if m and not m.group("value").startswith("//"):
            negate = m.group("neg") == "-"
            name, raw = m.group("field"), m.group("value")
            if name not in FIELDS:
                out.errors.append(QueryError(token, f"unknown field {name!r} for the console"))
                continue
            values = [v for v in raw.split(",") if v]
            if not values:
                out.errors.append(QueryError(token, f"{name} needs a value"))
                continue
            try:
                preds = [_field_pred(name, v, resolve_vendor) for v in values]
            except ValueError as exc:
                out.errors.append(QueryError(token, str(exc)))
                continue
        else:
            negate = token.startswith("-") and len(token) > 1
            needle = (token[1:] if negate else token).lower()
            preds = [_text_pred(needle)]

        def any_of(e: Entry, preds: list[Callable[[Entry], bool]] = preds) -> bool:
            return any(p(e) for p in preds)

        if negate:
            out.predicates.append(lambda e, f=any_of: not f(e))
        else:
            out.predicates.append(any_of)
        out.terms.append(token)
    return out


def _text_pred(needle: str) -> Callable[[Entry], bool]:
    def pred(e: Entry) -> bool:
        return (
            _contains(e.row["text"], needle)
            or _contains(e.row["url"], needle)
            or _contains(e.vendor, needle)
            or _contains((e.request or {}).get("url"), needle)
        )

    return pred


def _field_pred(
    name: str, value: str, resolve_vendor: Callable[[str], list[str]] | None
) -> Callable[[Entry], bool]:
    v = value.lower()
    if name in ("vendor", "bidder"):
        names = {n.lower() for n in (resolve_vendor(value) if resolve_vendor else [])}
        return lambda e: bool(e.vendor) and (v in e.vendor.lower() or e.vendor.lower() in names)
    if name == "level":
        b = LEVEL_ALIASES.get(v)
        if b is None:
            raise ValueError(f"level takes {', '.join(BUCKETS)}, not {value!r}")
        return lambda e: e.bucket == b
    if name == "source":
        return lambda e: (e.row["source"] or "").lower() == v or (e.row["kind"] or "") == v
    if name == "host":
        return lambda e: (
            _contains((e.request or {}).get("host"), v) or _contains(_host(e.msg_url), v)
        )
    # is:
    if v in ("error", "warning", "warn"):
        b = LEVEL_ALIASES[v]
        return lambda e: e.bucket == b
    if v == "linked":
        return lambda e: e.request is not None
    if v == "adctx":
        return lambda e: e.ad_context
    if v == "exception":
        return lambda e: e.row["kind"] == "exception"
    raise ValueError(f"is: takes {', '.join(IS_VALUES)} for the console, not {value!r}")


# -- grouping ----------------------------------------------------------------------------------

_RANK = {"error": 0, "warning": 1, "info": 2, "verbose": 3}
HIST_BINS = 40
LINKED_SHOWN = 8


def histogram(times: Iterable[float | None], start: float, end: float, bins: int) -> list[int]:
    out = [0] * bins
    span = max(end - start, 1e-6)
    for t in times:
        if t is None:
            continue
        i = int((t - start) / span * bins)
        out[min(max(i, 0), bins - 1)] += 1
    return out


def group_entries(
    entries: list[Entry], start: float, end: float, order: str = "vendor"
) -> list[dict[str, Any]]:
    groups: dict[str, list[Entry]] = {}
    for e in entries:
        groups.setdefault(e.key, []).append(e)
    out: list[dict[str, Any]] = []
    for key, items in groups.items():
        first = items[0]
        levels = Counter(e.bucket for e in items)
        level = min(levels, key=lambda b: _RANK[b])
        times = [e.row["wall_time"] for e in items if e.row["wall_time"] is not None]
        linked: dict[tuple[str, str, str], dict[str, Any]] = {}
        for e in items:
            r = e.request
            if r is None:
                continue
            state = (
                f"CORS {r['cors_error']}"
                if r["cors_error"]
                else (str(r["status"]) if r["status"] else ("failed" if r["failed"] else "–"))
            )
            k = (r["method"] or "", f"{r['host'] or ''}{r['path']}", state)
            slot = linked.setdefault(
                k,
                {
                    "method": r["method"],
                    "host": r["host"],
                    "path": r["path"],
                    "state": state,
                    "failed": r["failed"],
                    "count": 0,
                    "row": r["row"],
                },
            )
            slot["count"] += 1
        targets = Counter(_target_label(e) for e in items)
        out.append(
            {
                "key": key,
                "level": level,
                "levels": dict(levels),
                "count": len(items),
                "message": first_line(first.row["text"]),
                "text": first.row["text"],
                "normalised": first.norm,
                "vendor": first.vendor,
                "category": first.category,
                "ad_context": any(e.ad_context for e in items),
                "sources": sorted({e.row["source"] or e.row["kind"] for e in items}),
                "kinds": sorted({e.row["kind"] for e in items}),
                "target": targets.most_common(1)[0][0] if targets else None,
                "url": first.row["url"],
                "stack": first.stack,
                "first_seen": min(times) if times else None,
                "last_seen": max(times) if times else None,
                "linked": sum(1 for e in items if e.request is not None),
                # Counted over every linked request, not just the slots listed below.
                "failed_linked": sum(
                    1 for e in items if e.request is not None and e.request["failed"]
                ),
                "requests": sorted(linked.values(), key=lambda s: -s["count"])[:LINKED_SHOWN],
                "histogram": histogram(times, start, end, HIST_BINS),
                "first_entry": first.row["id"],
            }
        )
    if order == "count":
        out.sort(key=lambda g: (-g["count"], g["first_seen"] or 0))
    else:
        out.sort(key=lambda g: (_vendor_rank(g), -g["count"], g["first_seen"] or 0))
    return out


def _vendor_rank(g: dict[str, Any]) -> int:
    """Ad-vendor errors first, then ad-vendor warnings, then the rest."""
    if g["vendor"] and g["level"] == "error":
        return 0
    if g["vendor"] and g["level"] == "warning":
        return 1
    return 2


def _target_label(e: Entry) -> str:
    t = e.target
    if t is None:
        return "unknown"
    kind = t.get("type") or "target"
    if kind == "page" and t.get("ad_context"):
        return "ad page"
    return kind
