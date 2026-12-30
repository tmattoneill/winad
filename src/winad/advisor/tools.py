"""The Advisor's tools: read-only questions over one stored session (milestone A1).

Every tool reads the store through a read-only connection and returns plain JSON. The loop
passes each result through `ResultRedactor` before it goes to a model. Tools take an optional
`session`; without it they use the session the question is about.

Adding a tool: write `_name(ctx, **args)`, then add a `Tool` to `TOOLS` with its schema.
"""

from __future__ import annotations

import sqlite3
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from winad.core.classifier import Classifier
from winad.core.outcome import FAILED_SQL

MAX_ROWS = 50
LIST_LIMIT = 12  # list items kept per level when compacting big structures
# Keys of auction structures that only matter to the waterfall drawing.
_AUCTION_DROP = frozenset({"first", "init", "end", "events", "raw", "request", "requests", "row"})


class ToolError(Exception):
    """Bad arguments or nothing to answer with; the message goes back to the model."""


@dataclass
class ToolContext:
    db: sqlite3.Connection
    session_id: int
    classifier: Classifier = field(default_factory=Classifier.load_default)
    reference_index: Path | None = None  # the reference pack; None means the data folder's
    _data: dict[int, Any] = field(default_factory=dict)
    _auctions: dict[int, list[dict[str, Any]]] = field(default_factory=dict)

    @classmethod
    def open(
        cls, db_path: Path, session_id: int, classifier: Classifier | None = None
    ) -> ToolContext:
        from winad.advisor.ask import connect_ro

        return cls(connect_ro(db_path), session_id, classifier or Classifier.load_default())

    def close(self) -> None:
        self.db.close()

    def session(self, value: Any) -> int:
        sid = self.session_id if value is None else int(value)
        if self.db.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone() is None:
            raise ToolError(f"No session {sid}. list_sessions shows the ones there are.")
        return sid

    def data(self, sid: int) -> Any:
        from winad.analysis.checks import SessionData

        if sid not in self._data:
            self._data[sid] = SessionData.from_db(self.db, sid, self.classifier)
        return self._data[sid]

    def auctions(self, sid: int) -> list[dict[str, Any]]:
        from winad.analysis.auctions import stitch_session

        if sid not in self._auctions:
            self._auctions[sid] = stitch_session(self.db, sid, self.classifier)
        return self._auctions[sid]

    def started_at(self, sid: int) -> float:
        row = self.db.execute("SELECT started_at FROM sessions WHERE id = ?", (sid,)).fetchone()
        return float(row[0]) if row else 0.0


def compact(
    node: Any, limit: int = LIST_LIMIT, depth: int = 0, drop: frozenset[str] = frozenset()
) -> Any:
    """Shrink a big structure: lists cut to `limit` items (with a count of the rest),
    nesting cut at depth 6."""
    if depth > 6:
        return "..."
    if isinstance(node, dict):
        return {
            k: compact(v, limit, depth + 1, drop)
            for k, v in node.items()
            if k not in drop and v not in (None, [], {}, "")
        }
    if isinstance(node, list | tuple | set):
        items = list(node)
        out = [compact(v, limit, depth + 1, drop) for v in items[:limit]]
        if len(items) > limit:
            out.append(f"... {len(items) - limit} more")
        return out
    if isinstance(node, float):
        return round(node, 4)
    return node


def _rows(cur: sqlite3.Cursor) -> list[dict[str, Any]]:
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def _host_only(url: str | None) -> str | None:
    """scheme://host/... for a request that isn't ad traffic."""
    if not url:
        return url
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/..." if parts.netloc else "..."


def _limit(value: Any, default: int = 20) -> int:
    return max(1, min(MAX_ROWS, int(value or default)))


# -- tools -----------------------------------------------------------------------------------


def _list_sessions(ctx: ToolContext, limit: int | None = None) -> dict[str, Any]:
    rows = _rows(
        ctx.db.execute(
            """SELECT s.id, s.profile, s.label, s.started_at, s.ended_at,
                      (SELECT COUNT(*) FROM requests q JOIN runs u ON u.id = q.run_id
                       WHERE u.session_id = s.id) AS requests
               FROM sessions s ORDER BY s.id DESC LIMIT ?""",
            (_limit(limit, 10),),
        )
    )
    from winad.advisor.ask import _iso

    for r in rows:
        r["minutes"] = round((r["ended_at"] - r["started_at"]) / 60, 1) if r["ended_at"] else None
        r["still_open"] = r["ended_at"] is None
        r["started_at"], r["ended_at"] = _iso(r["started_at"]), _iso(r["ended_at"])
    return {"current_session": ctx.session_id, "sessions": rows}


def _session_summary(ctx: ToolContext, session: int | None = None) -> dict[str, Any]:
    from winad.advisor.ask import session_context

    return session_context(ctx.db, ctx.session(session))


def _findings(
    ctx: ToolContext,
    session: int | None = None,
    severity: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    from winad.analysis.findings import session_findings

    sid = ctx.session(session)
    result = session_findings(ctx.db, sid, ctx.classifier)
    found = [f for f in result.findings if severity is None or f.severity == severity]
    return {
        "session": sid,
        "total": len(found),
        "by_severity": dict(Counter(f.severity for f in result.findings)),
        "capture_trust": compact(result.trust),
        "findings": [
            compact(
                {
                    "finding": f.id,
                    "severity": f.severity,
                    "title": f.title,
                    "detail": f.detail,
                    "next_action": f.next_action,
                    "confidence": f.confidence,
                    "evidence": f.evidence,
                    "impact": f.impact,
                    "auction": f.auction,
                },
                limit=6,
            )
            for f in found[: _limit(limit)]
        ],
    }


def _list_auctions(
    ctx: ToolContext,
    session: int | None = None,
    filter: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    from winad.analysis.auctions import list_row
    from winad.api.routes.auctions import compile_filter

    sid = ctx.session(session)
    t0 = ctx.started_at(sid)
    rows = [list_row(a) for a in ctx.auctions(sid)]
    match, errors, terms = compile_filter(filter or "", ctx.classifier.resolve)
    matched = [r for r in rows if match(r)]
    items = []
    for r in matched[: _limit(limit)]:
        items.append(
            compact(
                {
                    "id": r["id"],
                    "n": r["n"],
                    "seconds_in": round(r["time"] - t0, 1) if r["time"] else None,
                    "confidence": r["confidence"],
                    "ad_units": [u["code"] or u["gpt_path"] for u in r["ad_units"]],
                    "timeout_ms": r["timeout_ms"],
                    "duration_ms": r["duration_ms"],
                    "asked": r["asked"],
                    "responded": r["responded"],
                    "bids": r["bids"],
                    "timed_out": r["timed_out"],
                    "late": r["late"],
                    "top_bid": r["top_bid"],
                    "winner": r["winner"],
                    "result": r["result"],
                    "gam": r["gam"],
                    "rendered": r["rendered"],
                },
                limit=8,
            )
        )
    return {
        "session": sid,
        "filter": filter or "",
        "filter_errors": [e.as_dict() for e in errors],
        "total": len(matched),
        "all_auctions": len(rows),
        "wins": sum(r["wins"] for r in matched),
        "items": items,
        "note": "Filter fields: bidder: vendor: unit: is:won|timeout|late|rendered|viewable|gam|inferred|hook cpm>N",
    }


def _auction_detail(
    ctx: ToolContext, auction_id: str, session: int | None = None
) -> dict[str, Any]:
    sid = ctx.session(session)
    auctions = ctx.auctions(sid)
    for a in auctions:
        if a["id"] == auction_id or str(a.get("n")) == auction_id:
            out = compact(a, limit=LIST_LIMIT, drop=_AUCTION_DROP)
            t0 = ctx.started_at(sid)
            if a.get("time"):
                out["seconds_in"] = round(a["time"] - t0, 1)
            return {"session": sid, "auction": out}
    raise ToolError(f"No auction {auction_id!r} in session {sid}; list_auctions gives the ids.")


def _search_requests(
    ctx: ToolContext, query: str = "", session: int | None = None, limit: int | None = None
) -> dict[str, Any]:
    from winad.core.query import compile_query

    sid = ctx.session(session)
    compiled = compile_query(query, ctx.classifier.resolve)
    base = f"FROM requests q JOIN runs u ON u.id = q.run_id WHERE u.session_id = ? AND ({compiled.where})"
    args = [sid, *compiled.params]
    total = ctx.db.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
    by = {
        name: {
            str(k): n
            for k, n in ctx.db.execute(
                f"SELECT {expr}, COUNT(*) {base} GROUP BY 1 ORDER BY 2 DESC LIMIT 10", args
            ).fetchall()
        }
        for name, expr in (
            ("by_vendor", "COALESCE(q.vendor, 'unclassified')"),
            ("by_host", "q.host"),
            ("by_status", "COALESCE(CAST(q.status AS TEXT), q.outcome, 'none')"),
        )
    }
    failed = ctx.db.execute(f"SELECT COUNT(*) {base} AND {FAILED_SQL}", args).fetchone()[0]
    t0 = ctx.started_at(sid)
    rows = _rows(
        ctx.db.execute(
            f"""SELECT q.wall_time, q.method, q.url, q.vendor, q.category, q.resource_type,
                       q.status, q.outcome, q.error_text, q.duration_ms {base}
                ORDER BY q.wall_time, q.id LIMIT ?""",
            [*args, _limit(limit)],
        )
    )
    for r in rows:
        r["seconds_in"] = round(r.pop("wall_time") - t0, 2) if r.get("wall_time") else None
        if not r["vendor"]:
            # The app's own traffic: its paths name the user's games, follows and the like.
            r["url"] = _host_only(r["url"])
        if r["duration_ms"] is not None:
            r["duration_ms"] = round(r["duration_ms"])
    return {
        "session": sid,
        "query": query,
        "query_errors": [e.as_dict() for e in compiled.errors],
        "total": total,
        "failed": failed,
        **by,
        "first_rows": [compact(r) for r in rows],
        "note": "Query fields: vendor: bidder: cat: host: path: method: status: type: ms>N is:failed|declined|adctx|bid; -term negates",
    }


def _prebid_info(ctx: ToolContext, session: int | None = None) -> dict[str, Any]:
    from winad.analysis.checks import hook_counts

    sid = ctx.session(session)
    versions = _rows(
        ctx.db.execute(
            """SELECT e.library, e.library_version AS version, COUNT(DISTINCT e.instance) AS instances,
                      COUNT(*) AS events
               FROM ad_events e JOIN runs u ON u.id = e.run_id
               WHERE u.session_id = ? GROUP BY 1, 2 ORDER BY 1, 2""",
            (sid,),
        )
    )
    config_row = ctx.db.execute(
        """SELECT e.payload FROM ad_events e JOIN runs u ON u.id = e.run_id
           WHERE u.session_id = ? AND e.library = 'prebid' AND e.type = 'instance'
           ORDER BY e.wall_time DESC, e.id DESC LIMIT 1""",
        (sid,),
    ).fetchone()
    config = None
    if config_row and config_row[0]:
        import json

        try:
            config = (json.loads(config_row[0]) or {}).get("data")
        except ValueError:
            config = None
    auctions = ctx.auctions(sid)
    timeouts = Counter(a.get("timeout_ms") for a in auctions if a.get("timeout_ms"))
    counts = {name: c.as_counts() for name, c in sorted(hook_counts(ctx.data(sid)).items())}
    return {
        "session": sid,
        "libraries": versions,
        "prebid_config": compact(config, limit=20) if config else None,
        "auction_timeouts_ms": {str(k): n for k, n in timeouts.most_common()},
        "auctions": {
            "total": len(auctions),
            "hook": sum(a.get("confidence") == "hook" for a in auctions),
            "inferred": sum(a.get("confidence") == "inferred" for a in auctions),
        },
        "bidders_by_vendor": {
            v: {k.removeprefix("hook_"): n for k, n in c.items() if n} for v, c in counts.items()
        },
    }


def _vendor_activity(ctx: ToolContext, name: str, session: int | None = None) -> dict[str, Any]:
    from winad.analysis.checks import vendor

    sid = ctx.session(session)
    names = ctx.classifier.resolve(name)
    if not names:
        close = [v for v in ctx.classifier.vendors() if name.lower()[:4] in v.lower()][:10]
        raise ToolError(
            f"No vendor matches {name!r}. Try part of a name or a Prebid bidder code."
            + (f" Close: {', '.join(close)}." if close else "")
        )
    data = ctx.data(sid)
    out = []
    for n in names[:3]:
        rules = [r for r in ctx.classifier.rules if r.vendor == n]
        out.append(
            {
                "rules": {
                    "category": rules[0].category if rules else None,
                    "host_suffix": sorted({h for r in rules for h in r.host_suffix}),
                    "host_contains": sorted({h for r in rules for h in r.host_contains}),
                    "path_contains": sorted({p for r in rules for p in r.path_contains}),
                    "bidder_codes": sorted(
                        c for c, v in ctx.classifier.bidder_codes.items() if v == n
                    ),
                },
                "activity": compact(vendor(data, n), limit=8),
            }
        )
    return {"session": sid, "query": name, "matches": names, "vendors": out}


def _classify_host(ctx: ToolContext, host: str, session: int | None = None) -> dict[str, Any]:
    sid = ctx.session(session)
    host = host.strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    if not host:
        raise ToolError("Give a host name, such as c.amazon-adsystem.com.")
    m = ctx.classifier.classify(f"https://{host}/")
    seen = _rows(
        ctx.db.execute(
            f"""SELECT q.vendor, q.category, COUNT(*) AS requests, SUM({FAILED_SQL}) AS failed
                FROM requests q JOIN runs u ON u.id = q.run_id
                WHERE u.session_id = ? AND q.host = ? GROUP BY 1, 2""",
            (sid, host),
        )
    )
    return {
        "session": sid,
        "host": host,
        "rule": {"vendor": m.vendor, "category": m.category} if m else None,
        "ignored": ctx.classifier.is_ignored(host),
        "in_session": seen,
        "note": "The rule shown is for the host's root path; some vendors are told apart by path.",
    }


def _spread(values: list[float]) -> dict[str, Any]:
    return {
        "count": len(values),
        "min": min(values),
        "median": round(statistics.median(values), 4),
        "mean": round(statistics.fmean(values), 4),
        "max": max(values),
    }


def _floors(
    ctx: ToolContext,
    session: int | None = None,
    vendor: str | None = None,
    ad_unit: str | None = None,
) -> dict[str, Any]:
    sid = ctx.session(session)
    data = ctx.data(sid)
    wanted = set(ctx.classifier.resolve(vendor)) if vendor else None
    if vendor and not wanted:
        raise ToolError(f"No vendor matches {vendor!r}.")
    unit_filter = ad_unit.strip().lower() if ad_unit else None

    # Which ad unit each Prebid bidId was for, and the floors module's own verdict on bids.
    unit_of: dict[str, str] = {}
    module: dict[str, list[dict[str, Any]]] = {}
    for e in data.events:
        if e.get("library") != "prebid":
            continue
        d = (e.get("payload") or {}).get("data") or {}
        if not isinstance(d, dict):
            continue
        if e["type"] == "bidRequested":
            for x in d.get("bids") or []:
                if isinstance(x, dict) and x.get("bidId") and x.get("adUnitCode"):
                    unit_of[str(x["bidId"])] = str(x["adUnitCode"])
        elif e["type"] == "bidResponse" and isinstance(d.get("floor"), dict):
            floor = d["floor"]
            unit = e.get("ad_unit") or d.get("adUnitCode")
            priced = isinstance(floor.get("value"), int | float)
            if unit and priced and (wanted is None or (e.get("vendor") or "?") in wanted):
                module.setdefault(str(unit), []).append(floor)

    per: dict[str, list[float]] = {}
    requests: Counter[str] = Counter()
    units: dict[tuple[str, str], dict[str, Any]] = {}
    has_imp_floors = False
    unplaced = 0
    for p in data.p("bid_request"):
        v = p["vendor"] or "?"
        if wanted is not None and v not in wanted:
            continue
        requests[v] += 1
        floors = [f for f in p["data"].get("floors") or [] if isinstance(f, int | float)]
        if floors:
            per.setdefault(v, []).extend(floors)
        has_imp_floors = has_imp_floors or "imp_floors" in p["data"]
        for imp in p["data"].get("imp_floors") or []:
            floor = imp.get("floor")
            if not isinstance(floor, int | float):
                continue
            if imp.get("id") and str(imp["id"]) in unit_of:
                key = (unit_of[str(imp["id"])], "Prebid ad unit code")
            elif imp.get("tagid"):
                key = (str(imp["tagid"]), "imp tagid")
            else:
                unplaced += 1
                continue
            u = units.setdefault(key, {"values": [], "vendors": {}, "cur": Counter()})
            u["values"].append(floor)
            u["vendors"].setdefault(v, []).append(floor)
            u["cur"][imp.get("cur") or "not stated"] += 1

    vendors_out = []
    for v, n in requests.most_common():
        values = per.get(v, [])
        vendors_out.append(
            {
                "vendor": v,
                "bid_requests": n,
                "floor_values_seen": len(values),
                "min": min(values) if values else None,
                "median": round(statistics.median(values), 4) if values else None,
                "max": max(values) if values else None,
                "distinct": sorted(set(values))[:10],
            }
        )

    def keep(name: str) -> bool:
        return unit_filter is None or unit_filter in name.lower()

    units_out = []
    for (name, named_by), u in sorted(units.items(), key=lambda kv: -len(kv[1]["values"])):
        if not keep(name):
            continue
        units_out.append(
            {
                "ad_unit": name,
                "named_by": named_by,
                "bid_request_floors": _spread(u["values"]),
                "currencies": dict(u["cur"].most_common()),
                "by_vendor": {
                    v: {"count": len(vals), "median": round(statistics.median(vals), 4)}
                    for v, vals in sorted(u["vendors"].items(), key=lambda kv: -len(kv[1]))[:8]
                },
            }
        )
    module_out = []
    for name, found in sorted(module.items(), key=lambda kv: -len(kv[1])):
        if not keep(name):
            continue
        rules = Counter(str(f["rule"]) for f in found if f.get("rule"))
        module_out.append(
            {
                "ad_unit": name,
                "floors_on_bids": _spread([float(f["value"]) for f in found]),
                "currencies": dict(Counter(f.get("currency") or "not stated" for f in found)),
                "rules": dict(rules.most_common(5)),
            }
        )
    notes = [
        "bid_request_floors are what bidders were sent (imp.bidfloor in OpenRTB bid requests), "
        "placed on an ad unit by the Prebid bidId in imp.id, else by imp.tagid, which is the "
        "bidder's own placement name. Bidders with their own request format are in `vendors` "
        "only.",
        "prebid_floors_module is the floor Prebid's price floors module checked each bid "
        "against; it is empty when the module is off or the capture predates this hook field.",
    ]
    if requests and not has_imp_floors:
        notes.append(
            "This session was analysed before floors were kept per ad unit: run "
            "`winad analyse` on it, then ask again."
        )
    return {
        "session": sid,
        "ad_units": units_out[:MAX_ROWS],
        "prebid_floors_module": module_out[:MAX_ROWS],
        "vendors": vendors_out,
        "floors_with_no_ad_unit": unplaced,
        "note": " ".join(notes),
    }


def _ids_and_consent(ctx: ToolContext, session: int | None = None) -> dict[str, Any]:
    from winad.analysis.checks import ids

    sid = ctx.session(session)
    data = ctx.data(sid)
    result = ids(data)
    gam = data.p("gam_request")
    consent: Counter[str] = Counter()
    for p in gam:
        d = p["data"]
        for k, v in (d.get("consent") or {}).items():
            consent[f"{k}={v}"] += 1
        consent["has_gdpr_consent"] += int(bool(d.get("has_gdpr_consent")))
        consent["has_gpp"] += int(bool(d.get("has_gpp")))
    return {
        "session": sid,
        "id_sources_share_of_bid_requests": result["overall"],
        "providers": result["providers"],
        "bidders": compact(result["bidders"], limit=15),
        "gam_requests": len(gam),
        "gam_consent_signals": dict(consent.most_common()),
        "note": "Shares are of bid requests carrying each ID source. ID values are never shown.",
    }


def _top(counter: Counter[Any], n: int = 6) -> dict[str, int]:
    return {str(k): c for k, c in counter.most_common(n)}


def _key_values(found: dict[str, Counter[str]], only: str | None, keys: int = 25) -> dict[str, Any]:
    """Key-values as {key: [[value, times seen], ...]}: the commonest values of each key, or
    every value (up to MAX_ROWS) of the one key asked for.

    A value is never a dict key: the redactor reads values, not keys, and a publisher can put
    an identifier in a key-value. As a list item under its key's name, a value under `ppid`
    or `uid` becomes a token and the rest go through the text pass."""

    def values(counter: Counter[str], n: int) -> list[list[Any]]:
        return [[value, seen] for value, seen in counter.most_common(n)]

    if only is not None:
        return {k: values(c, MAX_ROWS) for k, c in found.items() if k.lower() == only}
    ranked = sorted(found.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
    out: dict[str, Any] = {k: values(c, 5) for k, c in ranked[:keys]}
    if len(ranked) > keys:
        out["more_keys_not_shown"] = len(ranked) - keys
    return out


def _ad_server(
    ctx: ToolContext,
    session: int | None = None,
    ad_unit: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    sid = ctx.session(session)
    data = ctx.data(sid)
    unit_filter = ad_unit.strip().lower() if ad_unit else None
    only_key = key.strip().lower() if key else None

    def keep(name: str | None) -> bool:
        return unit_filter is None or (name is not None and unit_filter in name.lower())

    def unit(name: str | None) -> dict[str, Any]:
        return units.setdefault(
            name or "(no ad unit)",
            {
                "requests": 0, "sizes": Counter(), "kv": {}, "renders": 0, "empty": 0,
                "google_fill": 0, "viewable": 0, "render_sizes": Counter(), "items": {},
                "hb_bidder": Counter(),
            },
        )  # fmt: skip

    units: dict[str, dict[str, Any]] = {}
    requests = data.p("gam_request")
    kinds: Counter[str] = Counter()
    privacy: Counter[str] = Counter()
    consent: Counter[str] = Counter()
    video: dict[str, Counter[str]] = {}
    page_kv: dict[str, Counter[str]] = {}
    params: Counter[str] = Counter()
    signals: Counter[str] = Counter()
    failed = 0
    old_parser = False
    for p in requests:
        d = p["data"]
        kinds[d.get("kind") or "?"] += 1
        failed += int(p["status"] is None or p["status"] >= 400)
        old_parser = old_parser or "params" not in d
        for flag in d.get("privacy") or []:
            privacy[flag] += 1
        for k, v in (d.get("consent") or {}).items():
            consent[f"{k}={v}"] += 1
        for name, field_name in (
            ("gdpr_consent_string", "has_gdpr_consent"), ("additional_consent", "has_addtl_consent"),
            ("gpp_string", "has_gpp"), ("ppid", "has_ppid"), ("secure_signals", "has_secure_signals"),
        ):  # fmt: skip
            signals[name] += int(bool(d.get(field_name)))
        signals["single_request"] += int(bool(d.get("single_request")))
        for k, v in (d.get("video") or {}).items():
            video.setdefault(k, Counter())[str(v)] += 1
        for k, v in (d.get("page_targeting") or {}).items():
            page_kv.setdefault(k, Counter())[str(v)] += 1
        params.update(d.get("params") or [])
        for slot in d.get("slots") or []:
            if not keep(slot.get("ad_unit")):
                continue
            u = unit(slot.get("ad_unit"))
            u["requests"] += 1
            u["sizes"].update(slot.get("sizes") or [])
            for k, v in (slot.get("targeting") or {}).items():
                u["kv"].setdefault(k, Counter())[str(v)] += 1

    # What GAM's response headers say was served, per slot of each request.
    served: Counter[str] = Counter()
    for p in data.p("gam_response"):
        for item in (p["data"].get("served") or {}).get("line_item_ids") or []:
            if item is None:
                served["unreadable"] += 1
            elif item > 0:
                served["line_item"] += 1
            else:
                served[f"no_reservation_line_item ({item})"] += 1

    hooks = 0
    for e in data.events:
        if e.get("library") != "gpt" or not keep(e.get("ad_unit")):
            continue
        d = (e.get("payload") or {}).get("data") or {}
        if e["type"] == "impressionViewable":
            unit(e.get("ad_unit"))["viewable"] += 1
        if e["type"] != "slotRenderEnded":
            continue
        hooks += 1
        u = unit(e.get("ad_unit"))
        u["renders"] += 1
        if d.get("isEmpty"):
            u["empty"] += 1
            continue
        u["google_fill"] += int(bool(d.get("isBackfill")))
        if d.get("size"):
            u["render_sizes"][str(d["size"])] += 1
        for bidder in (d.get("hb") or {}).get("hb_bidder") or []:
            u["hb_bidder"][str(bidder)] += 1
        item_id = d.get("lineItemId") or d.get("sourceAgnosticLineItemId")
        if item_id:
            item = u["items"].setdefault(
                item_id,
                {"line_item_id": item_id, "order_id": d.get("campaignId"),
                 "advertiser_id": d.get("advertiserId"), "renders": 0, "creatives": Counter(),
                 "yield_groups": Counter()},
            )  # fmt: skip
            item["renders"] += 1
            if d.get("creativeId") or d.get("sourceAgnosticCreativeId"):
                item["creatives"][d.get("creativeId") or d.get("sourceAgnosticCreativeId")] += 1
            for group in d.get("yieldGroupIds") or []:
                item["yield_groups"][group] += 1

    units_out = []
    for name, u in sorted(units.items(), key=lambda kv: -(kv[1]["requests"] + kv[1]["renders"])):
        filled = u["renders"] - u["empty"]
        items = sorted(u["items"].values(), key=lambda i: -i["renders"])
        units_out.append(
            compact(
                {
                    "ad_unit": name,
                    "requested": u["requests"],
                    "sizes_requested": _top(u["sizes"], 8),
                    "rendered": u["renders"],
                    "filled": filled,
                    "empty": u["empty"],
                    "filled_by_google_demand": u["google_fill"],
                    "viewable": u["viewable"],
                    "sizes_rendered": _top(u["render_sizes"], 6),
                    "prebid_bidder_at_render": _top(u["hb_bidder"], 6),
                    "line_items": [
                        {
                            **{
                                k: v for k, v in i.items() if k not in ("creatives", "yield_groups")
                            },
                            "creative_ids": _top(i["creatives"], 5),
                            "yield_group_ids": _top(i["yield_groups"], 5),
                        }
                        for i in items[:10]
                    ],
                    "line_items_in_all": len(items),
                    "key_values": _key_values(u["kv"], only_key),
                },
                limit=30,
            )  # fmt: skip
        )
    notes = [
        "requested, sizes and key_values come from /gampad/ads requests; rendered, filled, "
        "line items, orders, advertisers and creatives from GPT's slotRenderEnded (hooks). "
        "filled_by_google_demand is GPT's isBackfill: AdX, AdSense or Open Bidding, with no "
        "line item id. A line item id is not a name: names live in GAM.",
        "served_per_slot is from GAM's google-lineitem-id response header, one value per slot.",
    ]
    if requests and old_parser:
        notes.append(
            "This session was analysed before the GAM parser kept privacy flags, video settings "
            "and response headers: run `winad analyse` on it, then ask again."
        )
    if requests and not hooks:
        notes.append("No GPT render events in this session: the hooks saw nothing, or it predates them.")  # fmt: skip
    total = len(requests)
    return {
        "session": sid,
        "requests": {"total": total, **dict(kinds), "failed": failed,
                     "single_request_architecture": signals.pop("single_request", 0)},
        "signals_on_requests": dict(signals),
        "privacy_flags": dict(privacy),
        "consent_signals": dict(consent.most_common()),
        "served_per_slot": dict(served),
        "ad_units": units_out[:MAX_ROWS],
        "page_key_values": _key_values(page_kv, only_key) if unit_filter is None else {},
        "video_settings": {k: _top(c, 6) for k, c in sorted(video.items())},
        "request_parameters_seen": sorted(params)[:200] if only_key is None else [],
        "note": " ".join(notes),
    }  # fmt: skip


def _reference_search(
    ctx: ToolContext, query: str, source: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    from winad.advisor import reference

    try:
        return reference.search(
            query, source=source, limit=int(limit or 5), index=ctx.reference_index
        )
    except reference.ReferenceError as e:
        raise ToolError(str(e)) from e


# -- registry ---------------------------------------------------------------------------------

SESSION = {"type": "integer", "description": "Session id (default: the session being asked about)"}
LIMIT = {"type": "integer", "description": f"Rows to return, 1-{MAX_ROWS} (default 20)"}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict[str, dict[str, Any]]
    handler: Callable[..., dict[str, Any]]
    required: tuple[str, ...] = ()
    # Public reference text, not captured data: the loop scrubs it lightly instead of
    # tokenising every ID-like run. A public tool must never echo its arguments back, since
    # those may hold values the redactor swapped back in.
    public: bool = False

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": self.properties,
                "required": list(self.required),
                "additionalProperties": False,
            },
        }


TOOLS: tuple[Tool, ...] = (
    Tool("list_sessions", "Recent capture sessions: id, app profile, start time, length, request count.",
         {"limit": LIMIT}, _list_sessions),
    Tool("session_summary", "Aggregate summary of a session: requests, ad requests, failures, ad library versions, Prebid event counts, bidders, vendors by request count.",
         {"session": SESSION}, _session_summary),
    Tool("findings", "WinAd's ranked findings for a session (problems and insights), with evidence, impact and the suggested next step, plus how far the capture can be trusted.",
         {"session": SESSION, "severity": {"type": "string", "enum": ["critical", "warn", "info", "insight"]}, "limit": LIMIT},
         _findings),
    Tool("list_auctions", "Prebid auctions in a session (from hooks, or inferred from traffic), newest last, with an optional filter such as 'bidder:amazon is:timeout' or 'cpm>1'.",
         {"session": SESSION, "filter": {"type": "string", "description": "Auctions filter: bidder: vendor: unit: is:won|timeout|late|rendered|viewable|gam|inferred|hook cpm>N"}, "limit": LIMIT},
         _list_auctions),
    Tool("auction_detail", "One auction in full: ad units, each bidder's request, bids, outcome and timing, Prebid Server calls, GAM targeting and notes.",
         {"auction_id": {"type": "string", "description": "Auction id from list_auctions, or its number n"}, "session": SESSION},
         _auction_detail, ("auction_id",)),
    Tool("search_requests", "Network requests matching a query (the Requests screen's language), with totals by vendor, host and status, and the first rows. Example queries: 'host:amazon-adsystem', 'vendor:magnite is:failed', 'cat:ssp ms>1000', 'is:bid'.",
         {"query": {"type": "string", "description": "vendor: bidder: cat: host: path: method: status: type: ms>N is:failed|declined|adctx|bid; -term negates; empty for all"}, "session": SESSION, "limit": LIMIT},
         _search_requests),
    Tool("prebid_info", "Prebid.js and GPT versions and instances, the Prebid config WinAd saw (timeouts, price granularity, consent and user ID modules, s2s), auction timeouts, and per-bidder hook counts.",
         {"session": SESSION}, _prebid_info),
    Tool("vendor_activity", "Everything one vendor did in a session (direct bid requests, Prebid hook counts, Prebid Server seat, buying through others, syncs) with a verdict, plus the vendor's WinAd rules (hosts, bidder codes). Takes a vendor name or a bidder code.",
         {"name": {"type": "string", "description": "Vendor name or bidder code, e.g. amazon, ix, Magnite"}, "session": SESSION},
         _vendor_activity, ("name",)),
    Tool("classify_host", "Which vendor and category WinAd's rules give a host, and that host's requests in the session.",
         {"host": {"type": "string"}, "session": SESSION}, _classify_host, ("host",)),
    Tool("floors", "Price floors: per ad unit, the floors bidders were sent (count, min, median, mean, max, by vendor) and the floors Prebid's price floors module checked bids against; and per vendor, every floor seen in its bid requests.",
         {"session": SESSION, "vendor": {"type": "string", "description": "Only this vendor (name or bidder code)"},
          "ad_unit": {"type": "string", "description": "Only ad units whose name contains this"}},
         _floors),
    Tool("ids_and_consent", "Which user ID sources (ID5, RampID, UID2, ...) bid requests carried, overall and per bidder, and the consent signals GAM requests carried. Never ID values.",
         {"session": SESSION}, _ids_and_consent),
    Tool("ad_server", "Google Ad Manager in a session: per ad unit, what was requested (sizes, key-values), what rendered (filled, empty, filled by Google's own demand, viewable) and which line items, orders, advertisers and creatives served; plus page key-values, privacy flags, consent and identity signals on the requests, video ad settings, and the name of every request parameter seen.",
         {"session": SESSION, "ad_unit": {"type": "string", "description": "Only ad units whose path contains this"},
          "key": {"type": "string", "description": "List every value of this one key-value key, e.g. hb_pb"}},
         _ad_server),
    Tool("reference_search", "Search the reference pack: Prebid docs, Prebid.js source (bid adapters, ID and RTD modules), Prebid Server (Go and Java) bidder info and params, the OpenRTB, TCF, GPP and VAST specifications, Google Publisher Tag's API reference and samples (source gpt), IMA SDK samples, WinAd's own glossary and price names (source winad), and the user's own notes. Returns passages with their source, path, ref and a link. Use it for how something works, what a bidder param or config setting means, which endpoint an adapter calls, or what a spec field means. It knows nothing about the session.",
         {"query": {"type": "string", "description": "A few key words, e.g. 'rubicon bid adapter params', 'bidderTimeout', 'userSync filterSettings', 'imp.bidfloor'"},
          "source": {"type": "string", "enum": ["prebid-docs", "prebid.js", "prebid-server", "prebid-server-java", "openrtb", "tcf", "gpp", "gpt", "gpt-samples", "ima-samples", "vast", "winad", "notes"], "description": "Only this source (default: all)"},
          "limit": {"type": "integer", "description": "Passages to return, 1-10 (default 5)"}},
         _reference_search, ("query",), public=True),
)  # fmt: skip
BY_NAME = {t.name: t for t in TOOLS}


def schemas() -> list[dict[str, Any]]:
    return [t.schema() for t in TOOLS]


def _check_args(tool: Tool, args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise ToolError("Arguments must be a JSON object.")
    unknown = set(args) - set(tool.properties)
    if unknown:
        raise ToolError(f"Unknown arguments: {', '.join(sorted(unknown))}.")
    for name in tool.required:
        if args.get(name) in (None, ""):
            raise ToolError(f"{name} is required.")
    out: dict[str, Any] = {}
    for name, value in args.items():
        if value is None:
            continue
        spec = tool.properties[name]
        kind = spec.get("type")
        if kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int | str):
                raise ToolError(f"{name} must be a whole number.")
            try:
                value = int(value)
            except ValueError:
                raise ToolError(f"{name} must be a whole number.") from None
        elif kind == "string":
            if not isinstance(value, str | int | float) or isinstance(value, bool):
                raise ToolError(f"{name} must be text.")
            value = str(value)[:500]
        if "enum" in spec and value not in spec["enum"]:
            raise ToolError(f"{name} must be one of {', '.join(spec['enum'])}.")
        out[name] = value
    return out


def run(ctx: ToolContext, name: str, args: Any) -> dict[str, Any]:
    """Run a tool. Raises ToolError for anything the model can fix."""
    tool = BY_NAME.get(name)
    if tool is None:
        raise ToolError(f"No tool {name!r}. Tools: {', '.join(BY_NAME)}.")
    return tool.handler(ctx, **_check_args(tool, args))
