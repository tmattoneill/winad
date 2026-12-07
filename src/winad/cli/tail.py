"""`winad tail`: follow a capture from another terminal by polling the database.

WAL mode lets this reader run beside the capture's writer. Requests appear when they complete
(the store is insert-only); Prebid/GPT hook events as they arrive.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from rich.console import Console
from rich.text import Text

from winad.storage.db import Store


@dataclass
class TailState:
    last_request: int = 0
    last_event: int = 0


def start_state(store: Store) -> TailState:
    """Begin after everything already stored."""
    req = store.db.execute("SELECT COALESCE(MAX(id), 0) FROM requests").fetchone()[0]
    ev = store.db.execute("SELECT COALESCE(MAX(id), 0) FROM ad_events").fetchone()[0]
    return TailState(req, ev)


def poll(
    store: Store,
    state: TailState,
    *,
    vendor: str | None = None,
    category: str | None = None,
    ads_only: bool = True,
) -> list[tuple[float, str, str, str]]:
    """New (time, tag, text, style) lines since the last poll, oldest first."""
    # Read the newest id first and fetch only up to it. The capture commits rows between our
    # statements, and a cursor taken from a later query than the rows would pass over them.
    newest = store.db.execute("SELECT COALESCE(MAX(id), 0) FROM requests").fetchone()[0]
    where: list[str] = ["q.id > ?", "q.id <= ?"]
    args: list[Any] = [state.last_request, newest]
    if ads_only:
        where.append("(q.category IS NOT NULL OR q.ad_context = 1)")
    if vendor:
        where.append("q.vendor LIKE ?")
        args.append(f"%{vendor}%")
    if category:
        where.append("q.category = ?")
        args.append(category)
    lines: list[tuple[float, str, str, str]] = []
    for q in store.db.execute(
        f"""SELECT q.id, q.wall_time, q.vendor, q.category, q.status, q.outcome, q.url,
                   q.duration_ms, q.error_text, q.canceled
            FROM requests q WHERE {" AND ".join(where)} ORDER BY q.id""",
        args,
    ):
        lines.append(_request_line(q))
    state.last_request = max(state.last_request, newest)
    for e in store.db.execute(
        "SELECT * FROM ad_events WHERE id > ? ORDER BY id", (state.last_event,)
    ):
        state.last_event = max(state.last_event, e["id"])
        if vendor and vendor.lower() not in (e["vendor"] or e["bidder"] or "").lower():
            continue
        line = _event_line(e)
        if line:
            lines.append(line)
    lines.sort(key=lambda line: line[0])
    return lines


def _request_line(q: Any) -> tuple[float, str, str, str]:
    who = q["vendor"] or "(ad page)"
    ms = f"{q['duration_ms']:.0f} ms" if q["duration_ms"] is not None else ""
    if q["outcome"] == "failed" and not q["canceled"]:
        return (q["wall_time"] or 0, "FAIL", f"{who}  {q['error_text'] or ''}  {q['url']}", "red")
    status = q["status"] if q["status"] is not None else "-"
    style = "yellow" if isinstance(q["status"], int) and q["status"] >= 400 else ""
    return (q["wall_time"] or 0, "REQ", f"{who}  {status}  {ms}  {q['url']}", style)


def _event_line(e: Any) -> tuple[float, str, str, str] | None:
    who = e["bidder"] or ""
    unit = e["ad_unit"] or ""
    t = e["wall_time"] or 0
    if e["type"] == "bidResponse":
        cpm = f"{e['cpm']:.2f}" if e["cpm"] is not None else "?"
        price = f"Prebid CPM {cpm} {e['currency'] or ''}".strip()
        return (t, "BID", f"{who} {e['size'] or ''} {price}  {unit}", "green")
    if e["type"] == "noBid":
        return (t, "NOBID", f"{who}  {unit}", "dim")
    if e["type"] == "bidTimeout":
        return (t, "TMOUT", f"{who}  {unit}", "yellow")
    if e["type"] == "bidWon":
        price = f"Prebid CPM {e['cpm']} {e['currency'] or ''}".strip() if e["cpm"] else ""
        return (t, "WIN", f"{who} {price}  {unit}", "bold green")
    if e["type"] == "slotRenderEnded":
        return (t, "GAM", f"{unit}  {e['status'] or ''}", "cyan")
    if e["type"] == "adRenderFailed":
        return (t, "RFAIL", f"{who} {e['status'] or ''}  {unit}", "bold red")
    return None


def follow(store: Store, console: Console, *, interval: float = 0.5, **filters: Any) -> None:
    """Print new lines until interrupted."""
    state = start_state(store)
    console.print(Text("Following new ad traffic (Ctrl+C to stop) ...", style="bold"))
    while True:
        for t, tag, text, style in poll(store, state, **filters):
            stamp = datetime.fromtimestamp(t).strftime("%H:%M:%S") if t else "--:--:--"
            console.print(
                Text(f"{stamp} {tag:<5} {text}", style=style), no_wrap=True, overflow="ellipsis"
            )
        time.sleep(interval)
