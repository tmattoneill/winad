"""Answers to "is this working?" over one stored session.

Each check returns plain dicts and lists (JSON-ready). The CLI renders them as tables; the
HTML report reuses them. Inputs are the stored requests, the parser output from
`analysis.run` and the Prebid/GPT hook events.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from winad.analysis.ids import provider
from winad.core import outcome
from winad.core.classifier import Classifier
from winad.storage.db import Store

BID_CATEGORIES = ("ssp", "prebid_server")
VIDEO_PLAYERS = ("Google IMA SDK", "JW Player")
TRACKING_EVENTS = ("start", "firstQuartile", "midpoint", "thirdQuartile", "complete")
# GAM sends every video event to one /pagead/interaction/ URL and names the event in `label`;
# other trackers use `event` or `e`.
TRACKING_EVENT_PARAMS = ("label", "event", "e")


def _event_params(url: str) -> tuple[tuple[str, str], ...]:
    """The query parameters that name which event a tracking URL reports."""
    query = parse_qs(urlsplit(url).query)
    return tuple((name, query[name][0]) for name in TRACKING_EVENT_PARAMS if name in query)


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
    """A real failure, as `winad.core.outcome` defines it for every part of WinAd: an HTTP
    error, a blocked response or a network error. Not a request the page cancelled before any
    error came back (Medal reloads its ad page often), and not an HTTP 451 legal decline.

    A row can be `outcome='failed'` with a 2xx status: the server answered, then the browser
    refused the response (`ERR_BLOCKED_BY_ORB`, a CORS failure reported as `ERR_FAILED`,
    `ERR_BLOCKED_BY_RESPONSE`). These count as failed on purpose: the page never got the
    body, which is what matters for a bid response or an ID envelope (LiveRamp's CORS-blocked
    envelope call is exactly this case). Findings split failures by kind (`failure_kind`) so
    a pixel the server received but the page could not read is not mistaken for an outage.
    Same rule as `is:failed` in core/query.py and the summary's failed count."""
    return outcome.row_failed(r)


def failure_kind(r: dict[str, Any]) -> str | None:
    """Why a failed request failed: "http" (4xx/5xx), "blocked" (the server answered but the
    browser withheld the response: ORB, CORS, CORP), "network" (no response). None when the
    request did not fail."""
    k = outcome.row_kind(r)
    return k if k in outcome.FAILED_KINDS else None


_REQUEST_COLUMNS = """q.id, q.url, q.host, q.method, q.vendor, q.category, q.status, q.outcome,
    q.duration_ms, q.mime_type, q.resource_type, q.ad_context, q.wall_time, q.error_text, q.kind,
    q.canceled, q.cors_error, q.cdp_session_id, q.request_id, q.partial"""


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
        return cls.from_db(store.db, session_id, classifier)

    @classmethod
    def from_db(
        cls, db: sqlite3.Connection, session_id: int, classifier: Classifier | None = None
    ) -> SessionData:
        """Load from any connection whose rows are `sqlite3.Row` (the API passes a read-only
        one; `load` passes the store's own)."""
        rows = db.execute(
            f"""SELECT {_REQUEST_COLUMNS}
               FROM requests q JOIN runs r ON r.id = q.run_id
               WHERE r.session_id = ? ORDER BY q.wall_time, q.id""",
            (session_id,),
        ).fetchall()
        requests = [dict(r) for r in rows]
        parsed: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for p in db.execute(
            """SELECT p.request_row, p.parser, p.version, p.data, q.vendor, q.category, q.host,
                   q.url, q.status, q.wall_time, q.duration_ms, q.cdp_session_id, q.ad_context
               FROM parsed p JOIN requests q ON q.id = p.request_row
               JOIN runs r ON r.id = q.run_id
               WHERE r.session_id = ? ORDER BY q.wall_time, q.id""",
            (session_id,),
        ):
            parsed[p["parser"]].append({**dict(p), "data": json.loads(p["data"])})
        events = [
            {**dict(e), "payload": json.loads(e["payload"]) if e["payload"] else None}
            for e in db.execute(
                """SELECT e.* FROM ad_events e JOIN runs r ON r.id = e.run_id
                   WHERE r.session_id = ? ORDER BY e.wall_time, e.id""",
                (session_id,),
            )
        ]
        data = cls(
            session_id, requests, dict(parsed), events, classifier or Classifier.load_default()
        )
        data.by_row = {r["id"]: r for r in requests}
        return data

    def p(self, parser: str) -> list[dict[str, Any]]:
        return self.parsed.get(parser, [])

    def event_vendor(self, e: dict[str, Any]) -> str | None:
        return self.classifier.vendor_for_code(e.get("bidder")) or e.get("bidder")

    def responses_by_row(self) -> dict[int, dict[str, Any]]:
        return {p["request_row"]: p["data"] for p in self.p("bid_response")}


# -- Prebid hook counts ------------------------------------------------------------------
#
# Prebid fires `bidRequested` once per bidder per auction (its payload lists one bid per ad
# unit and media type), but `bidResponse`, `noBid` and `bidTimeout` once per bid. Counting
# events mixes the two units (8 timeouts "of 6 bid requests"), so everything here counts bid
# IDs: requested = the bids listed in `bidRequested` payloads. Prebid also fires `noBid` for
# a bid that timed out, so timeouts are taken out of the no-bid count, and a bid that timed
# out and still arrived is a late bid.


def event_data(e: dict[str, Any]) -> dict[str, Any]:
    """The `data` object a hook event carried (adhooks.js sends {"data": {...}})."""
    payload = e.get("payload")
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, dict) else {}


def bid_key(e: dict[str, Any], bid_id: Any = None, ad_unit: Any = None) -> str:
    """A bid's identity: its Prebid bidId, or auction + ad unit + bidder when the payload
    has none (older recordings, synthetic tests)."""
    if bid_id:
        return str(bid_id)
    return f"{e.get('auction_id')}|{ad_unit or e.get('ad_unit')}|{e.get('bidder')}"


def event_bid_key(e: dict[str, Any]) -> str:
    d = event_data(e)
    bid = d.get("bid")
    nested = bid.get("requestId") if isinstance(bid, dict) else None
    return bid_key(e, d.get("bidId") or d.get("requestId") or nested)


@dataclass
class HookCounts:
    """One vendor's Prebid hook activity, counted per bid (ad unit x media type)."""

    bidder_requests: int = 0  # bidRequested events: one per bidder per auction
    requested: set[str] = field(default_factory=set)
    bids: set[str] = field(default_factory=set)
    no_bids: set[str] = field(default_factory=set)
    timeouts: set[str] = field(default_factory=set)
    won: int = 0
    rejected: int = 0
    auctions: set[str] = field(default_factory=set)
    timeout_auctions: set[str] = field(default_factory=set)

    def as_counts(self) -> dict[str, int]:
        # Every outcome joins the requested set, so no rate can pass 100% even when a
        # bidRequested event was missed (a late attach).
        requested = self.requested | self.bids | self.no_bids | self.timeouts
        return {
            "hook_bidder_requests": self.bidder_requests,
            "hook_requested": len(requested),
            "hook_bids": len(self.bids),
            "hook_no_bids": len(self.no_bids - self.timeouts),
            "hook_timeouts": len(self.timeouts),
            "hook_late_bids": len(self.bids & self.timeouts),
            "hook_won": self.won,
            "hook_rejected": self.rejected,
            "hook_auctions": len(self.auctions),
            "hook_timeout_auctions": len(self.timeout_auctions),
        }


def hook_counts(data: SessionData) -> dict[str, HookCounts]:
    """Per vendor (bidder code mapped through the rules), Prebid hook activity per bid."""
    out: dict[str, HookCounts] = defaultdict(HookCounts)
    for e in data.events:
        if e["library"] != "prebid" or not e.get("bidder"):
            continue
        c = out[data.event_vendor(e) or "?"]
        if e.get("auction_id"):
            c.auctions.add(str(e["auction_id"]))
        if e["type"] == "bidRequested":
            c.bidder_requests += 1
            bids = event_data(e).get("bids")
            if isinstance(bids, list) and bids:
                for b in bids:
                    b = b if isinstance(b, dict) else {}
                    c.requested.add(bid_key(e, b.get("bidId"), b.get("adUnitCode")))
            else:
                c.requested.add(bid_key(e))
            continue
        key = event_bid_key(e)
        if e["type"] == "bidResponse":
            c.bids.add(key)
        elif e["type"] == "noBid":
            c.no_bids.add(key)
        elif e["type"] == "bidTimeout":
            c.timeouts.add(key)
            if e.get("auction_id"):
                c.timeout_auctions.add(str(e["auction_id"]))
        elif e["type"] == "bidWon":
            c.won += 1
        elif e["type"] == "bidRejected":
            c.rejected += 1
    return dict(out)


def bidder_counts(row: dict[str, Any]) -> dict[str, Any]:
    """Asked / bids / no bids / timeouts for one overview row, all from ONE source so they
    can be divided: the Prebid hooks (per bid requested) when they saw the bidder, else the
    network (per HTTP bid request). Never the larger of two different units."""
    if row.get("hook_requested"):
        return {
            "source": "hook",
            "asked": row["hook_requested"],
            "bids": row["hook_bids"],
            "no_bids": row["hook_no_bids"],
            "timeouts": row["hook_timeouts"],
            "late_bids": row.get("hook_late_bids", 0),
        }
    return {
        "source": "network",
        "asked": row["bid_requests"],
        "bids": row["bids"],
        "no_bids": row["no_bids"],
        "timeouts": None,
        "late_bids": None,
    }


# -- overview ----------------------------------------------------------------------------


def overview(data: SessionData) -> dict[str, Any]:
    """One row per vendor seen bidding, buying, syncing or failing, plus flags."""
    rows: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "category": None, "bid_requests": 0, "bid_responses": 0, "bids": 0, "no_bids": 0,
            "latency_ms": [],
            "hook_bidder_requests": 0, "hook_requested": 0, "hook_bids": 0, "hook_no_bids": 0,
            "hook_timeouts": 0, "hook_late_bids": 0, "hook_won": 0, "hook_rejected": 0,
            "hook_auctions": 0, "hook_timeout_auctions": 0,
            "pbs_called": 0, "pbs_bids": 0, "bought_via_others": 0,
            "syncs": 0, "requests": 0, "failed": 0, "failed_kinds": Counter(),
        }
    )  # fmt: skip
    responses = data.responses_by_row()

    for r in data.requests:
        if not r["vendor"]:
            continue
        row = rows[r["vendor"]]
        row["category"] = row["category"] or r["category"]
        row["requests"] += 1
        kind = failure_kind(r)
        if kind:
            row["failed"] += 1
            row["failed_kinds"][kind] += 1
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
            row["bid_responses"] += 1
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

    for name, counts in hook_counts(data).items():
        rows[name].update(counts.as_counts())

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
        row["p95_ms"] = _p95(latencies)
        row["failed_kinds"] = dict(row["failed_kinds"])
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


def _flag(level: str, topic: str, message: str, rule: str, **facts: Any) -> dict[str, Any]:
    """A flag for `winad check`: level, topic and message for people; `rule` and `facts`
    (the numbers behind the message) for the findings engine (analysis/findings.py)."""
    return {"level": level, "topic": topic, "message": message, "rule": rule, "facts": facts}


def flags(data: SessionData, table: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    silent: list[dict[str, Any]] = []
    for row in table:
        v = row["vendor"]
        c = bidder_counts(row)
        # Silent only when no source saw a bid (a missed hook must not hide real bids, and a
        # bidder that bid through Prebid Server did bid). The threshold applies per source;
        # fall back to the network when the hooks saw fewer than 5 bids requested (partial
        # hooks, a late attach). The network counts only responses it could read: a request
        # whose body was never stored says nothing.
        got = max(row["bids"], row["hook_bids"], row["pbs_bids"])
        if c["source"] == "hook" and c["asked"] >= 5:
            asked, source = c["asked"], "hook"
        else:
            asked, source = row["bid_responses"], "network"
        if asked >= 5 and got == 0:
            silent.append(
                {
                    "vendor": v,
                    "asked": asked,
                    "source": source,
                    "http_requests": row["bid_requests"],
                    "bought_via_others": row["bought_via_others"],
                }
            )
        # Timeouts and requests from the same source (hook, per bid): at most 100%.
        if c["source"] == "hook" and c["asked"] >= 5 and c["timeouts"] >= 0.1 * c["asked"]:
            pct = _pct(c["timeouts"], c["asked"])
            out.append(
                _flag(
                    "warn", v,
                    f"timed out on {c['timeouts']} of {c['asked']} bids requested ({pct}%, Prebid hooks)",
                    "bidder.timeouts", timeouts=c["timeouts"], requested=c["asked"], pct=pct,
                    late_bids=c["late_bids"], auctions=row["hook_auctions"],
                    timeout_auctions=row["hook_timeout_auctions"], http_requests=row["bid_requests"],
                    median_ms=row["median_ms"], p95_ms=row["p95_ms"],
                )
            )  # fmt: skip
        if row["requests"] >= 5 and row["failed"] >= 0.1 * row["requests"]:
            pct = _pct(row["failed"], row["requests"])
            out.append(
                _flag(
                    "warn", v, f"{row['failed']} of {row['requests']} requests failed ({pct}%)",
                    "vendor.failing", failed=row["failed"], requests=row["requests"], pct=pct,
                    kinds=row["failed_kinds"], category=row["category"],
                )
            )  # fmt: skip

    if silent:
        names = ", ".join(
            f"{s['vendor']} ({s['asked']}"
            + (f", bought {s['bought_via_others']} via others" if s["bought_via_others"] else "")
            + ")"
            for s in silent
        )
        out.insert(
            0,
            _flag(
                "warn", "no bids", f"{len(silent)} bidders were asked but never bid: {names}",
                "bidder.silent", bidders=silent,
            ),
        )  # fmt: skip

    unknown = Counter(
        r["host"]
        for r in data.requests
        if r["vendor"] == "Unknown Prebid bidder" and r["method"] == "POST"
    )
    for host, n in unknown.most_common(5):
        out.append(
            _flag(
                "warn", host, f"unknown bidder receiving bid requests ({n}); add it to rules.yaml",
                "bidder.unknown", host=host, requests=n,
            )
        )  # fmt: skip
    unclassified = Counter(
        r["host"]
        for r in data.requests
        if r["ad_context"]
        and not r["category"]
        and r["method"] == "POST"
        and not data.classifier.is_ignored(r["host"] or "")
    )
    for host, n in unclassified.most_common(5):
        out.append(
            _flag(
                "info", host, f"unclassified host receiving POSTs from the ad page ({n})",
                "host.unclassified_post", host=host, requests=n,
            )
        )  # fmt: skip

    video_offers = sum(1 for p in data.p("bid_request") if "video" in p["data"]["media"])
    gam_video = sum(1 for p in data.p("gam_request") if p["data"]["kind"] == "video")
    if video_offers and not gam_video:
        out.append(
            _flag(
                "info", "video",
                f"video slots offered in {video_offers} bid requests, but no GAM video (VAST) request was made",
                "video.no_gam_request", offers=video_offers,
            )
        )  # fmt: skip

    for e in data.events:
        if e["type"] == "adRenderFailed":
            out.append(
                _flag(
                    "warn", data.event_vendor(e) or "render",
                    f"ad render failed: {e.get('status') or 'unknown reason'}",
                    "render.failed", vendor=data.event_vendor(e), reason=e.get("status"),
                    ad_unit=e.get("ad_unit"), cpm=e.get("cpm"), currency=e.get("currency"),
                    event_id=e.get("id"),
                )
            )  # fmt: skip

    out.extend(_id_gaps(data))
    if not any(e["library"] == "prebid" for e in data.events):
        out.append(
            _flag(
                "info", "hooks",
                "no Prebid events from the hooks (session captured before the hooks existed, or they didn't attach)",
                "capture.hooks_missing", bid_requests=len(data.p("bid_request")),
            )
        )  # fmt: skip
    return out


def _id_gaps(data: SessionData) -> list[dict[str, Any]]:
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
                    "info", row["vendor"],
                    f"bid requests lack {', '.join(missing)} (each in 80%+ of all bid requests)",
                    "ids.missing", vendor=row["vendor"], requests=row["requests"],
                    missing=missing, common={provider(s): share for s, share in common.items()},
                )
            )  # fmt: skip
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
    counts = hook_counts(data).get(name, HookCounts()).as_counts()
    hook_bids = [e for e in hook_events if e["type"] == "bidResponse"]
    hooks = {
        # Per bid requested (ad unit x media type), like every hook count; see hook_counts.
        "requested": counts["hook_requested"],
        "bidder_requests": counts["hook_bidder_requests"],
        "bids": counts["hook_bids"],
        "no_bids": counts["hook_no_bids"],
        "timeouts": counts["hook_timeouts"],
        "late_bids": counts["hook_late_bids"],
        "won": counts["hook_won"],
        "rejected": counts["hook_rejected"],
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
    direct_rows = {p["request_row"] for p in direct_reqs}
    other = Counter(
        r["category"]
        for r in own
        if r["category"] not in ("identity",) and r["id"] not in direct_rows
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
    got = max(d["bids"], h["bids"], pbs["seat_bids"])
    never = " (never bid)" if not got else ""
    if h["requested"]:  # one source per sentence: hook counts are per bid requested
        parts.append(f"bids requested: {h['requested']}, bids: {h['bids']}{never} (hooks)")
        if d["bid_requests"]:
            parts.append(f"{d['bid_requests']} HTTP bid requests, {d['bids']} bids (network)")
    elif d["bid_requests"]:
        parts.append(f"bid requests: {d['bid_requests']}, bids: {d['bids']}{never}")
    if h["requested"] or d["bid_requests"]:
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

    # Tracking: VAST impression / quartile URLs matched against later requests (host and path,
    # since cache busters and macros change the query). Where several expected URLs share host
    # and path but name different events, as every GAM event does, the event parameter must
    # match too, or one fired event would mark them all.
    def key(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.hostname}{parts.path}"

    expected_urls: list[tuple[str, str]] = []
    for v in vasts:
        for ad in v["data"].get("ads", []):
            expected_urls.extend(("impression", url) for url in ad.get("impressions", []))
            for event, urls in (ad.get("tracking") or {}).items():
                if event in TRACKING_EVENTS:
                    expected_urls.extend((event, url) for url in urls)

    event_params_by_key: dict[str, set[tuple[tuple[str, str], ...]]] = defaultdict(set)
    for _, url in expected_urls:
        event_params_by_key[key(url)].add(_event_params(url))
    told_apart_by_params = {k for k, found in event_params_by_key.items() if len(found) > 1}

    fired = {key(r["url"]) for r in data.requests}
    fired_params: dict[str, list[set[tuple[str, str]]]] = defaultdict(list)
    for r in data.requests:
        if key(r["url"]) in told_apart_by_params:
            fired_params[key(r["url"])].append(set(_event_params(r["url"])))

    def was_fired(url: str) -> bool:
        url_key = key(url)
        if url_key in told_apart_by_params:
            # Only the event parameters the expected URL names must match: a fired URL may
            # carry more than the VAST template had.
            wanted = set(_event_params(url))
            return any(wanted <= params for params in fired_params[url_key])
        return url_key in fired

    tracking: Counter[str] = Counter()
    expected: Counter[str] = Counter()
    for event, url in expected_urls:
        expected[event] += 1
        tracking[event] += int(was_fired(url))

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
