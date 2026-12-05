"""The filter language (spec section 6), compiled to SQL over the `requests` table.

One parser for every list endpoint. The browser sends the query string as typed; this module
turns it into a WHERE fragment over the table alias `q` plus a parameter list. Values are
always bound as parameters, never put into the SQL text.

Phase I fields:

    free text            URL, vendor or host contains the text ("quoted text" keeps spaces)
    vendor:X  bidder:X   vendor name contains X, or X is a bidder code / vendor / buyer name
    cat:X                category (cat:none for unclassified traffic)
    host:X               host contains X; with * it is a glob over the whole host
    path:X               URL path (and query) starts with X; * is a wildcard
    method:X             HTTP method
    status:X             status code; 2xx, 4xx ... for a class; status:none for no response
    type:X               CDP resource type (XHR, Fetch, Script, Image ...)
    ms>N  ms<N           duration in ms (also >= and <=)
    is:failed            HTTP error, blocked or network error (winad.core.outcome)
    is:declined          refused for legal reasons (HTTP 451): an answer, not a failure
    is:adctx             made by an ad page (ad context)
    is:bid               a parsed bid request
    -term                negates any term
    a,b                  commas OR values within one field

Terms AND together. Unknown fields, unsupported operators and bad values are returned in
`errors` and left out of the SQL; they are never silently ignored.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from winad.core import outcome

FIELDS = (
    "vendor",
    "bidder",
    "cat",
    "host",
    "path",
    "method",
    "status",
    "type",
    "ms",
    "is",
)
IS_VALUES = ("failed", "declined", "adctx", "bid")
_COMPARISON_FIELDS = ("ms",)

# A field term: optional "-", a lower-case name, then an operator. "https://..." is not one.
_TERM = re.compile(r"^(?P<neg>-?)(?P<field>[a-z_]+)(?P<op>:|>=|<=|>|<)(?P<value>.*)$", re.S)
_STATUS_CLASS = re.compile(r"^([1-5])xx$", re.I)

# The URL path (and query) of q.url: everything from the first "/" after "scheme://".
_REST = "substr(q.url, instr(q.url, '://') + 3)"
PATH_SQL = (
    f"(CASE WHEN instr({_REST}, '/') > 0 THEN substr({_REST}, instr({_REST}, '/')) ELSE '/' END)"
)


@dataclass(frozen=True)
class QueryError:
    term: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {"term": self.term, "reason": self.reason}


@dataclass
class Compiled:
    where: str = "1=1"
    params: list[Any] = field(default_factory=list)
    errors: list[QueryError] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)  # the terms that were applied


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _glob(text: str) -> str:
    """A user glob (* wildcard) as a LIKE pattern with ESCAPE '\\'."""
    return "%".join(_like_escape(part) for part in text.split("*"))


def _contains(text: str) -> str:
    return f"%{_glob(text)}%"


def tokenize(q: str) -> list[str]:
    """Split on whitespace, keeping "quoted text" (also inside a term: buyer:"a b") together."""
    lexer = shlex.shlex(q, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    try:
        return list(lexer)
    except ValueError:  # unbalanced quote: treat the rest literally
        return [t.replace('"', "") for t in q.split()]


class _Compiler:
    def __init__(self, resolve_vendor: Callable[[str], list[str]] | None):
        self.resolve_vendor = resolve_vendor
        self.params: list[Any] = []

    # Each builder returns (sql, params) or raises ValueError with a reason.

    def free_text(self, value: str) -> tuple[str, list[Any]]:
        pattern = _contains(value)
        return (
            "(q.url LIKE ? ESCAPE '\\' OR q.vendor LIKE ? ESCAPE '\\' OR q.host LIKE ? ESCAPE '\\')",
            [pattern, pattern, pattern],
        )

    def vendor(self, value: str) -> tuple[str, list[Any]]:
        names = [] if "*" in value else (self.resolve_vendor(value) if self.resolve_vendor else [])
        pattern = _glob(value) if "*" in value else _contains(value)
        if names:
            marks = ",".join("?" * len(names))
            return f"(q.vendor LIKE ? ESCAPE '\\' OR q.vendor IN ({marks}))", [pattern, *names]
        return "q.vendor LIKE ? ESCAPE '\\'", [pattern]

    def cat(self, value: str) -> tuple[str, list[Any]]:
        if value.lower() in ("none", "null"):
            return "q.category IS NULL", []
        return "q.category = ? COLLATE NOCASE", [value]

    def host(self, value: str) -> tuple[str, list[Any]]:
        pattern = _glob(value) if "*" in value else _contains(value)
        return "q.host LIKE ? ESCAPE '\\'", [pattern]

    def path(self, value: str) -> tuple[str, list[Any]]:
        if not value.startswith(("/", "*")):
            value = "/" + value
        return f"{PATH_SQL} LIKE ? ESCAPE '\\'", [_glob(value) + "%"]

    def method(self, value: str) -> tuple[str, list[Any]]:
        return "q.method = ?", [value.upper()]

    def status(self, value: str) -> tuple[str, list[Any]]:
        if value.lower() in ("none", "null", "0"):
            return "(q.status IS NULL OR q.status = 0)", []
        m = _STATUS_CLASS.match(value)
        if m:
            low = int(m.group(1)) * 100
            return "q.status BETWEEN ? AND ?", [low, low + 99]
        if value.isdigit():
            return "q.status = ?", [int(value)]
        raise ValueError(f"status needs a code or a class like 4xx, not {value!r}")

    def type(self, value: str) -> tuple[str, list[Any]]:
        if value.lower() in ("websocket", "ws"):
            return "(q.kind = 'websocket' OR q.resource_type = 'WebSocket')", []
        return "q.resource_type = ? COLLATE NOCASE", [value]

    def is_(self, value: str) -> tuple[str, list[Any]]:
        v = value.lower()
        if v == "failed":
            return outcome.FAILED_SQL, []
        if v == "declined":
            return outcome.DECLINED_SQL, []
        if v == "adctx":
            return "q.ad_context = 1", []
        if v == "bid":
            return (
                "EXISTS (SELECT 1 FROM parsed p WHERE p.request_row = q.id"
                " AND p.parser = 'bid_request')",
                [],
            )
        raise ValueError(f"is: takes {', '.join(IS_VALUES)} in this version, not {value!r}")

    def ms(self, op: str, value: str) -> tuple[str, list[Any]]:
        try:
            number = float(value)
        except ValueError:
            raise ValueError(f"ms needs a number, not {value!r}") from None
        return f"q.duration_ms {op} ?", [number]


def compile_query(
    q: str | None, resolve_vendor: Callable[[str], list[str]] | None = None
) -> Compiled:
    """Compile a query string. `resolve_vendor` maps a bidder code or name to vendor names
    (normally `Classifier.resolve`)."""
    out = Compiled()
    if not q or not q.strip():
        return out
    c = _Compiler(resolve_vendor)
    clauses: list[str] = []
    for token in tokenize(q):
        if not token or token == "-":
            continue
        m = _TERM.match(token)
        negate = False
        if m and not m.group("value").startswith("//"):
            negate = m.group("neg") == "-"
            name, op, raw = m.group("field"), m.group("op"), m.group("value")
            if name not in FIELDS:
                out.errors.append(QueryError(token, f"unknown field {name!r}"))
                continue
            if op != ":" and name not in _COMPARISON_FIELDS:
                out.errors.append(QueryError(token, f"{name} does not take {op}"))
                continue
            if op == ":" and name in _COMPARISON_FIELDS:
                out.errors.append(QueryError(token, f"use {name}>N or {name}<N"))
                continue
            values = [v for v in raw.split(",") if v != ""] if op == ":" else [raw]
            if not values:
                out.errors.append(QueryError(token, f"{name} needs a value"))
                continue
            parts: list[str] = []
            params: list[Any] = []
            try:
                for value in values:
                    if name in _COMPARISON_FIELDS:
                        sql, p = c.ms(op, value)
                    elif name in ("vendor", "bidder"):
                        sql, p = c.vendor(value)
                    elif name == "is":
                        sql, p = c.is_(value)
                    else:
                        builders = {
                            "cat": c.cat, "host": c.host, "path": c.path, "method": c.method,
                            "status": c.status, "type": c.type,
                        }  # fmt: skip
                        sql, p = builders[name](value)
                    parts.append(sql)
                    params.extend(p)
            except ValueError as exc:
                out.errors.append(QueryError(token, str(exc)))
                continue
            clause = parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"
        else:
            if token.startswith("-") and len(token) > 1:
                negate, token_value = True, token[1:]
            else:
                token_value = token
            clause, params = c.free_text(token_value)
        if negate:
            # NULL-safe: a row whose column is NULL does not match the term, so it survives "-".
            clause = f"NOT COALESCE({clause}, 0)"
        clauses.append(clause)
        out.params.extend(params)
        out.terms.append(token)
    if clauses:
        out.where = " AND ".join(clauses)
    return out
