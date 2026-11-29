"""Export summary tables from the WinAd store for the WinAd Run Review dashboard.

    uv run python tools/dashboard_export.py                    # every session
    uv run python tools/dashboard_export.py --last 5           # the 5 newest sessions
    uv run python tools/dashboard_export.py --db other.db --out some\\folder

Writes small CSV files (default: %LOCALAPPDATA%\\WinAd\\dashboard\\) that are safe to upload:
counts, sizes and timings by session, run, vendor, category and host only (hosts carry
no path or query). No URLs, query
strings, headers, cookies, bodies, IPs, IDs or console text leave the store.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import json
import sqlite3
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from winad.core.classifier import Classifier
from winad.paths import data_dir

UNCLASSIFIED = "unclassified"  # third-party traffic no rule matched: candidates for rules.yaml
FIRST_PARTY = "first_party"  # the app's own hosts (ignore_hosts) and file:/data: URLs

# Auction detection (heuristic, from request timing alone).
BID_CATEGORIES = ("ssp", "prebid_server")
BID_RESOURCE_TYPES = ("Fetch", "XHR")  # Image/Script requests from bidders are syncs, not bids
BURST_GAP_S = 2.0  # anchors closer than this belong to the same auction
TAIL_S = 2.0  # late bid responses counted after the last anchor


def _is_bid(r: Mapping[str, Any]) -> bool:
    return r["category"] in BID_CATEGORIES and r["resource_type"] in BID_RESOURCE_TYPES


def _is_gam_ad(r: Mapping[str, Any]) -> bool:
    return r["category"] == "ad_server" and "/gampad/ads" in (r["url"] or "")


def find_auctions(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Group bid traffic into auctions, per target, from timing alone.

    An auction is a burst of anchors (POST bid requests and GAM ad requests, each within
    BURST_GAP_S of the last) that holds at least one POST bid. Its window runs from the first
    anchor to TAIL_S after the last one (capped at the next auction), and every Fetch/XHR bid
    request inside it counts, GET included. The first auction on a target is a page_load,
    later ones are refreshes.
    """
    by_target: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["wall_time"] is not None:
            by_target[r["cdp_session_id"] or ""].append(r)

    auctions: list[dict[str, Any]] = []
    for target, rs in by_target.items():
        rs.sort(key=lambda r: r["wall_time"])
        bursts: list[list[Mapping[str, Any]]] = []
        for r in rs:
            if not ((_is_bid(r) and r["method"] == "POST") or _is_gam_ad(r)):
                continue
            if bursts and r["wall_time"] - bursts[-1][-1]["wall_time"] <= BURST_GAP_S:
                bursts[-1].append(r)
            else:
                bursts.append([r])
        bursts = [b for b in bursts if any(_is_bid(r) and r["method"] == "POST" for r in b)]

        for i, burst in enumerate(bursts):
            start, end = burst[0]["wall_time"], burst[-1]["wall_time"]
            stop = end + TAIL_S
            if i + 1 < len(bursts):
                stop = min(stop, bursts[i + 1][0]["wall_time"] - 1e-9)
            window = [r for r in rs if start <= r["wall_time"] <= stop]
            bids: dict[str, dict[str, int]] = {}
            for r in window:
                if _is_bid(r):
                    b = bids.setdefault(r["vendor"] or UNCLASSIFIED, {"n": 0, "failed": 0})
                    b["n"] += 1
                    b["failed"] += r["outcome"] in ("failed", "incomplete")
            auctions.append(
                {
                    "target": target,
                    "trigger": "page_load" if i == 0 else "refresh",
                    "start": start,
                    "end": max(r["wall_time"] for r in window),
                    "bids": bids,
                    "gam_calls": sum(_is_gam_ad(r) for r in window),
                }
            )
    auctions.sort(key=lambda a: a["start"])
    return auctions


def iso(ts: float | None) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def pct(values: list[float], q: float) -> float | str:
    if not values:
        return ""
    if len(values) == 1:
        return round(values[0], 1)
    return round(statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1], 1)


def status_class(status: int | None, outcome: str | None) -> str:
    if status is None:
        return "none" if outcome != "open" else "open"
    return f"{status // 100}xx"


def export(db: Path, out: Path, last: int | None) -> dict[str, int]:
    classifier = Classifier.load_default()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = "SELECT * FROM sessions ORDER BY started_at DESC"
    sessions = con.execute(q + (f" LIMIT {int(last)}" if last else "")).fetchall()
    session_ids = [s["id"] for s in sessions]
    if not session_ids:
        raise SystemExit(f"No sessions in {db}")
    marks = ",".join("?" * len(session_ids))
    runs = con.execute(
        f"SELECT * FROM runs WHERE session_id IN ({marks}) ORDER BY started_at", session_ids
    ).fetchall()
    run_session = {r["id"]: r["session_id"] for r in runs}
    run_start = {r["id"]: r["started_at"] for r in runs}
    run_ids = list(run_session)
    rmarks = ",".join("?" * len(run_ids)) or "NULL"

    reqs = con.execute(
        f"""SELECT run_id, kind, host, resource_type, vendor, category, wall_time, duration_ms,
                   status, outcome, encoded_data_length, method, url, cdp_session_id
            FROM requests WHERE run_id IN ({rmarks})""",
        run_ids,
    ).fetchall()
    consoles = con.execute(
        f"SELECT run_id, kind, level, COUNT(*) AS n FROM console WHERE run_id IN ({rmarks}) "
        "GROUP BY run_id, kind, level",
        run_ids,
    ).fetchall()
    targets = con.execute(
        f"SELECT run_id, type, COUNT(*) AS n, SUM(attached_late) AS late FROM targets "
        f"WHERE run_id IN ({rmarks}) GROUP BY run_id, type",
        run_ids,
    ).fetchall()

    out.mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}

    def write(name: str, header: list[str], rows: list[list[Any]]) -> None:
        with (out / name).open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        written[name] = len(rows)

    # Per-run aggregates used by several tables.
    per_run: dict[int, dict[str, Any]] = defaultdict(
        lambda: {"requests": 0, "ad": 0, "failed": 0, "bytes": 0, "ad_bytes": 0, "vendors": set()}
    )
    vendor: dict[tuple, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "failed": 0, "bytes": 0, "dur": [], "first": None}
    )
    timeline: dict[tuple, int] = defaultdict(int)
    hosts: dict[tuple, dict[str, int]] = defaultdict(lambda: {"n": 0, "failed": 0, "bytes": 0})
    outcomes: dict[tuple, int] = defaultdict(int)

    for r in reqs:
        run = r["run_id"]
        cat = r["category"] or (
            FIRST_PARTY if not r["host"] or classifier.is_ignored(r["host"]) else UNCLASSIFIED
        )
        ven = r["vendor"] or ""
        failed = r["outcome"] in ("failed", "incomplete")
        size = r["encoded_data_length"] or 0
        offset = (r["wall_time"] - run_start[run]) if r["wall_time"] else None
        pr = per_run[run]
        pr["requests"] += 1
        pr["failed"] += failed
        pr["bytes"] += size
        if r["category"]:
            pr["ad"] += 1
            pr["ad_bytes"] += size
        if ven:
            pr["vendors"].add(ven)
            v = vendor[(run, ven, cat)]
            v["n"] += 1
            v["failed"] += failed
            v["bytes"] += size
            if r["duration_ms"] is not None and r["outcome"] == "finished":
                v["dur"].append(r["duration_ms"])
            if offset is not None and (v["first"] is None or offset < v["first"]):
                v["first"] = offset
        if offset is not None:
            timeline[(run, int(max(offset, 0) // 60), cat)] += 1
        h = hosts[(run, r["host"] or "", ven, cat)]
        h["n"] += 1
        h["failed"] += failed
        h["bytes"] += size
        outcomes[
            (
                run,
                cat,
                r["resource_type"] or "",
                r["outcome"] or "",
                status_class(r["status"], r["outcome"]),
            )
        ] += 1

    console_by_run: dict[int, dict[str, int]] = defaultdict(
        lambda: {"errors": 0, "warnings": 0, "total": 0}
    )
    for c in consoles:
        cb = console_by_run[c["run_id"]]
        cb["total"] += c["n"]
        if c["level"] == "error":
            cb["errors"] += c["n"]
        elif c["level"] == "warning":
            cb["warnings"] += c["n"]
    targets_by_run: dict[int, dict[str, int]] = defaultdict(lambda: {"total": 0, "late": 0})
    for t in targets:
        tb = targets_by_run[t["run_id"]]
        tb["total"] += t["n"]
        tb["late"] += t["late"] or 0

    def run_stats(r: sqlite3.Row) -> dict[str, Any]:
        try:
            return json.loads(r["stats"] or "{}")
        except ValueError:
            return {}

    session_label = {s["id"]: s["label"] or f"session {s['id']}" for s in sessions}

    # runs.csv
    run_rows = []
    for r in runs:
        st = run_stats(r)
        pauses = st.get("pauses", {})
        bodies = st.get("bodies", {})
        pr, cb, tb = per_run[r["id"]], console_by_run[r["id"]], targets_by_run[r["id"]]
        end = r["ended_at"]
        run_rows.append(
            [
                r["session_id"],
                session_label[r["session_id"]],
                r["id"],
                iso(r["started_at"]),
                iso(end),
                round((end - r["started_at"]) / 60, 1) if end else "",
                r["end_reason"] or "",
                r["app_version"] or "",
                (r["browser"] or "").split("/")[-1] if r["browser"] else "",
                pr["requests"],
                pr["ad"],
                pr["failed"],
                round(pr["bytes"] / 1e6, 2),
                round(pr["ad_bytes"] / 1e6, 2),
                len(pr["vendors"]),
                tb["total"],
                tb["late"],
                cb["total"],
                cb["errors"],
                cb["warnings"],
                pauses.get("median_ms", ""),
                pauses.get("p95_ms", ""),
                pauses.get("max_ms", ""),
                bodies.get("response_error", 0),
            ]
        )
    write(
        "runs.csv",
        [
            "session_id",
            "session",
            "run_id",
            "started",
            "ended",
            "minutes",
            "end_reason",
            "app_version",
            "browser",
            "requests",
            "ad_requests",
            "failed",
            "mb",
            "ad_mb",
            "vendors",
            "targets",
            "late_attaches",
            "console",
            "console_errors",
            "console_warnings",
            "resume_ack_median_ms",
            "resume_ack_p95_ms",
            "resume_ack_max_ms",
            "body_errors",
        ],
        run_rows,
    )

    # sessions.csv
    sess_rows = []
    for s in sessions:
        rs = [r for r in runs if r["session_id"] == s["id"]]
        agg = {
            k: sum(per_run[r["id"]][k] for r in rs) for k in ("requests", "ad", "failed", "bytes")
        }
        vendors = set().union(*(per_run[r["id"]]["vendors"] for r in rs)) if rs else set()
        writer: dict[str, Any] = {}
        with contextlib.suppress(ValueError):
            writer = json.loads(s["stats"] or "{}").get("writer", {})
        end = s["ended_at"]
        sess_rows.append(
            [
                s["id"],
                session_label[s["id"]],
                s["profile"],
                iso(s["started_at"]),
                iso(end),
                round((end - s["started_at"]) / 60, 1) if end else "",
                s["end_reason"] or "",
                len(rs),
                agg["requests"],
                agg["ad"],
                agg["failed"],
                round(agg["bytes"] / 1e6, 2),
                len(vendors),
                sum(console_by_run[r["id"]]["errors"] for r in rs),
                sum(targets_by_run[r["id"]]["late"] for r in rs),
                writer.get("dropped", ""),
                writer.get("failed", ""),
            ]
        )
    write(
        "sessions.csv",
        [
            "session_id",
            "session",
            "profile",
            "started",
            "ended",
            "minutes",
            "end_reason",
            "runs",
            "requests",
            "ad_requests",
            "failed",
            "mb",
            "vendors",
            "console_errors",
            "late_attaches",
            "writer_dropped",
            "writer_failed",
        ],
        sess_rows,
    )

    write(
        "vendors.csv",
        [
            "session_id",
            "run_id",
            "vendor",
            "category",
            "requests",
            "failed",
            "kb",
            "median_ms",
            "p95_ms",
            "first_seen_s",
        ],
        [
            [
                run_session[run],
                run,
                ven,
                cat,
                v["n"],
                v["failed"],
                round(v["bytes"] / 1e3, 1),
                pct(v["dur"], 50),
                pct(v["dur"], 95),
                round(v["first"], 1) if v["first"] is not None else "",
            ]
            for (run, ven, cat), v in sorted(vendor.items(), key=lambda kv: (kv[0][0], -kv[1]["n"]))
        ],
    )
    write(
        "timeline.csv",
        ["session_id", "run_id", "minute", "category", "requests"],
        [
            [run_session[run], run, minute, cat, n]
            for (run, minute, cat), n in sorted(timeline.items())
        ],
    )
    write(
        "hosts.csv",
        ["session_id", "run_id", "host", "vendor", "category", "requests", "failed", "kb"],
        [
            [run_session[run], run, host, ven, cat, h["n"], h["failed"], round(h["bytes"] / 1e3, 1)]
            for (run, host, ven, cat), h in sorted(
                hosts.items(), key=lambda kv: (kv[0][0], -kv[1]["n"])
            )
        ],
    )
    write(
        "outcomes.csv",
        [
            "session_id",
            "run_id",
            "category",
            "resource_type",
            "outcome",
            "status_class",
            "requests",
        ],
        [[run_session[k[0]], *k, n] for k, n in sorted(outcomes.items())],
    )
    # auctions.csv: one row per detected auction (URLs and target IDs stay in the store).
    auction_rows: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in reqs:
        if r["category"] in (*BID_CATEGORIES, "ad_server"):
            auction_rows[r["run_id"]].append(dict(r))
    auction_out = []
    for run in run_ids:
        for n, a in enumerate(find_auctions(auction_rows.get(run, [])), 1):
            bids = a["bids"]
            auction_out.append(
                [
                    run_session[run],
                    run,
                    n,
                    a["trigger"],
                    round(a["start"] - run_start[run], 1),
                    round(a["end"] - a["start"], 1),
                    len(bids),
                    sum(b["n"] for b in bids.values()),
                    sum(b["failed"] for b in bids.values()),
                    a["gam_calls"],
                    ";".join(sorted(bids)),
                ]
            )
    write(
        "auctions.csv",
        [
            "session_id",
            "run_id",
            "auction",
            "trigger",
            "start_s",
            "duration_s",
            "bidders",
            "bid_requests",
            "bid_failed",
            "gam_calls",
            "bidder_list",
        ],
        auction_out,
    )
    write(
        "console.csv",
        ["session_id", "run_id", "kind", "level", "entries"],
        [
            [run_session[c["run_id"]], c["run_id"], c["kind"], c["level"] or "", c["n"]]
            for c in consoles
        ],
    )
    con.close()
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--db", type=Path, help="store to read (default: the WinAd store)")
    parser.add_argument(
        "--out", type=Path, help="folder for the CSVs (default: <WinAd>\\dashboard)"
    )
    parser.add_argument("--last", type=int, help="only the N newest sessions")
    args = parser.parse_args(argv)
    db = args.db or data_dir() / "winad.db"
    if not db.exists():
        print(f"No store at {db}", file=sys.stderr)
        return 1
    out = args.out or data_dir() / "dashboard"
    written = export(db, out, args.last)
    for name, n in written.items():
        print(f"  {name:14s} {n:>7,d} rows")
    print(f"Wrote {len(written)} files to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
