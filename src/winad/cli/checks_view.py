"""Terminal rendering for `winad check` (analysis.checks results).

A table cell given as a str is Rich markup, and vendor and bidder names come from the traffic,
so each such cell goes through `escape`. Text objects need nothing.
"""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from winad.analysis import checks

LEVEL_STYLE = {"warn": "bold yellow", "info": "cyan", "error": "bold red"}


def _n(value: Any) -> str:
    if value in (None, 0, "", [], {}):
        return "-"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _prices(p: dict[str, Any] | None) -> str:
    return f"{p['min']:g} / {p['median']:g} / {p['max']:g}" if p else "-"


def _kv(d: dict[str, Any] | None, limit: int = 8) -> str:
    if not d:
        return "-"
    return ", ".join(f"{k} {v}" for k, v in list(d.items())[:limit])


def render_overview(console: Console, o: dict[str, Any]) -> None:
    t = o["totals"]
    versions = ", ".join(t["prebid_versions"]) or "not seen"
    console.print(
        Text(
            f"Session {o['session_id']}: {t['requests']} requests ({t['ad_requests']} ad, "
            f"{t['ad_context_requests']} from the ad page), {t['bid_requests']} bid requests, "
            f"{t['bids']} bids, {t['gam_requests']} GAM requests, {t['auctions']} Prebid "
            f"auctions (Prebid {versions})",
            style="bold",
        )
    )
    table = Table(
        title="Bidders (asked to t/o from one source per row: see src)", title_justify="left"
    )
    table.add_column("vendor", no_wrap=True, max_width=22, overflow="ellipsis")
    table.add_column("src")
    for name in (
        "asked",
        "bids",
        "no bid",
        "t/o",
        "won",
        "http",
        "via PBS",
        "bought",
        "fail",
        "ms",
    ):
        table.add_column(name, justify="right")
    for r in o["vendors"]:
        c = checks.bidder_counts(r)
        style = "yellow" if c["asked"] >= 5 and not max(r["bids"], r["hook_bids"]) else ""
        via = f"{r['pbs_called']}/{r['pbs_bids']}" if r["pbs_called"] or r["pbs_bids"] else "-"
        table.add_row(
            escape(r["vendor"]), "hook" if c["source"] == "hook" else "net", _n(c["asked"]),
            _n(c["bids"]), _n(c["no_bids"]), _n(c["timeouts"]), _n(r["hook_won"]),
            _n(r["bid_requests"]), via, _n(r["bought_via_others"]), _n(r["failed"]),
            _n(r["median_ms"]), style=style,
        )  # fmt: skip
    console.print(table)
    console.print(
        Text(
            "src hook = Prebid hooks, counted per bid requested (ad unit x media type); "
            "net = parsed network bid requests, counted per HTTP call. http = network bid "
            "requests; via PBS = calls from Prebid Server / bids it returned; bought = bids "
            "through other SSPs",
            style="dim",
        )
    )
    if o.get("other_vendors"):
        others = Table(
            title="Other vendors (syncs, measurement, libraries, ...)", title_justify="left"
        )
        others.add_column("vendor", no_wrap=True, max_width=26, overflow="ellipsis")
        others.add_column("category")
        for name in ("requests", "failed"):
            others.add_column(name, justify="right")
        for r in o["other_vendors"]:
            others.add_row(
                escape(r["vendor"]),
                escape(r["category"] or "-"),
                str(r["requests"]),
                _n(r["failed"]),
                style="yellow" if r["requests"] >= 5 and r["failed"] >= 0.5 * r["requests"] else "",
            )
        console.print(others)
    render_flags(console, o["flags"])


def render_flags(console: Console, flags: list[dict[str, str]]) -> None:
    if not flags:
        console.print(Text("No flags.", style="green"))
        return
    console.print(Text("Flags", style="bold"))
    for f in flags:
        console.print(
            Text(
                f"  [{f['level']}] {f['topic']}: {f['message']}",
                style=LEVEL_STYLE.get(f["level"], ""),
            )
        )


def render_vendor(console: Console, v: dict[str, Any]) -> None:
    codes = f" (Prebid codes: {', '.join(v['codes'])})" if v["codes"] else ""
    console.print(Text(f"{v['vendor']}{codes}", style="bold"))
    console.print(Text(f"  {v['verdict']}", style="bold cyan"))
    d, h = v["direct"], v["hooks"]
    table = Table(
        "",
        "network (per HTTP call)",
        "Prebid hooks (per bid)",
        title="Bidding direct",
        title_justify="left",
    )
    table.add_row("bid requests", _n(d["bid_requests"]), _n(h["requested"]))
    table.add_row("bids", _n(d["bids"]), _n(h["bids"]))
    table.add_row("no bids", _n(d["no_bids"]), _n(h["no_bids"]))
    table.add_row("timeouts", "", _n(h["timeouts"]))
    table.add_row("late bids (after timeout)", "", _n(h.get("late_bids")))
    table.add_row("won", "", _n(h["won"]))
    # Network: the bidder's bid in its own response. Hooks: the Prebid CPM (after conversion
    # and any bid adjustment). Neither is what was paid.
    table.add_row(
        "bidder's bid / Prebid CPM: min / median / max",
        _prices(d["bid_prices"]),
        _prices(h["bid_prices"]),
    )
    table.add_row(
        "latency median / p95 ms",
        f"{_n(d['latency_ms']['median'])} / {_n(d['latency_ms']['p95'])}",
        _n(h["time_to_respond_ms"]),
    )
    table.add_row("media requested", escape(_kv(d["media"])), escape(_kv(h["sources"])))
    table.add_row("sizes requested", escape(", ".join(d["sizes"])) or "-", "")
    table.add_row("floors", ", ".join(f"{f:g}" for f in d["floors"]) or "-", "")
    table.add_row("errors", _n(d["errors"]), _n(h["rejected"]) if h["rejected"] else "")
    console.print(table)
    pbs = v["via_prebid_server"]
    if pbs["called"] or pbs["seat_bids"]:
        console.print(Text(
            f"Via Prebid Server: called {pbs['called']} times (median {_n(pbs['response_ms'])} ms), "
            f"{pbs['seat_bids']} bids, Prebid Server's bids {_prices(pbs['seat_prices'])}"
        ))  # fmt: skip
        for err in pbs["errors"]:
            console.print(Text(f"  PBS error: {err}", style="yellow"))
    b = v["as_buyer"]
    if b["bids"]:
        console.print(
            Text(
                f"As a buyer: {b['bids']} bids through {_kv(b['through'])}; "
                f"those SSPs' bids {_prices(b['prices'])}"
            )
        )
    s = v["syncs"]
    if s["requests"]:
        console.print(
            Text(
                f"Syncs: {s['requests']} requests, statuses {_kv(s['statuses'])}, hosts {', '.join(s['hosts'])}"
            )
        )
    if v["other_requests"]:
        console.print(Text(f"Other traffic: {_kv(v['other_requests'])}"))
    for url in d["examples"]:
        console.print(Text(f"  e.g. {url}", style="dim"), no_wrap=True, overflow="ellipsis")


def render_video(console: Console, v: dict[str, Any]) -> None:
    table = Table("step", "count", "detail", title="Video funnel", title_justify="left")
    for s in v["steps"]:
        broken = s["step"] == v["break"]
        detail = s["detail"]
        text = (
            "; ".join(f"{k}: {_kv(x) if isinstance(x, dict) else _n(x)}" for k, x in detail.items())
            if isinstance(detail, dict)
            else str(detail)
        )
        table.add_row(
            escape(s["step"]),
            "n/a" if s["count"] is None else _n(s["count"]),
            escape(text),
            style="bold red" if broken else ("dim" if not s["count"] else ""),
        )
    console.print(table)
    if v["break"]:
        console.print(Text(f"The funnel stops at: {v['break']}", style="bold red"))
    if v.get("skipped"):
        console.print(
            Text(f"Skipped (later steps still happened): {', '.join(v['skipped'])}", style="dim")
        )


def render_ids(console: Console, ids: dict[str, Any]) -> None:
    sources = list(ids["overall"])[:8]
    names = [escape(ids["providers"].get(s, s)) for s in sources]
    table = Table(
        "bidder",
        "requests",
        *names,
        title="User IDs in bid requests (% of each bidder's requests)",
        title_justify="left",
    )
    table.add_row("all bidders", "", *[_n(ids["overall"][s]) for s in sources], style="bold")
    for row in ids["bidders"]:
        table.add_row(
            escape(row["vendor"]),
            str(row["requests"]),
            *[_n(row["sources"].get(s)) for s in sources],
        )
    console.print(table)
