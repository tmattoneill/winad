"""Answers to "is this working?" over one stored session.

Each check returns plain dicts and lists (JSON-ready). The CLI renders them as tables; the
HTML report reuses them. Inputs are the stored requests, the parser output from
`analysis.run` and the Prebid/GPT hook events.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from winad.analysis.ids import provider
from winad.core.classifier import Classifier
from winad.storage.db import Store

BID_CATEGORIES = ("ssp", "prebid_server")
VIDEO_PLAYERS = ("Google IMA SDK", "JW Player")
TRACKING_EVENTS = ("start", "firstQuartile", "midpoint", "thirdQuartile", "complete")


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 1)


def _prices(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    return {
        "min": round(min(values), 4),
        "median": round(statistics.median(values), 4),
        "max": round(max(values), 4),
    }


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _strip_s2s(code: str) -> str:
    return code[:-4] if code.endswith("_s2s") else code


def _failed(r: dict[str, Any]) -> bool:
    """A real failure: an HTTP error or a network error. Requests the page cancelled (Medal
    reloads its ad page often, aborting whatever is in flight) don't count."""
    if r.get("canceled"):
        return False
    return r["outcome"] == "failed" or (r["status"] or 0) >= 400


@dataclass
class SessionData:
    """Everything the checks need from one session, loaded once."""

    session_id: int
    requests: list[dict[str, Any]]
    parsed: dict[str, list[dict[str, Any]]]
    events: list[dict[str, Any]]
    classifier: Classifier
    by_row: dict[int, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(
        cls, store: Store, session_id: int, classifier: Classifier | None = None
    ) -> SessionData:
        rows = store.db.execute(
            """SELECT q.id, q.url, q.host, q.method, q.vendor, q.category, q.status, q.outcome,
                      q.duration_ms, q.mime_type, q.resource_type, q.ad_context, q.wall_time,
                      q.error_text, q.kind, q.canceled
               FROM requests q JOIN runs r ON r.id = q.run_id
               WHERE r.session_id = ? ORDER BY q.wall_time, q.id""",
            (session_id,),
        ).fetchall()
        requests = [dict(r) for r in rows]
        parsed: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for p in store.parsed(session_id):
            parsed[p["parser"]].append(p)
        data = cls(
            session_id,
            requests,
            dict(parsed),
            store.ad_events(session_id),
            classifier or Classifier.load_default(),
        )
        data.by_row = {r["id"]: r for r in requests}
        return data

    def p(self, parser: str) -> list[dict[str, Any]]:
        return self.parsed.get(parser, [])

    def event_vendor(self, e: dict[str, Any]) -> str | None:
        return self.classifier.vendor_for_code(e.get("bidder")) or e.get("bidder")

    def responses_by_row(self) -> dict[int, dict[str, Any]]:
        return {p["request_row"]: p["data"] for p in self.p("bid_response")}


# -- overview ----------------------------------------------------------------------------


def overview(data: SessionData) -> dict[str, Any]:
    """One row per vendor seen bidding, buying, syncing or failing, plus flags."""
    rows: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "category": None, "bid_requests": 0, "bids": 0, "no_bids": 0, "latency_ms": [],
            "hook_requested": 0, "hook_bids": 0, "hook_no_bids": 0, "hook_timeouts": 0,
            "hook_won": 0, "pbs_called": 0, "pbs_bids": 0, "bought_via_others": 0,
            "syncs": 0, "requests": 0, "failed": 0,
        }
    )  # fmt: skip
    responses = data.responses_by_row()

    for r in data.requests:
        if not r["vendor"]:
            continue
        row = rows[r["vendor"]]
        row["category"] = row["category"] or r["category"]
        row["requests"] += 1
        row["failed"] += int(_failed(r))
        if r["category"] == "identity":
            row["syncs"] += 1

    for p in data.p("bid_request"):
        vendor = p["vendor"]
        if not vendor:
            continue
        row = rows[vendor]
        row["bid_requests"] += 1
        if p["duration_ms"] is not None:
            row["latency_ms"].append(p["duration_ms"])
        resp = responses.get(p["request_row"])
        if resp is not None:
            row["bids"] += len(resp["bids"])
            row["no_bids"] += int(resp["no_bid"])
            for code in (resp.get("pbs") or {}).get("responsetimemillis") or {}:
                called = data.classifier.vendor_for_code(_strip_s2s(code)) or _strip_s2s(code)
                rows[called]["pbs_called"] += 1
            for bid in resp["bids"]:
                if vendor == "Prebid Server" and bid.get("seat"):
                    seat = _strip_s2s(str(bid["seat"]))
                    rows[data.classifier.vendor_for_code(seat) or seat]["pbs_bids"] += 1
                for buyer in bid.get("buyers") or []:
                    if buyer != vendor:
                        rows[buyer]["bought_via_others"] += 1

    for e in data.events:
        if e["library"] != "prebid" or not e.get("bidder"):
            continue
        row = rows[data.event_vendor(e) or "?"]
        key = {
            "bidRequested": "hook_requested", "bidResponse": "hook_bids", "noBid": "hook_no_bids",
            "bidTimeout": "hook_timeouts", "bidWon": "hook_won",
        }.get(e["type"])  # fmt: skip
        if key:
            row[key] += 1

    bidders, others = [], []
    bidding = (
        "bid_requests",
        "hook_requested",
        "hook_bids",
        "pbs_called",
        "pbs_bids",
        "bought_via_others",
    )
    for name, row in rows.items():
        latencies = row.pop("latency_ms")
        row["median_ms"] = _median(latencies)
        if any(row[k] for k in bidding):
            bidders.append({"vendor": name, **row})
        elif row["requests"]:
            others.append({"vendor": name, **row})
    bidders.sort(
        key=lambda r: (-max(r["bid_requests"], r["hook_requested"], r["pbs_called"]), r["vendor"])
    )
    others.sort(key=lambda r: (r["category"] or "", -r["requests"]))
    return {
        "session_id": data.session_id,
        "totals": _totals(data),
        "vendors": bidders,
        "other_vendors": others,
        "flags": flags(data, bidders + others),
    }


def _totals(data: SessionData) -> dict[str, Any]:
    prebid = [e for e in data.events if e["library"] == "prebid"]
    return {
        "requests": len(data.requests),
        "ad_requests": sum(1 for r in data.requests if r["category"]),
        "ad_context_requests": sum(1 for r in data.requests if r["ad_context"]),
        "bid_requests": len(data.p("bid_request")),
        "bids": sum(len(p["data"]["bids"]) for p in data.p("bid_response")),
        "gam_requests": len(data.p("gam_request")),
        "auctions": len({e["auction_id"] for e in prebid if e["type"] == "auctionInit"}),
        "prebid_versions": sorted({e["library_version"] for e in prebid if e["library_version"]}),
        "hook_events": len(data.events),
    }


# -- flags -------------------------------------------------------------------------------


def _flag(level: str, topic: str, message: str) -> dict[str, str]:
    return {"level": level, "topic": topic, "message": message}


def flags(data: SessionData, table: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    silent = []
    for row in table:
        v = row["vendor"]
        asked = max(row["bid_requests"], row["hook_requested"])
        got = max(row["bids"], row["hook_bids"])
        if asked >= 5 and got == 0:
            bought = (
                f", bought {row['bought_via_others']} via others"
                if row["bought_via_others"]
                else ""
            )
            silent.append(f"{v} ({asked}{bought})")
        if row["hook_requested"] >= 5 and row["hook_timeouts"] >= 0.1 * row["hook_requested"]:
            pct = _pct(row["hook_timeouts"], row["hook_requested"])
            out.append(
                _flag(
                    "warn",
                    v,
                    f"timed out on {row['hook_timeouts']} of {row['hook_requested']} bid requests ({pct}%)",
                )
            )
        if row["requests"] >= 5 and row["failed"] >= 0.1 * row["requests"]:
            pct = _pct(row["failed"], row["requests"])
            out.append(
                _flag("warn", v, f"{row['failed']} of {row['requests']} requests failed ({pct}%)")
            )

    if silent:
        out.insert(
            0,
            _flag(
                "warn",
                "no bids",
                f"{len(silent)} bidders were asked but never bid: " + ", ".join(silent),
            ),
        )

    unknown = Counter(
        r["host"]
        for r in data.requests
        if r["vendor"] == "Unknown Prebid bidder" and r["method"] == "POST"
    )
    for host, n in unknown.most_common(5):
        out.append(
            _flag(
                "warn", host, f"unknown bidder receiving bid requests ({n}); add it to rules.yaml"
            )
        )
    unclassified = Counter(
        r["host"]
        for r in data.requests
        if r["ad_context"]
        and not r["category"]
        and r["method"] == "POST"
        and not data.classifier.is_ignored(r["host"] or "")
    )
    for host, n in unclassified.most_common(5):
        out.append(_flag("info", host, f"unclassified host receiving POSTs from the ad page ({n})"))

    video_offers = sum(1 for p in data.p("bid_request") if "video" in p["data"]["media"])
    gam_video = sum(1 for p in data.p("gam_request") if p["data"]["kind"] == "video")
    if video_offers and not gam_video:
        out.append(
            _flag(
                "info",
                "video",
                f"video slots offered in {video_offers} bid requests, but no GAM video (VAST) request was made",
            )
        )

    for e in data.events:
        if e["type"] == "adRenderFailed":
            out.append(
                _flag(
                    "warn",
                    data.event_vendor(e) or "render",
                    f"ad render failed: {e.get('status') or 'unknown reason'}",
                )
            )

    out.extend(_id_gaps(data))
    if not any(e["library"] == "prebid" for e in data.events):
        out.append(
            _flag(
                "info",
                "hooks",
                "no Prebid events from the hooks (session captured before the hooks existed, or they didn't attach)",
            )
        )
    return out


def _id_gaps(data: SessionData) -> list[dict[str, str]]:
    """An ID present in most bid requests overall but missing from one bidder's requests."""
    table = ids(data)
    common = {s: share for s, share in table["overall"].items() if share and share >= 80}
    out = []
    for row in table["bidders"]:
        if row["requests"] < 10:
            continue
        missing = [provider(s) for s in common if (row["sources"].get(s) or 0) < 20]
        if missing:
            out.append(
                _flag(
                    "info",
                    row["vendor"],
                    f"bid requests lack {', '.join(missing)} (each in 80%+ of all bid requests)",
                )
            )
    return out[:10]


# -- one vendor --------------------------------------------------------------------------


def vendor(data: SessionData, name: str) -> dict[str, Any]:
    """Everything one vendor did in the session: bidding direct, via Prebid Server, buying
    through other SSPs, syncing; with a one-line verdict."""
    responses = data.responses_by_row()
    names = {name}
    codes = {c for c, v in data.classifier.bidder_codes.items() if v == name}

    direct_reqs = [p for p in data.p("bid_request") if p["vendor"] == name]
    direct_resps = [
        responses[p["request_row"]] for p in direct_reqs if p["request_row"] in responses
    ]
    bids = [b for r in direct_resps for b in r["bids"]]
    direct = {
        "bid_requests": len(direct_reqs),
        "media": dict(Counter(m for p in direct_reqs for m in p["data"]["media"])),
        "sizes": [s for s, _ in Counter(s for p in direct_reqs for s in p["data"]["sizes"]).most_common(6)],
        "floors": sorted({f for p in direct_reqs for f in p["data"]["floors"]})[:6],
        "responses": len(direct_resps),
        "no_bids": sum(1 for r in direct_resps if r["no_bid"]),
        "bids": len(bids),
        "bid_prices": _prices([b["price"] for b in bids if b["price"]]),
        "bid_sizes": dict(Counter(b["size"] for b in bids if b["size"])),
        "bid_media": dict(Counter(b["media"] for b in bids)),
        "latency_ms": {"median": _median([p["duration_ms"] for p in direct_reqs if p["duration_ms"] is not None]),
                       "p95": _p95([p["duration_ms"] for p in direct_reqs if p["duration_ms"] is not None])},
        "errors": sum(1 for p in direct_reqs if _failed(data.by_row.get(p["request_row"], {"outcome": None, "status": None}))),
        "examples": [p["url"] for p in direct_reqs[:3]],
    }  # fmt: skip

    hook_events = [
        e for e in data.events if e["library"] == "prebid" and data.event_vendor(e) in names
    ]
    hook_types = Counter(e["type"] for e in hook_events)
    hook_bids = [e for e in hook_events if e["type"] == "bidResponse"]
    hooks = {
        "requested": hook_types.get("bidRequested", 0),
        "bids": hook_types.get("bidResponse", 0),
        "no_bids": hook_types.get("noBid", 0),
        "timeouts": hook_types.get("bidTimeout", 0),
        "won": hook_types.get("bidWon", 0),
        "rejected": hook_types.get("bidRejected", 0),
        "bid_prices": _prices([e["cpm"] for e in hook_bids if e["cpm"]]),
        "time_to_respond_ms": _median([e["time_to_respond"] for e in hook_bids if e["time_to_respond"] is not None]),
        "sources": dict(Counter(e["source"] for e in hook_events if e["type"] == "bidRequested" and e["source"])),
        "codes": sorted({e["bidder"] for e in hook_events if e.get("bidder")}),
    }  # fmt: skip

    via_pbs: dict[str, Any] = {
        "called": 0,
        "response_ms": [],
        "errors": [],
        "seat_bids": 0,
        "seat_prices": [],
    }
    bought: Counter[str] = Counter()
    bought_prices: list[float] = []
    for p in data.p("bid_response"):
        d = p["data"]
        for code, ms in ((d.get("pbs") or {}).get("responsetimemillis") or {}).items():
            if (
                data.classifier.vendor_for_code(_strip_s2s(code)) == name
                or _strip_s2s(code) in codes
            ):
                via_pbs["called"] += 1
                if isinstance(ms, int | float):
                    via_pbs["response_ms"].append(ms)
        for code, errs in ((d.get("pbs") or {}).get("errors") or {}).items():
            if data.classifier.vendor_for_code(_strip_s2s(code)) == name:
                for err in errs or []:
                    via_pbs["errors"].append(str((err or {}).get("message", err))[:200])
        for b in d["bids"]:
            seat = _strip_s2s(str(b.get("seat") or ""))
            if (
                p["vendor"] == "Prebid Server"
                and seat
                and data.classifier.vendor_for_code(seat) == name
            ):
                via_pbs["seat_bids"] += 1
                if b["price"]:
                    via_pbs["seat_prices"].append(b["price"])
            if name in (b.get("buyers") or []) and p["vendor"] != name:
                bought[p["vendor"] or "?"] += 1
                if b["price"]:
                    bought_prices.append(b["price"])
    via_pbs["response_ms"] = _median(via_pbs["response_ms"])
    via_pbs["seat_prices"] = _prices(via_pbs["seat_prices"])
    via_pbs["errors"] = [m for m, _ in Counter(via_pbs["errors"]).most_common(5)]

    own = [
        r
        for r in data.requests
        if r["vendor"] in names or (r["vendor"] or "").startswith(name + " (")
    ]
    syncs = [r for r in own if r["category"] == "identity"]
    other = Counter(
        r["category"]
        for r in own
        if r["category"] not in ("identity",)
        and r["id"] not in {p["request_row"] for p in direct_reqs}
    )

    result = {
        "vendor": name,
        "codes": sorted(codes),
        "direct": direct,
        "hooks": hooks,
        "via_prebid_server": via_pbs,
        "as_buyer": {"bids": sum(bought.values()), "through": dict(bought.most_common()), "prices": _prices(bought_prices)},
        "syncs": {"requests": len(syncs), "statuses": dict(Counter(str(r["status"]) for r in syncs)),
                  "hosts": sorted({r["host"] for r in syncs})[:6]},
        "other_requests": dict(other),
    }  # fmt: skip
    result["verdict"] = _verdict(result)
    return result


def _verdict(v: dict[str, Any]) -> str:
    parts = []
    d, h, pbs, buyer, syncs = (
        v["direct"],
        v["hooks"],
        v["via_prebid_server"],
        v["as_buyer"],
        v["syncs"],
    )
    asked = max(d["bid_requests"], h["requested"])
    got = max(d["bids"], h["bids"])
    if asked:
        parts.append(f"bid requests: {asked}, bids: {got}" + (" (never bid)" if not got else ""))
        if h["timeouts"]:
            parts.append(f"{h['timeouts']} timeouts")
        if h["won"]:
            parts.append(f"won {h['won']}")
    if pbs["called"]:
        parts.append(f"called by Prebid Server {pbs['called']} times, {pbs['seat_bids']} bids")
    if buyer["bids"]:
        via = ", ".join(buyer["through"])
        parts.append(f"bought {buyer['bids']} times through {via}")
    if syncs["requests"]:
        ok = sum(n for s, n in syncs["statuses"].items() if s.startswith(("2", "3")))
        parts.append(f"{syncs['requests']} sync requests ({ok} OK)")
    return "; ".join(parts) if parts else "no activity in this session"


# -- video -------------------------------------------------------------------------------


def video(data: SessionData) -> dict[str, Any]:
    """The video funnel, step by step; `break` names the first step with nothing in it."""
    offers = [p for p in data.p("bid_request") if "video" in p["data"]["media"]]
    responses = data.responses_by_row()
    video_bids = [
        (p["vendor"], b)
        for p in data.p("bid_request")
        if p["request_row"] in responses
        for b in responses[p["request_row"]]["bids"]
        if b["media"] == "video"
    ]
    hook_video_bids = [
        e for e in data.events if e["type"] == "bidResponse" and e["media_type"] == "video"
    ]
    cache = [
        r
        for r in data.requests
        if "/cache" in urlsplit(r["url"]).path
        and r["category"] in ("prebid_server", "ssp", "video")
    ]
    gam_video = [p for p in data.p("gam_request") if p["data"]["kind"] == "video"]
    vasts = data.p("vast")
    players = Counter(r["vendor"] for r in data.requests if r["vendor"] in VIDEO_PLAYERS)
    media = [
        r
        for r in data.requests
        if (r["mime_type"] or "").startswith("video/") or "mpegurl" in (r["mime_type"] or "")
    ]
    ad_media = [r for r in media if r["ad_context"] or r["category"]]

    # Tracking: VAST impression / quartile URLs matched against later requests (path match,
    # since cache busters and macros change the query).
    def key(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.hostname}{parts.path}"

    fired = {key(r["url"]) for r in data.requests}
    tracking: Counter[str] = Counter()
    expected: Counter[str] = Counter()
    for v in vasts:
        for ad in v["data"].get("ads", []):
            for url in ad.get("impressions", []):
                expected["impression"] += 1
                tracking["impression"] += int(key(url) in fired)
            for event, urls in (ad.get("tracking") or {}).items():
                if event in TRACKING_EVENTS:
                    expected[event] += len(urls)
                    tracking[event] += sum(int(key(u) in fired) for u in urls)

    steps = [
        {"step": "video slots offered", "count": len(offers),
         "detail": {"by_bidder": dict(Counter(p["vendor"] for p in offers).most_common(12)),
                    "placement": dict(Counter(x for p in offers for x in p["data"]["video"]["placement"])),
                    "context": dict(Counter(x for p in offers for x in p["data"]["video"]["context"]))}},
        {"step": "video bids returned", "count": max(len(video_bids), len(hook_video_bids)),
         "detail": {"network": dict(Counter(v for v, _ in video_bids)),
                    "hooks": dict(Counter(data.event_vendor(e) for e in hook_video_bids)),
                    "prices": _prices([b["price"] for _, b in video_bids if b["price"]])}},
        {"step": "Prebid cache", "count": len(cache), "detail": {"hosts": dict(Counter(r["host"] for r in cache))}},
        {"step": "GAM video request", "count": len(gam_video),
         "detail": {"ad_units": dict(Counter(s["ad_unit"] for p in gam_video for s in p["data"]["slots"]))}},
        {"step": "VAST responses", "count": len(vasts),
         "detail": {"inline": sum(1 for v in vasts for a in v["data"].get("ads", []) if a["kind"] == "inline"),
                    "wrapper": sum(1 for v in vasts for a in v["data"].get("ads", []) if a["kind"] == "wrapper"),
                    "empty": sum(1 for v in vasts if v["data"].get("empty")),
                    "versions": dict(Counter(v["data"].get("version") for v in vasts)),
                    "ad_systems": dict(Counter(a.get("ad_system") for v in vasts for a in v["data"].get("ads", []))),
                    "parse_errors": sum(1 for v in vasts if "error" in v["data"])}},
        {"step": "video player loaded", "count": sum(players.values()), "detail": dict(players)},
        {"step": "media files requested", "count": len(ad_media),
         "detail": {"hosts": dict(Counter(r["host"] for r in ad_media).most_common(6)),
                    "failed": sum(1 for r in ad_media if _failed(r))}},
        # Not applicable (None) when no VAST response listed tracking URLs to look for.
        {"step": "tracking fired", "count": sum(tracking.values()) if sum(expected.values()) else None,
         "detail": {e: f"{tracking[e]}/{expected[e]}" for e in ("impression", *TRACKING_EVENTS) if expected[e]}},
    ]  # fmt: skip
    # The break is where the funnel stops for good: a step with nothing in it after one with
    # activity, and nothing after it either. Empty steps in between are skipped, not broken
    # (a bid carrying its VAST inline never touches Prebid Cache, for example).
    live = [(s["step"], s["count"]) for s in steps if s["count"] is not None]
    counts = [c for _, c in live]
    broken = next(
        (
            live[i][0]
            for i in range(1, len(live))
            if not counts[i] and counts[i - 1] and not any(counts[i:])
        ),
        None,
    )
    skipped = [
        name
        for i, (name, c) in enumerate(live)
        if not c and any(counts[:i]) and any(counts[i + 1 :])
    ]
    return {"session_id": data.session_id, "steps": steps, "break": broken, "skipped": skipped}


# -- IDs ---------------------------------------------------------------------------------


def ids(data: SessionData) -> dict[str, Any]:
    """Which user ID sources each bidder's requests carried (share of its bid requests)."""
    per: dict[str, Counter[str]] = defaultdict(Counter)
    totals: Counter[str] = Counter()
    overall: Counter[str] = Counter()
    for p in data.p("bid_request"):
        v = p["vendor"] or "?"
        totals[v] += 1
        for s in p["data"]["id_sources"]:
            per[v][s] += 1
            overall[s] += 1
    n = sum(totals.values())
    return {
        "session_id": data.session_id,
        "overall": {s: _pct(c, n) for s, c in overall.most_common()},
        "bidders": [
            {
                "vendor": v,
                "requests": totals[v],
                "sources": {s: _pct(c, totals[v]) for s, c in per[v].items()},
            }
            for v, _ in totals.most_common()
        ],
        "providers": {s: provider(s) for s in overall},
    }
