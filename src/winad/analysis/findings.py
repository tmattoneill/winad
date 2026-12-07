"""The findings engine (spec section 4): ranked, evidence-backed findings for one session.

A finding is a record, not free text: `rule` (stable id), `severity`, `subject`, `title` and
`detail` in plain words with the numbers, `evidence` (counts plus a saved query in the filter
language of core/query.py, run here so the count behind "Open evidence" is the real one),
`impact`, `confidence` (hook, network, inferred) and `next_action`.

Sources:

- Every flag from `checks.flags` becomes (part of) a finding; each finding lists the flag
  messages it came from in `flags`, so nothing `winad check` says is lost.
- New rules the stored data supports today: ID provider failing at source, console errors
  from ad vendors, bids that arrived after the auction closed, capture trust.
- Insights (severity `insight`): highest bid, top advertiser domains, the DSPs buying
  through each SSP.

Computed at request time from a read-only connection (no findings table in UI Phase I).
Money follows spec section 3: bids are bids, wins are Prebid wins, observed value is not
revenue, and value at risk is always labelled as an upper bound.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from winad.analysis import checks
from winad.analysis import ids as ids_mod
from winad.analysis.auctions import price_pairs, stitch_session
from winad.analysis.checks import SessionData
from winad.analysis.ids import provider
from winad.core.classifier import Classifier
from winad.core.money import money
from winad.core.query import compile_query

SEVERITIES = ("critical", "warn", "info", "insight")
_SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}

# Aggregate per-bidder timeout flags into one finding from this many bidders: timeouts across
# most bidders point at the page, the network or the capture, not at one SSP.
TIMEOUT_AGGREGATE_FROM = 4
CONSOLE_MIN_ERRORS = 3
_URL = re.compile(r"https?://[^\s'\"<>()]+")
_NUMBER = re.compile(r"\b\d[\d.,:]*\b")
_HASH_LABEL = re.compile(r"^[0-9a-f]{16,}\.")


# -- the record ------------------------------------------------------------------------------


@dataclass
class Finding:
    rule: str
    severity: str
    subject: str
    title: str
    detail: str
    evidence: dict[str, Any]
    impact: dict[str, Any]
    confidence: str
    next_action: str
    flags: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    # The auction the finding points at (Prebid auction id), for a link to the Auctions screen.
    auction: str | None = None

    @property
    def id(self) -> str:
        return f"{self.rule}:{self.subject}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "rule": self.rule,
            "severity": self.severity,
            "subject": self.subject,
            "title": self.title,
            "detail": self.detail,
            "evidence": self.evidence,
            "impact": self.impact,
            "confidence": self.confidence,
            "next_action": self.next_action,
            "flags": self.flags,
            "items": self.items,
            "auction": self.auction,
        }

    def rank_key(self) -> tuple[float, float, float]:
        """Severity, then impact, then breadth (share of auctions affected)."""
        i = self.impact
        risk = sum(v["value"] for v in i.get("value_at_risk") or [])
        score = (
            risk * 10_000
            + (i.get("auctions_share") or 0) * 100
            + math.log10(1 + (i.get("wasted_requests") or 0)) * 10
            + math.log10(1 + (self.evidence.get("count") or 0))
        )
        return (_SEV_RANK[self.severity], -score, -(i.get("auctions_share") or 0))


# -- helpers ---------------------------------------------------------------------------------


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _names(names: list[str], limit: int = 4) -> str:
    """ "A, B and C" / "A, B, C, D and 5 more"."""
    if len(names) <= 1:
        return "".join(names)
    if len(names) <= limit:
        return ", ".join(names[:-1]) + " and " + names[-1]
    return ", ".join(names[:limit]) + f" and {len(names) - limit} more"


def _pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _quote(value: str) -> str:
    return f'"{value}"' if re.search(r"[\s,]", value) else value


def _risk(values: list[tuple[float | None, str | None]]) -> list[dict[str, Any]]:
    """Value at risk per currency from bid CPMs: CPM / 1000 per impression. An upper bound."""
    by: dict[str, float] = defaultdict(float)
    for cpm, cur in values:
        if cpm:
            by[cur or "?"] += float(cpm) / 1000
    return [
        {"currency": c, "value": round(v, 6), "upper_bound": True}
        for c, v in sorted(by.items(), key=lambda kv: -kv[1])
    ]


class Context:
    """One session, loaded once, plus the evidence-query runner."""

    def __init__(self, db: sqlite3.Connection, session_id: int, classifier: Classifier):
        self.db = db
        self.session_id = session_id
        self.classifier = classifier
        self.data = SessionData.from_db(db, session_id, classifier)
        self.overview = checks.overview(self.data)
        self.rows = {
            r["vendor"]: r for r in self.overview["vendors"] + self.overview["other_vendors"]
        }
        self.flags: list[dict[str, Any]] = self.overview["flags"]
        self.vendor_names = sorted({r["vendor"] for r in self.data.requests if r["vendor"]})
        self.prebid = [e for e in self.data.events if e["library"] == "prebid"]
        self.gpt = [e for e in self.data.events if e["library"] == "gpt"]
        self.auctions = {e["auction_id"] for e in self.prebid if e["type"] == "auctionInit"}

    # The filter language matches vendor:X as "contains X"; exclude longer vendor names that
    # contain this one ("LiveRamp" vs "LiveRamp (Launchpad / Privacy Manager)") so the query
    # returns exactly this vendor's rows.
    def vendor_terms(self, names: list[str]) -> str:
        if not names:
            return ""
        terms = ["vendor:" + ",".join(_quote(n) for n in names)]
        wanted = {n.lower() for n in names}
        for other in self.vendor_names:
            low = other.lower()
            if low not in wanted and any(w in low for w in wanted):
                terms.append("-vendor:" + _quote(other))
        return " ".join(terms)

    def evidence(
        self,
        query: str | None,
        count: int,
        label: str,
        source: str,
        *,
        note: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Evidence with its query compiled and run: `rows` is what "Open evidence" shows,
        `row` the single request when there is exactly one, `exact` whether those rows are
        the `count` the finding states (hook-only counts never are: hook events are not
        request rows, and `note` says what the rows are instead)."""
        out: dict[str, Any] = {
            "count": count,
            "label": label,
            "source": source,
            "query": query,
            "rows": None,
            "row": None,
            "exact": False,
            "note": note,
            "query_errors": [],
            **extra,
        }
        if not query:
            return out
        rows, first, errors = self.run_query(query)
        if rows == 0 and query.startswith("is:bid ") and source in ("hook", "console"):
            # A bidder seen only in the hooks (s2s, or a bid request no parser recognised):
            # show whatever traffic it has rather than an empty list.
            query = query.removeprefix("is:bid ")
            rows, first, errors = self.run_query(query)
            out["query"] = query
        out["query_errors"] = errors
        out["rows"] = rows
        out["row"] = first if rows == 1 else None
        # Hook, console and capture counts are not request rows, so never "exact".
        out["exact"] = not errors and rows == count and "network" in source
        return out

    def run_query(self, query: str) -> tuple[int, int | None, list[dict[str, str]]]:
        """(matching rows in this session, the first row id, query errors)."""
        compiled = compile_query(query, self.classifier.resolve)
        row = self.db.execute(
            f"""SELECT COUNT(*), MIN(q.id) FROM requests q JOIN runs u ON u.id = q.run_id
                WHERE u.session_id = ? AND ({compiled.where})""",
            [self.session_id, *compiled.params],
        ).fetchone()
        return int(row[0]), row[1], [e.as_dict() for e in compiled.errors]


# -- findings from checks.flags ---------------------------------------------------------------


def _from_flags(ctx: Context, provider_failing: set[str]) -> list[Finding]:
    out: list[Finding] = []
    by_rule: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in ctx.flags:
        by_rule[f["rule"]].append(f)

    total_bids = max(
        sum(r["bids"] for r in ctx.overview["vendors"]),
        sum(r["hook_bids"] for r in ctx.overview["vendors"]),
    )

    for f in by_rule.get("bidder.silent", []):
        bidders = f["facts"]["bidders"]
        pure = [b for b in bidders if not b["bought_via_others"]]
        buying = [b for b in bidders if b["bought_via_others"]]
        if pure:
            out.append(_silent(ctx, pure, f, total_bids))
        for b in buying:
            out.append(_silent_direct(ctx, b, f))

    timeouts = by_rule.get("bidder.timeouts", [])
    if len(timeouts) >= TIMEOUT_AGGREGATE_FROM:
        out.append(_timeouts_many(ctx, timeouts))
    else:
        out.extend(_timeout(ctx, f) for f in timeouts)

    for f in by_rule.get("vendor.failing", []):
        if f["topic"] in provider_failing:
            continue  # reported as ids.provider_failing, which carries this flag
        out.append(_failing(ctx, f))

    for f in by_rule.get("bidder.unknown", []):
        host, n = f["facts"]["host"], f["facts"]["requests"]
        out.append(
            Finding(
                "bidder.unknown", "warn", host,
                f"Unknown bidder at {host} receives bid requests",
                f"{_plural(n, 'bid request')} went to {host}, which no rule attributes to a "
                "vendor, so its bids are not credited to anyone.",
                ctx.evidence(f'host:{host} method:POST vendor:"Unknown Prebid bidder"', n,
                             _plural(n, "request"), "network"),
                {"wasted_requests": 0}, "network",
                "Add the host to config/rules.yaml (Rules) so its bids are attributed.",
                flags=[f"{f['topic']}: {f['message']}"],
            )
        )  # fmt: skip

    unclassified = by_rule.get("host.unclassified_post", [])
    if unclassified:
        hosts = [f["facts"]["host"] for f in unclassified]
        n = sum(f["facts"]["requests"] for f in unclassified)
        title = (
            f"Unclassified host {hosts[0]} receives POSTs from the ad page"
            if len(hosts) == 1
            else f"{len(hosts)} unclassified hosts receive POSTs from the ad page"
        )
        out.append(
            Finding(
                "host.unclassified_post", "info", "hosts" if len(hosts) > 1 else hosts[0], title,
                f"{_names(hosts, 5)}: {_plural(n, 'POST')} from ad pages to hosts no rule "
                "knows. Unknown things are recorded, never dropped: classify them so they "
                "count.",
                ctx.evidence(f"host:{','.join(hosts)} cat:none method:POST is:adctx", n,
                             _plural(n, "request"), "network"),
                {}, "network", "Classify the hosts in config/rules.yaml (Rules).",
                flags=[f"{f['topic']}: {f['message']}" for f in unclassified],
                items=[{"host": f["facts"]["host"], "requests": f["facts"]["requests"]}
                       for f in unclassified],
            )
        )  # fmt: skip

    for f in by_rule.get("video.no_gam_request", []):
        offers = f["facts"]["offers"]
        out.append(
            Finding(
                "video.no_gam_request", "info", "video",
                "Video offered to bidders, but no GAM video request",
                f"Video slots were offered in {_plural(offers, 'bid request')}, and no GAM "
                "video (VAST) request was made, so video demand had no ad server call to win.",
                ctx.evidence("is:bid", offers, _plural(offers, "video offer"), "network",
                             note="All bid requests; the video offers are a subset."),
                {}, "network",
                "Check whether video is meant to run through GAM here; if so, confirm the "
                "video ad unit and player setup with the wrapper.",
                flags=[f"{f['topic']}: {f['message']}"],
            )
        )  # fmt: skip

    renders = by_rule.get("render.failed", [])
    if renders:
        out.append(_render_failed(ctx, renders))

    gaps = by_rule.get("ids.missing", [])
    if gaps:
        out.append(_ids_missing(ctx, gaps))

    for f in by_rule.get("capture.hooks_missing", []):
        n = f["facts"]["bid_requests"]
        out.append(
            Finding(
                "capture.hooks_missing", "warn" if n else "info", "hooks",
                "Prebid hooks did not report in this session",
                "No Prebid events came from the page hooks (captured before the hooks existed, "
                "or they did not attach). Auctions, wins, timeouts and observed value need "
                f"them; only the network view ({_plural(n, 'bid request')}) is available.",
                ctx.evidence("is:bid", n, _plural(n, "bid request"), "network"),
                {}, "inferred",
                "Rerun the capture with the current WinAd to get hook-based numbers.",
                flags=[f"{f['topic']}: {f['message']}"],
            )
        )  # fmt: skip
    return out


def _unit(source: str) -> str:
    return "bids requested (hooks)" if source == "hook" else "HTTP bid requests"


def _silent(ctx: Context, bidders: list[dict[str, Any]], f: dict[str, Any], total: int) -> Finding:
    names = [b["vendor"] for b in bidders]
    http = sum(b["http_requests"] for b in bidders)
    hooked = sum(b["asked"] for b in bidders if b["source"] == "hook")
    sources = {b["source"] for b in bidders}
    single = len(bidders) == 1
    b0 = bidders[0]
    title = (
        f"{b0['vendor']} was asked {b0['asked']:,} times and never bid"
        if single
        else f"{len(bidders)} bidders asked, never bid"
    )
    # Hook and network counts have different units: say both, never add them up.
    seen = []
    if http:
        seen.append(_plural(http, "HTTP bid request"))
    if hooked:
        seen.append(f"{hooked:,} bids requested in the Prebid hooks")
    detail = (f"{_names(names, 5)}: " if not single else "") + (
        f"{' and '.join(seen)}, no response with a price in this session."
    )
    if not total:
        detail += " No bidder bid at all."
    asked_bidders = sum(1 for r in ctx.overview["vendors"] if checks.bidder_counts(r)["asked"])
    return Finding(
        "bidder.silent",
        "critical" if not total else "warn",
        b0["vendor"] if single else "bidders",
        title,
        detail,
        ctx.evidence(
            "is:bid " + ctx.vendor_terms(names),
            http,
            f"{http:,} HTTP bid requests" if http else f"{hooked:,} bids requested (hooks)",
            "network" if http else "hook",
            note=None if http else "These bidders were only seen in the Prebid hooks.",
        ),
        {
            "wasted_requests": http,
            "bidders": len(bidders),
            "bidders_share": _pct(len(bidders), asked_bidders),
            "auctions_share": 1.0 if ctx.auctions else None,
        },
        "hook" if "hook" in sources else "network",
        "Confirm the placement and seller IDs with each SSP, or drop them from the wrapper.",
        flags=[f"{f['topic']}: {f['message']}"],
        items=bidders,
    )


def _silent_direct(ctx: Context, b: dict[str, Any], f: dict[str, Any]) -> Finding:
    v = b["vendor"]
    # A bidder with seat bids from Prebid Server is not silent (checks.flags), so its buys
    # here come through other SSPs' creatives.
    return Finding(
        "bidder.silent_direct", "warn", v,
        f"{v} direct path returns nothing",
        f"Asked {b['asked']:,} times ({_unit(b['source'])}) with no bid, yet it bought "
        f"{_plural(b['bought_via_others'], 'impression')} via other SSPs.",
        ctx.evidence("is:bid " + ctx.vendor_terms([v]), b["http_requests"],
                     f"{b['http_requests']:,} requests, 0 bids", "network"),
        {"wasted_requests": b["http_requests"]}, "network",
        f"Ask {v} whether the direct integration is live for this placement.",
        flags=[f"{f['topic']}: {f['message']}"], items=[b],
    )  # fmt: skip


def _timeout_detail(fa: dict[str, Any]) -> str:
    parts = [f"{fa['timeouts']:,} of {fa['requested']:,} bids requested timed out (Prebid hooks)"]
    if fa.get("auctions"):
        parts.append(f"in {fa['timeout_auctions']} of {fa['auctions']} auctions it was in")
    text = ", ".join(parts) + "."
    if fa.get("median_ms") is not None:
        text += f" HTTP bid requests: median {fa['median_ms']:,.0f} ms"
        text += f", p95 {fa['p95_ms']:,.0f} ms." if fa.get("p95_ms") is not None else "."
    if fa.get("late_bids"):
        text += f" {_plural(fa['late_bids'], 'bid')} still arrived after the timeout."
    return text


def _timeout(ctx: Context, f: dict[str, Any]) -> Finding:
    fa = f["facts"]
    v = f["topic"]
    share = fa["timeout_auctions"] / len(ctx.auctions) if ctx.auctions else None
    return Finding(
        "bidder.timeouts",
        "critical" if (fa["pct"] or 0) >= 50 else "warn",
        v,
        f"{v} times out on {fa['pct']:.0f}% of bids requested",
        _timeout_detail(fa),
        ctx.evidence(
            "is:bid " + ctx.vendor_terms([v]), fa["timeouts"],
            f"{fa['timeouts']:,} of {fa['requested']:,}", "hook",
            note="The bidder's HTTP bid requests; the timeouts are Prebid hook events.",
        ),
        {"auctions_affected": fa["timeout_auctions"], "auctions_share": share,
         "latency_ms": fa.get("p95_ms")},
        "hook",
        "Compare the bidder's response time with the Prebid timeout; raise it with the SSP "
        "or move the bidder to Prebid Server.",
        flags=[f"{f['topic']}: {f['message']}"],
    )  # fmt: skip


def _timeouts_many(ctx: Context, flags: list[dict[str, Any]]) -> Finding:
    items = sorted(
        ({"vendor": f["topic"], **f["facts"]} for f in flags),
        key=lambda i: (-(i["pct"] or 0), -i["timeouts"]),
    )
    timeouts = sum(i["timeouts"] for i in items)
    requested = sum(i["requested"] for i in items)
    pct = _pct(timeouts, requested) or 0
    worst = max(i["timeout_auctions"] for i in items)
    share = worst / len(ctx.auctions) if ctx.auctions else None
    names = [i["vendor"] for i in items]
    return Finding(
        "bidder.timeouts",
        "critical" if pct >= 50 else "warn",
        "bidders",
        f"{len(items)} bidders time out on 10% or more of bids requested",
        f"{_names(names, 5)}: {timeouts:,} of {requested:,} bids requested timed out ({pct:.0f}%, "
        "Prebid hooks). Timeouts across many bidders point at the page, the network or a slow "
        "capture rather than one SSP.",
        ctx.evidence(
            "is:bid " + ctx.vendor_terms(names), timeouts, f"{timeouts:,} of {requested:,}",
            "hook", note="These bidders' HTTP bid requests; the timeouts are Prebid hook events.",
        ),
        {"auctions_affected": worst, "auctions_share": share},
        "hook",
        "Check the capture health line first (a slow attach slows every bidder), then the "
        "Prebid timeout against bidder response times.",
        flags=[f"{f['topic']}: {f['message']}" for f in flags],
        items=items,
    )  # fmt: skip


_KIND_WORDS = {
    "http": "HTTP errors",
    "blocked": "blocked by the browser after the server answered (ORB, CORS)",
    "network": "network errors (no response)",
}


def _kinds_text(kinds: dict[str, int]) -> str:
    return "; ".join(
        f"{n:,} {_KIND_WORDS.get(k, k)}" for k, n in sorted(kinds.items(), key=lambda kv: -kv[1])
    )


def _failing(ctx: Context, f: dict[str, Any]) -> Finding:
    fa = f["facts"]
    v = f["topic"]
    kinds: dict[str, int] = fa.get("kinds") or {}
    top = max(kinds, key=lambda k: kinds[k]) if kinds else "http"
    action = {
        "blocked": f"The browser withheld {v}'s responses (ORB/CORS): check its response "
        "headers allow the app origin.",
        "network": f"Network errors: check DNS and connectivity to {v}'s hosts.",
    }.get(top, f"Look at the HTTP errors in the evidence and raise them with {v}.")
    critical = (fa["pct"] or 0) >= 50 and fa.get("category") in (
        "ssp", "prebid_server", "ad_server", "ad_library",
    )  # fmt: skip
    return Finding(
        "vendor.failing", "critical" if critical else "warn", v,
        f"{v}: {fa['failed']:,} of {fa['requests']:,} requests failed",
        f"{fa['pct']:.0f}% failed: {_kinds_text(kinds)}.",
        ctx.evidence(f"{ctx.vendor_terms([v])} is:failed", fa["failed"],
                     f"{fa['failed']:,} of {fa['requests']:,} failed", "network"),
        {"wasted_requests": fa["failed"]}, "network", action,
        flags=[f"{f['topic']}: {f['message']}"], items=[{"kinds": kinds}],
    )  # fmt: skip


def _render_failed(ctx: Context, flags: list[dict[str, Any]]) -> Finding:
    reasons = Counter(str(f["facts"].get("reason") or "unknown reason") for f in flags)
    vendors = sorted({f["facts"].get("vendor") or "?" for f in flags})
    n = len(flags)
    risk = _risk([(f["facts"].get("cpm"), f["facts"].get("currency")) for f in flags])
    return Finding(
        "render.failed", "warn", vendors[0] if len(vendors) == 1 else "renders",
        f"Ad render failed {_plural(n, 'time')}",
        f"Prebid reported a failed render for {_names(vendors)}: "
        + ", ".join(f"{r} ({c})" for r, c in reasons.most_common(3)) + ".",
        ctx.evidence("is:bid " + ctx.vendor_terms([v for v in vendors if v != "?"]), n,
                     _plural(n, "failed render"), "hook",
                     note="The bidders' HTTP bid requests; the failures are Prebid hook events."),
        {"value_at_risk": risk}, "hook",
        "Open the failed renders in Auctions; check the creative and the render path "
        "(safeframe, Prebid Universal Creative).",
        flags=[f"{f['topic']}: {f['message']}" for f in flags],
    )  # fmt: skip


def _ids_missing(ctx: Context, flags: list[dict[str, Any]]) -> Finding:
    items = [f["facts"] for f in flags]
    vendors = [i["vendor"] for i in items]
    n = sum(i["requests"] for i in items)
    common: dict[str, float] = {}
    for i in items:
        common.update(i.get("common") or {})
    missing = sorted({m for i in items for m in i["missing"]})
    shares = ", ".join(f"{k} {v:.0f}%" for k, v in common.items() if k in missing)
    title = (
        f"{vendors[0]} bid requests carry no {_names(items[0]['missing'])}"
        if len(items) == 1
        else f"{_names(vendors, 3)} requests lack common IDs"
    )
    return Finding(
        "ids.missing", "info", vendors[0] if len(items) == 1 else "bidders", title,
        f"{_names(missing)} {'is' if len(missing) == 1 else 'are'} in most bid requests "
        f"({shares} of all bid requests) but under 20% of these bidders' {n:,} requests.",
        ctx.evidence("is:bid " + ctx.vendor_terms(vendors), n, _plural(len(items), "bidder"),
                     "network"),
        {"bidders": len(items)}, "network",
        "Check each adapter passes the user IDs (userId module eids) to that bidder.",
        flags=[f"{f['topic']}: {f['message']}" for f in flags], items=items,
    )  # fmt: skip


# -- new rules ---------------------------------------------------------------------------------


def _console_vendor(ctx: Context, c: sqlite3.Row, by_request: dict[str, str]) -> str | None:
    if c["network_request_id"] and c["network_request_id"] in by_request:
        return by_request[c["network_request_id"]]
    for url in _URL.findall(c["text"] or "")[:2]:
        m = ctx.classifier.classify(url)
        if m:
            return m.vendor
    if c["url"]:
        m = ctx.classifier.classify(c["url"])
        if m:
            return m.vendor
    return None


def _normalise(text: str) -> str:
    """A console message as a grouping key: URLs cut to their host, numbers to N."""
    text = _URL.sub(lambda m: urlsplit(m.group(0)).hostname or "<url>", text or "")
    text = _NUMBER.sub("N", text)
    return " ".join(text.split())[:160]


def console_errors_by_vendor(ctx: Context) -> dict[str, Counter[str]]:
    """Console errors attributed to an ad vendor (through the request they mention, or the
    URL in the message or the script), grouped by normalised message."""
    by_request = {
        r["request_id"]: r["vendor"] for r in ctx.data.requests if r["vendor"] and r["request_id"]
    }
    # Chromium logs "Failed to load resource: ... status of N" for every 4xx/5xx response.
    # Such a line is the request itself seen again, so it follows the request's result: when
    # the request did not fail (a 451 legal decline, say), the line is not an error either.
    failed_ids = {r["request_id"] for r in ctx.data.requests if checks.failure_kind(r)}
    seen_ids = {r["request_id"] for r in ctx.data.requests}
    out: dict[str, Counter[str]] = defaultdict(Counter)
    for c in ctx.db.execute(
        """SELECT c.text, c.url, c.network_request_id, c.source FROM console c
           JOIN runs u ON u.id = c.run_id WHERE u.session_id = ? AND c.level = 'error'""",
        (ctx.session_id,),
    ):
        rid = c["network_request_id"]
        if c["source"] == "network" and rid in seen_ids and rid not in failed_ids:
            continue
        v = _console_vendor(ctx, c, by_request)
        if v:
            out[v][_normalise(c["text"])] += 1
    return out


def _provider_failing(ctx: Context, console: dict[str, Counter[str]]) -> list[Finding]:
    """An ID provider whose own calls fail (CORS blocks on the envelope call, for example).
    Whether its ID still reaches bidders is checked against the bid requests: another
    integration or a stored envelope can supply it, which makes the failure far less severe."""
    out = []
    id_share = checks.ids(ctx.data)["overall"]
    bid_requests = len(ctx.data.p("bid_request"))
    for v, row in ctx.rows.items():
        if row.get("category") != "identity" or row["failed"] < 3:
            continue
        if row["failed"] < 0.25 * row["requests"]:
            continue
        own = [r for r in ctx.data.requests if r["vendor"] == v]
        cors = sum(1 for r in own if r.get("cors_error") and checks.failure_kind(r))
        cors_console = sum(n for m, n in console.get(v, {}).items() if "CORS" in m)
        errors = sum(console.get(v, {}).values())
        hosts = Counter(urlsplit(r["url"]).hostname for r in own if checks.failure_kind(r))
        host = hosts.most_common(1)[0][0] if hosts else None
        pct = _pct(row["failed"], row["requests"]) or 0
        flag = next(
            (f for f in ctx.flags if f["rule"] == "vendor.failing" and f["topic"] == v), None
        )
        detail = f"{row['failed']:,} of {row['requests']:,} requests failed ({pct:.0f}%)"
        if host:
            detail += f", mostly to {host}"
        detail += "."
        if cors:
            detail += f" {_plural(cors, 'request')} blocked by CORS"
            detail += f"; {_plural(errors, 'console error')} from {v}." if errors else "."
        source = ids_mod.VENDOR_SOURCES.get(v)
        share = id_share.get(source) if source else None
        id_name = ids_mod.provider(source) if source else f"IDs from {v}"
        reaching = bool(bid_requests and share and share >= 50)
        if not source or not bid_requests:
            detail += f" {id_name} may not reach bidders in this session."
        elif reaching:
            detail += (
                f" {id_name} still reaches bidders: it is in {share:.0f}% of "
                f"{bid_requests:,} bid requests, so another integration or a stored ID supplies it."
            )
        else:
            detail += (
                f" {id_name} is in only {share or 0:.0f}% of {bid_requests:,} bid requests: "
                "it is unlikely to reach most bidders."
            )
        # The ID still reaching bidders makes the failure informational, however many failed.
        severity = "info" if reaching else ("critical" if pct >= 50 else "warn")
        if reaching:
            action = (
                f"Low impact while {id_name} reaches bidders: check who makes these calls "
                "(the initiator in the evidence) before raising it."
            )
        elif cors:
            action = f"Ask {v} whether the app origin is allowed on its envelope API (CORS)."
        else:
            action = f"Check {v}'s failing requests in the evidence and raise them with {v}."
        out.append(
            Finding(
                "ids.provider_failing", severity, v,
                f"{v} ID calls blocked by CORS" if cors else f"{v} ID calls failing",
                detail,
                ctx.evidence(f"{ctx.vendor_terms([v])} is:failed", row["failed"],
                             f"{row['failed']:,} of {row['requests']:,} failed",
                             "network + console" if errors else "network",
                             console={"errors": errors, "cors": cors_console}),
                {"wasted_requests": row["failed"], "id_share": share}, "network",
                action,
                flags=[f"{flag['topic']}: {flag['message']}"] if flag else [],
                items=[{"kinds": row.get("failed_kinds") or {}, "host": host}],
            )
        )  # fmt: skip
    return out


def _console_errors(
    ctx: Context, console: dict[str, Counter[str]], skip: set[str]
) -> list[Finding]:
    out = []
    for v, messages in console.items():
        n = sum(messages.values())
        if v in skip or n < CONSOLE_MIN_ERRORS:
            continue
        top = messages.most_common(3)
        failed = (ctx.rows.get(v) or {}).get("failed", 0)
        out.append(
            Finding(
                "console.vendor_errors", "warn" if n >= 20 else "info", v,
                f"{v}: {_plural(n, 'console error')}",
                "Most common: " + "; ".join(f"“{m}” ×{c}" for m, c in top),
                ctx.evidence(
                    f"{ctx.vendor_terms([v])}{' is:failed' if failed else ''}", n,
                    _plural(n, "error"), "console",
                    note="The vendor's " + ("failed " if failed else "")
                    + "requests; the messages themselves are on the Console screen.",
                    console={"errors": n, "messages": [{"text": m, "count": c} for m, c in top]},
                ),
                {}, "network",
                "Often the first sign of a broken adapter: read the messages on the Console "
                f"screen and raise them with {v}.",
                items=[{"text": m, "count": c} for m, c in messages.most_common(10)],
            )
        )  # fmt: skip
    return out


def late_bids(ctx: Context) -> list[dict[str, Any]]:
    """Bids that arrived after their auction closed: a bidResponse for a bid that timed
    out, or one received after the auction's auctionEnd."""
    timed_out = {checks.event_bid_key(e) for e in ctx.prebid if e["type"] == "bidTimeout"}
    ended = {
        e["auction_id"]: e["wall_time"]
        for e in ctx.prebid
        if e["type"] == "auctionEnd" and e["auction_id"] and e["wall_time"]
    }
    # An auction with no bidWon has no winner to compare with; treating its winning CPM as 0
    # would make every late bid "higher than the winner".
    winners = {e["auction_id"] for e in ctx.prebid if e["type"] == "bidWon"}
    won: dict[str, float] = {}
    for e in ctx.prebid:
        if e["type"] == "bidWon" and e["cpm"]:
            won[e["auction_id"]] = max(won.get(e["auction_id"], 0.0), float(e["cpm"]))
    out = []
    for e in ctx.prebid:
        if e["type"] != "bidResponse":
            continue
        end = ended.get(e["auction_id"])
        after_end = end is not None and e["wall_time"] is not None and e["wall_time"] > end
        if checks.event_bid_key(e) in timed_out or after_end:
            out.append(
                {
                    "vendor": ctx.data.event_vendor(e),
                    "cpm": e["cpm"],
                    "currency": e["currency"],
                    "ad_unit": e["ad_unit"],
                    "auction_id": e["auction_id"],
                    "late_ms": round((e["wall_time"] - end) * 1000) if after_end and end else None,
                    "winner_recorded": e["auction_id"] in winners,
                    # None when the auction has no priced winner to compare with
                    "beats_winner": (
                        bool(e["cpm"] and e["cpm"] > won[e["auction_id"]])
                        if e["auction_id"] in won
                        else None
                    ),
                }
            )
    return out


def _late_bids(ctx: Context) -> list[Finding]:
    late = late_bids(ctx)
    if not late:
        return []
    late.sort(key=lambda b: -(b["cpm"] or 0))
    b0 = late[0]
    vendors = sorted({b["vendor"] or "?" for b in late})
    risk = _risk([(b["cpm"], b["currency"]) for b in late])
    first = f"{b0['vendor']}"
    if b0["cpm"]:
        first += f", Prebid CPM {money(b0['cpm'], b0['currency'], cpm=True)}"
    if b0["late_ms"]:
        first += f", {b0['late_ms']:,} ms late"
    if b0["beats_winner"]:
        first += ", higher than the bid that won"
    elif not b0["winner_recorded"]:
        first += ", and no winning bid was recorded for that auction"
    auctions = {b["auction_id"] for b in late}
    risk_text = ", ".join(money(r["value"], r["currency"]) for r in risk)
    return [
        Finding(
            "bid.late", "warn", vendors[0] if len(vendors) == 1 else "bidders",
            "Bid arrived after the auction closed" if len(late) == 1
            else f"{len(late)} bids arrived after the auction closed",
            first + "." + (f" Value at risk, upper bound: {risk_text}." if risk else ""),
            ctx.evidence("is:bid " + ctx.vendor_terms([v for v in vendors if v != "?"]),
                         len(late), _plural(len(late), "late bid"), "hook",
                         note="The bidders' HTTP bid requests; the late bids are Prebid hook events."),
            {"value_at_risk": risk, "auctions_affected": len(auctions),
             "auctions_share": len(auctions) / len(ctx.auctions) if ctx.auctions else None},
            "hook",
            "Compare the bidder's response time with the Prebid timeout; raise the timeout or "
            "move the bidder to Prebid Server.",
            items=late[:20],
            auction=b0["auction_id"] or None,
        )
    ]  # fmt: skip


# -- prices: bidder's bid vs Prebid CPM (spec section 3) -----------------------------------------

# A bidder needs this many bids with a bidder's bid beside them before WinAd judges its prices.
PRICE_MIN_PAIRS = 3
# "Steady": this share of its paired bids adjusted, all within this many points of each other.
ADJUSTED_SHARE = 0.8
ADJUSTED_SPREAD_PTS = 2.0
# Unexplained differences on this share of paired bids is a mismatch worth a look.
MISMATCH_SHARE = 0.2


def _price_findings(ctx: Context) -> list[Finding]:
    """Bid adjustments and unexplained price differences, per bidder, from the stitched
    auctions (each hook bid paired with the bid in the bidder's own response)."""
    out = []
    pairs = price_pairs(stitch_session(ctx.db, ctx.session_id, ctx.classifier))
    for code, bids in sorted(pairs.items()):
        if len(bids) < PRICE_MIN_PAIRS:
            continue
        vendor = bids[0]["vendor"]
        if not vendor:
            name = code
        else:
            name = vendor if vendor.lower() == code.lower() else f"{vendor} ({code})"
        adjusted = [b for b in bids if b["price_step"]["kind"] == "adjusted"]
        unclear = [b for b in bids if b["price_step"]["kind"] == "unclear"]
        pcts = sorted(b["price_step"]["pct"] for b in adjusted)
        steady = (
            len(adjusted) >= ADJUSTED_SHARE * len(bids)
            and pcts[-1] - pcts[0] <= ADJUSTED_SPREAD_PTS
            and (pcts[0] > 0) == (pcts[-1] > 0)
        )
        auction_ids = {b["auction_id"] for b in bids}
        items = [
            {"auction_id": b["auction_id"], "ad_unit": b.get("unit"),
             "bidders_bid": b["bidder_bid"]["cpm"], "bidders_currency": b["bidder_bid"]["currency"],
             "prebid_cpm": b["cpm"], "currency": b["currency"], "kind": b["price_step"]["kind"],
             "pct": b["price_step"]["pct"]}
            for b in bids[:20]
        ]  # fmt: skip
        evidence = ctx.evidence(
            "is:bid " + ctx.vendor_terms([vendor]) if vendor else None,
            len(bids), _plural(len(bids), "bid") + " with the bidder's bid beside it", "hook",
            note="The bidder's HTTP bid requests; each bid's two prices are on the Auctions "
            "screen (open the auction, then the bidder's row).",
        )  # fmt: skip
        impact = {"auctions_affected": len(auction_ids),
                  "auctions_share": len(auction_ids) / len(ctx.auctions) if ctx.auctions else None}  # fmt: skip
        if steady:
            median = pcts[len(pcts) // 2]
            lowers = median < 0
            spread = f" (range {pcts[0]:+g}% to {pcts[-1]:+g}%)" if pcts[0] != pcts[-1] else ""
            out.append(Finding(
                "bid.adjusted", "info" if lowers else "warn", code,
                f"Prebid {'lowers' if lowers else 'raises'} {name}'s bids by {abs(median):g}% "
                "before the auction",
                f"On {len(adjusted)} of {len(bids)} bids the Prebid CPM was {abs(median):g}% "
                f"{'below' if lowers else 'above'} the bidder's bid{spread}, in the same currency. "
                "That is a bid adjustment (bidCpmAdjustment). It applies before the auction and "
                "the GAM price bucket, so it changes who wins and what GAM sees. "
                "Neither number is what was paid.",
                evidence, impact, "hook",
                ("Confirm it's intended: lowering a bidder that bids gross to net is normal; "
                 "otherwise it costs this bidder auctions it should win.") if lowers else
                ("Check bidCpmAdjustment for this bidder: raising its bids lets it win at prices "
                 "it did not bid, above what it will pay."),
                items=items, auction=bids[0]["auction_id"],
            ))  # fmt: skip
            continue
        odd = adjusted + unclear
        if len(odd) >= MISMATCH_SHARE * len(bids):
            out.append(Finding(
                "bid.price_mismatch", "warn", code,
                f"{name}: Prebid CPM and the bidder's bid differ with no pattern",
                f"On {len(odd)} of {len(bids)} bids the Prebid CPM differs from the bidder's bid "
                "in its own response"
                + (f", by {pcts[0]:+g}% to {pcts[-1]:+g}%" if pcts else "")
                + (f"; {len(unclear)} name no currency, so a conversion can't be ruled out"
                   if unclear else "")
                + ". A steady bid adjustment would show one percentage; this doesn't.",
                evidence, impact, "hook",
                "Open one of the auctions and compare the bidder's response with the Prebid "
                "CPM; check the bidder's adapter, currency and bidCpmAdjustment.",
                items=items, auction=odd[0]["auction_id"],
            ))  # fmt: skip
    return out


# -- capture health ------------------------------------------------------------------------------


def capture_health(ctx: Context) -> dict[str, Any]:
    """How far to trust the capture: late attaches, partial rows, dropped writes, attach
    pauses, and whether the Prebid hooks reported on every page that ran auctions."""
    late = 0
    pauses: list[dict[str, Any]] = []
    resume_failed = 0
    for r in ctx.db.execute("SELECT stats FROM runs WHERE session_id = ?", (ctx.session_id,)):
        stats = _json(r["stats"])
        late += int(stats.get("late_attaches") or 0)
        if isinstance(stats.get("pauses"), dict):
            pauses.append(stats["pauses"])
        resume_failed += int((stats.get("sessions") or {}).get("resume_failed") or 0)
    late = max(
        late,
        ctx.db.execute(
            "SELECT COUNT(*) FROM targets t JOIN runs u ON u.id = t.run_id"
            " WHERE u.session_id = ? AND t.attached_late = 1",
            (ctx.session_id,),
        ).fetchone()[0],
    )
    srow = ctx.db.execute("SELECT stats FROM sessions WHERE id = ?", (ctx.session_id,)).fetchone()
    writer = _json(srow["stats"] if srow else None).get("writer") or {}
    partial = sum(1 for r in ctx.data.requests if r.get("partial"))
    # A header-bidding page fans out to several bidders; a creative iframe that calls its own
    # SSP (a Criteo ad fetching more ads) sends bid requests to one, and has no Prebid.
    fanout: dict[str, set[str]] = defaultdict(set)
    for p in ctx.data.p("bid_request"):
        if p["cdp_session_id"]:
            fanout[p["cdp_session_id"]].add(p["vendor"] or "?")
    bid_pages = {cs for cs, vendors in fanout.items() if len(vendors) >= 2}
    hooked = {e["cdp_session_id"] for e in ctx.prebid if e.get("cdp_session_id")}
    worst = max(pauses, key=lambda p: p.get("median_ms") or 0) if pauses else {}
    return {
        "late_attaches": late,
        "partial_rows": partial,
        "dropped_writes": int(writer.get("dropped") or 0) + int(writer.get("failed") or 0),
        "pause_median_ms": worst.get("median_ms"),
        "pause_p95_ms": worst.get("p95_ms"),
        "resume_failed": resume_failed,
        "hooks": bool(ctx.prebid),
        "bid_pages": len(bid_pages),
        "bid_pages_without_hooks": len(bid_pages - hooked) if ctx.prebid else len(bid_pages),
    }


def _json(text: str | None) -> dict[str, Any]:
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _capture(ctx: Context, health: dict[str, Any]) -> list[Finding]:
    out = []
    if health["dropped_writes"]:
        n = health["dropped_writes"]
        out.append(Finding(
            "capture.dropped", "critical", "capture", f"{_plural(n, 'record')} lost while writing",
            "The capture writer dropped or failed to store records: every count here is a lower bound.",
            {"count": n, "label": _plural(n, "record"), "source": "capture", "query": None,
             "rows": None, "row": None, "exact": False, "note": None, "query_errors": []},
            {}, "inferred", "Rerun the capture; report the writer stats if it happens again.",
        ))  # fmt: skip
    if health["late_attaches"]:
        n = health["late_attaches"]
        out.append(Finding(
            "capture.late_attach", "warn", "capture", f"WinAd attached late to {_plural(n, 'target')}",
            "Requests a page made before WinAd attached to it are missing from this capture.",
            {"count": n, "label": _plural(n, "target"), "source": "capture", "query": None,
             "rows": None, "row": None, "exact": False, "note": None, "query_errors": []},
            {}, "inferred", "Start the capture before the app opens its ad pages (winad capture launches it).",
        ))  # fmt: skip
    if health["hooks"] and health["bid_pages_without_hooks"]:
        n, of = health["bid_pages_without_hooks"], health["bid_pages"]
        out.append(Finding(
            "capture.hooks_partial", "info", "hooks",
            f"Prebid hooks missing on {n} of {of} pages that sent bid requests",
            "Hook-based numbers (auctions, wins, timeouts) leave those pages out; the network "
            "view still has their requests.",
            {"count": n, "label": f"{n} of {of} pages", "source": "capture", "query": "is:bid",
             "rows": None, "row": None, "exact": False, "note": None, "query_errors": []},
            {}, "inferred", "Check the hook setup for those frames (Capture health).",
        ))  # fmt: skip
    median = health["pause_median_ms"] or 0
    if median >= 1000:
        p95 = health["pause_p95_ms"] or 0
        out.append(Finding(
            "capture.slow_attach", "warn", "capture",
            f"WinAd held new frames for a median {median / 1000:.1f} s while attaching",
            f"Attach pauses: median {median / 1000:.1f} s, p95 {p95 / 1000:.1f} s. Auctions "
            "may have run slower than they would without WinAd, which inflates timeouts.",
            {"count": round(median), "label": f"median {median / 1000:.1f} s", "source": "capture",
             "query": None, "rows": None, "row": None, "exact": False, "note": None,
             "query_errors": []},
            {"latency_ms": median}, "inferred",
            "Read timeouts in this session with care; rerun with less load on the machine.",
        ))  # fmt: skip
    if health["partial_rows"]:
        n = health["partial_rows"]
        out.append(Finding(
            "capture.partial", "info", "capture", f"{_plural(n, 'request')} only partly captured",
            "Some requests were seen without their start or end (a target detached mid-flight).",
            {"count": n, "label": _plural(n, "request"), "source": "capture", "query": None,
             "rows": None, "row": None, "exact": False, "note": None, "query_errors": []},
            {}, "inferred", "Nothing to do unless the evidence you need is among them.",
        ))  # fmt: skip
    return out


def trust(health: dict[str, Any], findings: list[Finding]) -> dict[str, Any]:
    capture = [f for f in findings if f.rule.startswith("capture.")]
    level = "trusted"
    if any(f.severity == "critical" for f in capture):
        level = "not trusted"
    elif any(f.severity == "warn" for f in capture):
        level = "partly trusted"
    if health["hooks"]:
        hooks = (
            "hooks attached on every page with bid requests"
            if not health["bid_pages_without_hooks"]
            else f"hooks missing on {health['bid_pages_without_hooks']} of {health['bid_pages']} bid pages"
        )
    else:
        hooks = "no Prebid hook events"
    reasons = [hooks, _plural(health["late_attaches"], "late attach", "late attaches")]
    if health["dropped_writes"]:
        reasons.append(_plural(health["dropped_writes"], "dropped record"))
    if (health["pause_median_ms"] or 0) >= 1000:
        reasons.append(f"slow attach (median {health['pause_median_ms'] / 1000:.1f} s)")
    return {"level": level, "reasons": reasons}


# -- insights ----------------------------------------------------------------------------------


def _domains(e: dict[str, Any]) -> list[str]:
    d = checks.event_data(e)
    meta = d.get("meta") if isinstance(d.get("meta"), dict) else None
    if meta is None and isinstance(d.get("bid"), dict):
        meta = d["bid"].get("meta")
    doms = (meta or {}).get("advertiserDomains") if isinstance(meta, dict) else None
    return [str(x) for x in doms if x] if isinstance(doms, list) else []


def _buyer(e: dict[str, Any]) -> str | None:
    meta = checks.event_data(e).get("meta")
    if isinstance(meta, dict):
        return meta.get("dspName") or meta.get("networkName") or None
    return None


def top_advertisers(ctx: Context, limit: int = 6) -> dict[str, Any]:
    """Advertiser domains by Prebid wins (hook), else by bids (hook, then network)."""
    wins: dict[str, dict[str, Any]] = {}
    for e in ctx.prebid:
        if e["type"] != "bidWon":
            continue
        for dom in _domains(e)[:1]:
            slot = wins.setdefault(
                dom, {"domain": dom, "wins": 0, "bids": 0, "via": Counter(), "buyers": Counter()}
            )
            slot["wins"] += 1
            slot["via"][ctx.data.event_vendor(e) or "?"] += 1
            if _buyer(e):
                slot["buyers"][_buyer(e)] += 1
    basis = "wins"
    if not wins:
        basis = "bids"
        for e in ctx.prebid:
            if e["type"] == "bidResponse":
                for dom in _domains(e)[:1]:
                    slot = wins.setdefault(
                        dom,
                        {
                            "domain": dom,
                            "wins": 0,
                            "bids": 0,
                            "via": Counter(),
                            "buyers": Counter(),
                        },
                    )
                    slot["bids"] += 1
                    slot["via"][ctx.data.event_vendor(e) or "?"] += 1
        if not wins:
            for p in ctx.data.p("bid_response"):
                for b in p["data"].get("bids") or []:
                    for dom in (b.get("adomain") or [])[:1]:
                        slot = wins.setdefault(
                            dom,
                            {
                                "domain": dom,
                                "wins": 0,
                                "bids": 0,
                                "via": Counter(),
                                "buyers": Counter(),
                            },
                        )
                        slot["bids"] += 1
                        slot["via"][p["vendor"] or "?"] += 1
                        for buyer in b.get("buyers") or []:
                            slot["buyers"][buyer] += 1
    key = "wins" if basis == "wins" else "bids"
    items = sorted(wins.values(), key=lambda s: (-s[key], s["domain"]))[:limit]
    return {
        "basis": basis if wins else None,
        "items": [
            {**s, "via": [v for v, _ in s["via"].most_common(3)], "buyers": [b for b, _ in s["buyers"].most_common(2)]}
            for s in items
        ],
    }  # fmt: skip


def top_dsps(ctx: Context) -> list[dict[str, Any]]:
    """The DSP buying most through each SSP (buyers seen in bid markup)."""
    per: dict[str, Counter[str]] = defaultdict(Counter)
    for p in ctx.data.p("bid_response"):
        for b in p["data"].get("bids") or []:
            for buyer in b.get("buyers") or []:
                if buyer != p["vendor"]:
                    per[p["vendor"] or "?"][buyer] += 1
    rows = [
        {
            "ssp": ssp,
            "dsp": c.most_common(1)[0][0],
            "bids": c.most_common(1)[0][1],
            "total": sum(c.values()),
        }
        for ssp, c in per.items()
    ]
    return sorted(rows, key=lambda r: -r["total"])


def highest_bid(ctx: Context) -> dict[str, Any] | None:
    hook = [e for e in ctx.prebid if e["type"] == "bidResponse" and e["cpm"]]
    if hook:
        e = max(hook, key=lambda e: e["cpm"])
        return {"cpm": e["cpm"], "currency": e["currency"], "vendor": ctx.data.event_vendor(e),
                "size": e["size"], "media": e["media_type"], "ad_unit": e["ad_unit"], "source": "hook"}  # fmt: skip
    best: dict[str, Any] | None = None
    for p in ctx.data.p("bid_response"):
        for b in p["data"].get("bids") or []:
            if b.get("price") and (best is None or b["price"] > best["cpm"]):
                best = {"cpm": b["price"], "currency": b.get("currency"), "vendor": p["vendor"],
                        "size": b.get("size"), "media": b.get("media"), "ad_unit": None, "source": "network"}  # fmt: skip
    return best


def _insights(ctx: Context, advertisers: dict[str, Any]) -> list[Finding]:
    out = []
    best = highest_bid(ctx)
    if best and best["vendor"]:
        where = " ".join(x for x in (best["size"], best["media"]) if x)
        if best["ad_unit"]:
            where += f" on {best['ad_unit']}"
        out.append(Finding(
            "insight.highest_bid", "insight", best["vendor"],
            f"Highest {'Prebid CPM' if best['source'] == 'hook' else "bidder's bid"}: "
            f"{money(best['cpm'], best['currency'], cpm=True)} from {best['vendor']}",
            (f"{where.strip()}. " if where.strip() else "") + "A bid, not what was paid.",
            ctx.evidence("is:bid " + ctx.vendor_terms([best["vendor"]]), 1, "1 bid", best["source"],
                         note="The bidder's HTTP bid requests."),
            {}, best["source"], "None: context for the numbers above.", items=[best],
        ))  # fmt: skip
    items = advertisers["items"]
    if items:
        top = items[0]
        key = "wins" if advertisers["basis"] == "wins" else "bids"
        others = ", ".join(i["domain"] for i in items[1:4])
        out.append(Finding(
            "insight.top_advertisers", "insight", top["domain"],
            f"Top advertiser: {top['domain']} ({_plural(top[key], key[:-1])})",
            f"Via {_names(top['via'])}." + (f" Also: {others}." if others else ""),
            ctx.evidence(None, top[key], _plural(top[key], key[:-1]),
                         "hook" if advertisers["basis"] == "wins" else "network"),
            {}, "hook" if advertisers["basis"] == "wins" else "network",
            "None: context for the numbers above.", items=items,
        ))  # fmt: skip
    dsps = top_dsps(ctx)
    if dsps:
        text = "; ".join(f"{d['ssp']}: {d['dsp']} ({d['bids']} of {d['total']})" for d in dsps[:4])
        out.append(Finding(
            "insight.top_dsp_per_ssp", "insight", "dsps",
            f"{dsps[0]['dsp']} buys most through {dsps[0]['ssp']}",
            f"DSP seen in bid markup, per SSP: {text}.",
            ctx.evidence("is:bid " + ctx.vendor_terms([d["ssp"] for d in dsps[:4] if d["ssp"] != "?"]),
                         sum(d["total"] for d in dsps), _plural(sum(d["total"] for d in dsps), "bid"),
                         "network", note="The SSPs' HTTP bid requests."),
            {}, "network", "None: context for the numbers above.", items=dsps,
        ))  # fmt: skip
    return out


# -- entry point -------------------------------------------------------------------------------


@dataclass
class Result:
    findings: list[Finding]
    health: dict[str, Any]
    trust: dict[str, Any]
    advertisers: dict[str, Any]
    context: Context


def session_findings(db: sqlite3.Connection, session_id: int, classifier: Classifier) -> Result:
    """Every finding for a session, ranked: severity, then impact, then breadth."""
    ctx = Context(db, session_id, classifier)
    console = console_errors_by_vendor(ctx)
    failing = _provider_failing(ctx, console)
    covered = {f.subject for f in failing}
    found = [
        *failing,
        *_from_flags(ctx, covered),
        *_console_errors(ctx, console, covered),
        *_late_bids(ctx),
        *_price_findings(ctx),
    ]
    health = capture_health(ctx)
    found.extend(_capture(ctx, health))
    advertisers = top_advertisers(ctx)
    found.extend(_insights(ctx, advertisers))
    found.sort(key=Finding.rank_key)
    return Result(found, health, trust(health, found), advertisers, ctx)


# -- KPIs, baseline, changes, top bidders, verdict (the Brief) ---------------------------------


def _ad_id(e: dict[str, Any]) -> str | None:
    """The Prebid adId of a hook event (data.adId, or data.bid.adId on adRenderSucceeded);
    the same matching as the summary endpoint's observed value."""
    d = checks.event_data(e)
    ad_id = d.get("adId")
    if not ad_id and isinstance(d.get("bid"), dict):
        ad_id = d["bid"].get("adId")
    return str(ad_id) if ad_id else None


def rendered_wins(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """bidWon events whose ad rendered (an adRenderSucceeded with the same adId)."""
    rendered = {
        _ad_id(e) for e in events if e["library"] == "prebid" and e["type"] == "adRenderSucceeded"
    }
    rendered.discard(None)
    return [
        e
        for e in events
        if e["library"] == "prebid" and e["type"] == "bidWon" and _ad_id(e) in rendered
    ]


def _load_events(db: sqlite3.Connection, session_id: int) -> list[dict[str, Any]]:
    return [
        {**dict(e), "payload": json.loads(e["payload"]) if e["payload"] else None}
        for e in db.execute(
            """SELECT e.* FROM ad_events e JOIN runs u ON u.id = e.run_id
               WHERE u.session_id = ? ORDER BY e.wall_time, e.id""",
            (session_id,),
        )
    ]


def duration_s(db: sqlite3.Connection, session_id: int) -> float:
    """Same rule as the summary: the end, or the last request seen for an open session."""
    row = db.execute(
        """SELECT s.started_at, s.ended_at, (SELECT MAX(q.wall_time) FROM requests q
             JOIN runs u ON u.id = q.run_id WHERE u.session_id = s.id) AS last_seen
           FROM sessions s WHERE s.id = ?""",
        (session_id,),
    ).fetchone()
    end = row["ended_at"] or row["last_seen"] or row["started_at"]
    return round(max(0.0, end - row["started_at"]), 1)


def _kpi(
    label: str,
    value: float | None,
    unit: str,
    source: str | None,
    note: str,
    *,
    of: float | None = None,
    currency: str | None = None,
    query: str | None = None,
    screen: str | None = None,
) -> dict[str, Any]:
    return {
        "label": label, "value": value, "unit": unit, "of": of, "currency": currency,
        "source": source, "note": note, "query": query, "screen": screen,
        "baseline": None, "delta": None,
    }  # fmt: skip


def kpis(db: sqlite3.Connection, session_id: int, classifier: Classifier) -> dict[str, Any]:
    """The Brief's tiles. Every rate divides two counts from the same source (spec section 3
    wording: bids are bids, wins are Prebid wins, observed value is not revenue)."""
    events = _load_events(db, session_id)
    prebid = [e for e in events if e["library"] == "prebid"]
    gpt = [e for e in events if e["library"] == "gpt"]
    hc = checks.hook_counts(SessionData(session_id, [], {}, events, classifier))
    totals = Counter[str]()
    for c in hc.values():
        totals.update(c.as_counts())
    auctions = len({e["auction_id"] for e in prebid if e["type"] == "auctionInit"})
    # Count read responses, not requests: a response whose body was never stored has no
    # `bid_response` row and says nothing about whether the bidder bid.
    net_responses, net_with_bids = db.execute(
        """SELECT SUM(p.parser = 'bid_response'),
                  SUM(p.parser = 'bid_response' AND json_array_length(p.data, '$.bids') > 0)
           FROM parsed p JOIN requests q ON q.id = p.request_row JOIN runs u ON u.id = q.run_id
           WHERE u.session_id = ? AND p.parser = 'bid_response'""",
        (session_id,),
    ).fetchone()
    net_responses, net_with_bids = net_responses or 0, net_with_bids or 0
    requested, bids = totals["hook_requested"], totals["hook_bids"]
    out: dict[str, Any] = {}
    out["auctions"] = _kpi(
        "Auctions", auctions if prebid else None, "", "hook" if prebid else None,
        "Prebid auctions (auctionInit)" if prebid else "Needs the Prebid hooks", screen="auctions",
    )  # fmt: skip
    if requested:
        out["bid_rate"] = _kpi(
            "Bid rate", _pct(bids, requested), "%", "hook",
            f"{bids:,} bids of {requested:,} bids requested", query="is:bid",
        )  # fmt: skip
    else:
        out["bid_rate"] = _kpi(
            "Bid rate", _pct(net_with_bids, net_responses), "%", "network" if net_responses else None,
            f"{net_with_bids:,} of {net_responses:,} HTTP bid responses held a bid", query="is:bid",
        )  # fmt: skip
    out["win_rate"] = _kpi(
        "Win rate", _pct(totals["hook_won"], bids) if prebid else None, "%",
        "hook" if prebid else None,
        f"{totals['hook_won']:,} Prebid wins of {bids:,} bids" if prebid else "Needs the Prebid hooks",
    )  # fmt: skip
    out["timeout_rate"] = _kpi(
        "Timeouts", _pct(totals["hook_timeouts"], requested) if requested else None, "%",
        "hook" if requested else None,
        f"{totals['hook_timeouts']:,} of {requested:,} bids requested" if requested
        else "Needs the Prebid hooks",
    )  # fmt: skip
    filled = [e for e in gpt if e["type"] == "slotRenderEnded" and e["status"] != "empty"]
    slots = [e for e in gpt if e["type"] == "slotRenderEnded"]
    if slots:
        out["rendered"] = _kpi(
            "Rendered", len(filled), "", "hook",
            f"{_pct(len(filled), len(slots)):.0f}% of {_plural(len(slots), 'GPT slot render')}",
            of=len(slots), screen="creatives",
        )  # fmt: skip
    else:
        n = sum(1 for e in prebid if e["type"] == "adRenderSucceeded")
        out["rendered"] = _kpi(
            "Rendered", n if prebid else None, "", "hook" if prebid else None,
            f"Prebid renders; {_plural(auctions, 'auction')}" if prebid else "Needs the hooks",
            of=auctions or None, screen="creatives",
        )  # fmt: skip
    viewable = sum(1 for e in gpt if e["type"] == "impressionViewable")
    out["viewable"] = _kpi(
        "Viewable", _pct(viewable, len(filled)) if filled else None, "%", "hook" if filled else None,
        f"{viewable:,} of {len(filled):,} rendered (GPT impressionViewable)" if filled
        else "No GPT renders seen",
    )  # fmt: skip
    wins = rendered_wins(events)
    by_cur: dict[str, list[float]] = defaultdict(list)
    for w in wins:
        if w["cpm"] is not None:
            by_cur[w["currency"] or "?"].append(float(w["cpm"]))
    hours = duration_s(db, session_id) / 3600
    cur = max(by_cur, key=lambda c: sum(by_cur[c])) if by_cur else None
    cpms = by_cur.get(cur or "", [])
    others = (
        f"; other currencies: {', '.join(c for c in by_cur if c != cur)}" if len(by_cur) > 1 else ""
    )
    out["observed_ecpm"] = _kpi(
        "Observed eCPM", round(sum(cpms) / len(cpms), 4) if cpms else None, "obs.", "hook" if cpms else None,
        f"Per rendered Prebid win ({len(cpms)}); a win CPM, not revenue{others}",
        currency=cur, screen="creatives",
    )  # fmt: skip
    value = sum(cpms) / 1000
    out["observed_value_per_hour"] = _kpi(
        "Observed value / hour", round(value / hours, 6) if cpms and hours > 0 else None, "obs.",
        "hook" if cpms else None,
        f"{money(value, cur)} observed Prebid value over {hours * 60:.1f} min; not revenue{others}"
        if cpms else "No rendered Prebid wins",
        currency=cur,
    )  # fmt: skip
    return out


_DELTA_UNIT = {"%": "pt"}


def apply_baseline(current: dict[str, Any], base: dict[str, Any]) -> None:
    for key, k in current.items():
        b = base.get(key)
        if not b or b["value"] is None or k["value"] is None:
            continue
        if k.get("currency") != b.get("currency") and (k.get("currency") or b.get("currency")):
            continue  # never subtract across currencies
        k["baseline"] = b["value"]
        k["delta"] = round(k["value"] - b["value"], 6)
        k["delta_unit"] = _DELTA_UNIT.get(k["unit"], k["unit"])


def baseline_session(db: sqlite3.Connection, session_id: int, value: str | None) -> int | None:
    """`?baseline=` : a session id, "none", or empty for the default: the previous session
    with the same profile (spec open question 4)."""
    if value in ("none", "off", "0"):
        return None
    if value:
        try:
            base = int(value)
        except ValueError:
            raise ValueError(f"baseline must be a session id or 'none', not {value!r}") from None
        if db.execute("SELECT 1 FROM sessions WHERE id = ?", (base,)).fetchone() is None:
            raise LookupError(f"Baseline session {base} not found.")
        return base
    row = db.execute(
        """SELECT b.id FROM sessions b JOIN sessions s ON s.id = ?
           WHERE b.profile = s.profile AND b.id < s.id ORDER BY b.id DESC LIMIT 1""",
        (session_id,),
    ).fetchone()
    return int(row[0]) if row else None


def inventory(
    db: sqlite3.Connection, session_id: int, classifier: Classifier
) -> dict[str, set[str]]:
    """What a session contained, for "changes since baseline"."""
    bidders = {
        r[0]
        for r in db.execute(
            """SELECT DISTINCT q.vendor FROM parsed p JOIN requests q ON q.id = p.request_row
               JOIN runs u ON u.id = q.run_id
               WHERE u.session_id = ? AND p.parser = 'bid_request' AND q.vendor IS NOT NULL""",
            (session_id,),
        )
    }
    units: set[str] = set()
    versions: set[str] = set()
    for r in db.execute(
        """SELECT DISTINCT e.library, e.type, e.bidder, e.ad_unit, e.library_version
           FROM ad_events e JOIN runs u ON u.id = e.run_id WHERE u.session_id = ?""",
        (session_id,),
    ):
        if r["library"] == "prebid" and r["type"] == "bidRequested" and r["bidder"]:
            bidders.add(classifier.vendor_for_code(r["bidder"]) or r["bidder"])
        if r["ad_unit"]:
            units.add(r["ad_unit"])
        if r["library"] == "prebid" and r["library_version"]:
            versions.add(r["library_version"])
    units |= {
        str(r[0])
        for r in db.execute(
            """SELECT DISTINCT json_extract(j.value, '$.adUnitCode')
               FROM ad_events e JOIN runs u ON u.id = e.run_id,
                    json_each(e.payload, '$.data.bids') j
               WHERE u.session_id = ? AND e.type = 'bidRequested' AND json_valid(e.payload)""",
            (session_id,),
        )
        if r[0]
    }
    # Per-ad random labels (<hash>.safeframe.googlesyndication.com) collapse to "*." so a
    # new creative does not read as a new host.
    hosts = {
        _HASH_LABEL.sub("*.", r[0])
        for r in db.execute(
            """SELECT DISTINCT q.host FROM requests q JOIN runs u ON u.id = q.run_id
               WHERE u.session_id = ? AND q.category IS NOT NULL AND q.host IS NOT NULL""",
            (session_id,),
        )
    }
    ids = {
        provider(r[0])
        for r in db.execute(
            """SELECT DISTINCT j.value FROM parsed p JOIN requests q ON q.id = p.request_row
               JOIN runs u ON u.id = q.run_id, json_each(p.data, '$.id_sources') j
               WHERE u.session_id = ? AND p.parser = 'bid_request'""",
            (session_id,),
        )
    }
    return {"bidder": bidders, "ad unit": units, "host": hosts, "ID": ids, "Prebid": versions}


def changes(
    current: dict[str, set[str]], base: dict[str, set[str]], limit: int = 12
) -> list[dict[str, Any]]:
    out = []
    for kind, now in current.items():
        before = base.get(kind, set())
        added, removed = sorted(now - before), sorted(before - now)
        if added or removed:
            out.append(
                {
                    "kind": kind,
                    "added": added[:limit],
                    "removed": removed[:limit],
                    "added_total": len(added),
                    "removed_total": len(removed),
                }
            )
    return out


def top_bidders(ctx: Context, limit: int = 5) -> dict[str, Any]:
    """Share of observed Prebid value by bidder (rendered wins, one currency); falls back to
    Prebid wins, then bids, when nothing priced rendered."""
    wins = rendered_wins(ctx.data.events)
    by_cur: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for w in wins:
        if w["cpm"] is not None:
            by_cur[w["currency"] or "?"][ctx.data.event_vendor(w) or "?"].append(float(w["cpm"]))
    if by_cur:
        cur = max(by_cur, key=lambda c: sum(sum(v) for v in by_cur[c].values()))
        per = {v: sum(c) / 1000 for v, c in by_cur[cur].items()}
        counts = {v: len(c) for v, c in by_cur[cur].items()}
        basis, total = "observed_value", sum(per.values())
    else:
        cur = None
        rows = ctx.overview["vendors"]
        counts = {r["vendor"]: r["hook_won"] for r in rows if r["hook_won"]}
        basis = "wins"
        if not counts:
            counts = {
                r["vendor"]: max(r["bids"], r["hook_bids"])
                for r in rows
                if max(r["bids"], r["hook_bids"])
            }
            basis = "bids"
        per = {v: float(n) for v, n in counts.items()}
        total = float(sum(per.values()))
    ranked = sorted(per.items(), key=lambda kv: (-kv[1], kv[0]))
    items = [
        {
            "vendor": v,
            "value": round(x, 6),
            "share": round(x / total, 4) if total else None,
            "count": counts.get(v, 0),
        }
        for v, x in ranked[:limit]
    ]
    rest = ranked[limit:]
    if rest:
        x = sum(v for _, v in rest)
        items.append({"vendor": f"{len(rest)} others", "value": round(x, 6), "share": round(x / total, 4) if total else None,
                      "count": sum(counts.get(v, 0) for v, _ in rest), "others": True})  # fmt: skip
    return {
        "basis": basis if ranked else None,
        "currency": cur,
        "total": round(total, 6),
        "rendered_wins": len(wins),
        "items": items,
    }  # fmt: skip


def verdict(
    result: Result,
    k: dict[str, Any],
    counts: dict[str, int],
    minutes: float,
    versions: list[str],
    baseline: dict[str, Any] | None,
) -> dict[str, Any]:
    ctx = result.context
    reqs = ctx.data.requests
    ad = sum(1 for r in reqs if r["category"])
    observed = k["rendered"]["value"] is not None  # renders need the Prebid or GPT hooks
    rendered = k["rendered"]["value"] or 0
    bids = max(
        sum(r["bids"] for r in ctx.overview["vendors"]),
        sum(r["hook_bids"] for r in ctx.overview["vendors"]),
    )
    if not reqs:
        head = "Nothing was captured in this session"
    elif not ad:
        head = "No ad traffic seen"
    elif rendered:
        head = "Ads are serving"
    elif bids and not observed:
        head = "Bids arrive; renders not observed (no hook events)"
    elif bids:
        head = "Bids arrive, but no ad rendered"
    elif ctx.data.p("bid_request") or ctx.prebid:
        head = "No ads served: bidders were asked and none bid"
    else:
        head = "Ad libraries loaded, but no auction ran"
    crit = counts["critical"]
    tail = f", with {_plural(crit, 'critical issue')}" if crit else ", no critical issues"
    parts = [
        f"{_plural(counts['warn'], 'warning')}, {_plural(counts['info'], 'note')}.",
        f"Capture {result.trust['level']}: {', '.join(result.trust['reasons'])}.",
    ]
    when = (
        f"{int(minutes)} min {round((minutes % 1) * 60)} s"
        if minutes < 60
        else f"{minutes / 60:.1f} h"
    )
    line = when + (f", Prebid {', '.join(versions)}" if versions else "")
    if baseline:
        line += f", compared with #{baseline['session_id']}"
        line += f" ({baseline['label']})" if baseline.get("label") else ""
    parts.append(line + ".")
    return {
        "headline": head + tail,
        "lead": head,
        "tone": "crit" if crit else ("warn" if counts["warn"] else "ok"),
        "detail": " ".join(parts),
        "trust": result.trust,
    }


def brief(
    db: sqlite3.Connection, session_id: int, classifier: Classifier, baseline: str | None = None
) -> dict[str, Any]:
    """Everything the Brief screen shows, as one JSON-ready dict."""
    result = session_findings(db, session_id, classifier)
    found = [f.as_dict() for f in result.findings]
    counts = {s: sum(1 for f in found if f["severity"] == s) for s in SEVERITIES}
    k = kpis(db, session_id, classifier)
    base_id = baseline_session(db, session_id, baseline)
    base_info = None
    change_list: list[dict[str, Any]] = []
    if base_id is not None:
        row = db.execute("SELECT * FROM sessions WHERE id = ?", (base_id,)).fetchone()
        base_kpis = kpis(db, base_id, classifier)
        apply_baseline(k, base_kpis)
        base_inv = inventory(db, base_id, classifier)
        base_info = {
            "session_id": base_id,
            "label": row["label"],
            "profile": row["profile"],
            "started_at": row["started_at"],
            "prebid_versions": sorted(base_inv["Prebid"]),
            "auto": not baseline,
        }
        change_list = changes(inventory(db, session_id, classifier), base_inv)
    versions = sorted({e["library_version"] for e in result.context.prebid if e["library_version"]})
    return {
        "session_id": session_id,
        "verdict": verdict(result, k, counts, duration_s(db, session_id) / 60, versions, base_info),
        "counts": counts,
        "findings": found,
        "kpis": k,
        "baseline": base_info,
        "top_bidders": top_bidders(result.context),
        "top_advertisers": result.advertisers,
        "changes": change_list,
        "health": result.health,
    }
