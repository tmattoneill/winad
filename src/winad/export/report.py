"""`winad report`: one self-contained HTML file per session.

No external requests (inline CSS, images as data URIs), light and dark themes, and every
captured value escaped. Ad markup is shown as escaped source, never rendered: rendering it
would fire impression and tracking pixels. The file holds captured data, so treat it like a
recording: keep it local.
"""

from __future__ import annotations

import base64
from datetime import datetime
from html import escape
from typing import Any

from winad import __version__
from winad.analysis import checks, creatives
from winad.storage.db import Store

GALLERY_MAX = 80
IMAGE_INLINE_MAX = 400 * 1024

CSS = """
:root { --bg:#fbfbfa; --fg:#1d1d1f; --muted:#6b6b70; --line:#e3e3e0; --card:#ffffff;
  --warn:#9a5b00; --warn-bg:#fff4e0; --info:#215f9a; --info-bg:#e8f1fb; --bad:#b3261e;
  --good:#1e7a3c; --accent:#3b5bdb; }
@media (prefers-color-scheme: dark) { :root { --bg:#151517; --fg:#ececee; --muted:#9a9aa1;
  --line:#2c2c30; --card:#1d1d20; --warn:#f2b45a; --warn-bg:#3a2a10; --info:#8ab8ec;
  --info-bg:#132538; --bad:#ff8a80; --good:#7bd88f; --accent:#8ea2ff; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
  font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
main { max-width:1180px; margin:0 auto; padding:24px 16px 64px; }
h1 { font-size:22px; margin:0 0 4px; } h2 { font-size:17px; margin:32px 0 10px; }
.sub { color:var(--muted); margin:0 0 16px; }
.stats { display:grid; grid-template-columns:repeat(auto-fill,minmax(150px,1fr)); gap:10px; }
.stat { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:10px 12px; }
.stat b { display:block; font-size:20px; font-variant-numeric:tabular-nums; }
.stat span { color:var(--muted); font-size:12px; }
.flag { border-radius:6px; padding:7px 10px; margin:6px 0; }
.flag.warn { background:var(--warn-bg); color:var(--warn); }
.flag.info { background:var(--info-bg); color:var(--info); }
.wrap { overflow-x:auto; border:1px solid var(--line); border-radius:8px; background:var(--card); }
table { border-collapse:collapse; width:100%; font-variant-numeric:tabular-nums; }
th, td { padding:6px 10px; border-bottom:1px solid var(--line); text-align:right; white-space:nowrap; }
th { font-weight:600; color:var(--muted); font-size:12px; position:sticky; top:0; background:var(--card); }
td:first-child, th:first-child, td.l, th.l { text-align:left; }
tr.dim td { color:var(--muted); } tr.hot td { color:var(--warn); } tr.bad td { color:var(--bad); }
td.detail { text-align:left; white-space:normal; color:var(--muted); font-size:12px; }
.gallery { display:grid; grid-template-columns:repeat(auto-fill,minmax(180px,1fr)); gap:12px; }
.gallery figure { margin:0; background:var(--card); border:1px solid var(--line); border-radius:8px;
  padding:8px; }
.gallery img { display:block; max-width:100%; max-height:220px; margin:0 auto 6px;
  background:repeating-conic-gradient(#8881 0 25%,#0000 0 50%) 50%/16px 16px; }
.gallery figcaption { font-size:12px; color:var(--muted); word-break:break-all; }
details { background:var(--card); border:1px solid var(--line); border-radius:8px; margin:6px 0; }
summary { cursor:pointer; padding:8px 10px; }
pre { margin:0; padding:10px; overflow-x:auto; font-size:12px; white-space:pre-wrap;
  word-break:break-all; border-top:1px solid var(--line); }
footer { color:var(--muted); font-size:12px; margin-top:40px; }
"""


def _n(value: Any) -> str:
    if value in (None, 0, "", [], {}):
        return "–"
    if isinstance(value, float):
        return f"{value:g}"
    return escape(str(value))


def _kv(d: dict[str, Any] | None, limit: int = 8) -> str:
    if not d:
        return "–"
    return escape(", ".join(f"{k} {v}" for k, v in list(d.items())[:limit]))


def _table(headers: list[str], rows: list[tuple[list[str], str]], left: int = 1) -> str:
    head = "".join(
        f'<th class="{"l" if i < left else ""}">{escape(h)}</th>' for i, h in enumerate(headers)
    )
    body = "".join(
        f'<tr class="{cls}">' + "".join(f'<td class="{"l" if i < left else ""}">{c}</td>' for i, c in enumerate(cells)) + "</tr>"
        for cells, cls in rows
    )  # fmt: skip
    return f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _when(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%d %b %Y %H:%M") if ts else "–"


def build_report(store: Store, session_id: int) -> str:
    session = store.db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if session is None:
        raise ValueError(f"no session {session_id}")
    data = checks.SessionData.load(store, session_id)
    o = checks.overview(data)
    video = checks.video(data)
    ids = checks.ids(data)
    t = o["totals"]
    minutes = (session["ended_at"] - session["started_at"]) / 60 if session["ended_at"] else None
    label = f" · {escape(session['label'])}" if session["label"] else ""
    parts = [
        f"<h1>WinAd session {session_id}{label}</h1>",
        f'<p class="sub">{escape(session["profile"])} · {_when(session["started_at"])}'
        f"{f' · {minutes:.0f} min' if minutes else ''} · ended: {escape(session['end_reason'] or 'running')}"
        f" · Prebid {escape(', '.join(t['prebid_versions']) or 'not seen')}</p>",
        '<div class="stats">'
        + "".join(
            f'<div class="stat"><b>{_n(v)}</b><span>{escape(k)}</span></div>'
            for k, v in (
                ("requests", t["requests"]),
                ("ad requests", t["ad_requests"]),
                ("from the ad page", t["ad_context_requests"]),
                ("bid requests", t["bid_requests"]),
                ("bids", t["bids"]),
                ("GAM requests", t["gam_requests"]),
                ("Prebid auctions", t["auctions"]),
                ("hook events", t["hook_events"]),
            )
        )  # fmt: skip
        + "</div>",
        "<h2>Flags</h2>",
        "".join(
            f'<div class="flag {escape(f["level"])}"><b>{escape(f["topic"])}</b>: {escape(f["message"])}</div>'
            for f in o["flags"]
        )
        or '<p class="sub">No flags.</p>',
        "<h2>Bidders</h2>",
        _bidders(o["vendors"]),
        '<p class="sub">asked / bids: the larger of network parsing and the Prebid hooks · via PBS: calls from Prebid Server / its bids · bought: bids won through other SSPs</p>',
        "<h2>Video funnel</h2>",
        _video(video),
        "<h2>User IDs in bid requests</h2>",
        _ids(ids),
        "<h2>Creatives</h2>",
        _gallery(store, session_id),
        _markup(store, session_id, data),
        "<h2>Other vendors</h2>",
        _table(
            ["vendor", "category", "requests", "failed"],
            [
                (
                    [
                        escape(r["vendor"]),
                        escape(r["category"] or "–"),
                        _n(r["requests"]),
                        _n(r["failed"]),
                    ],
                    "hot" if r["requests"] >= 5 and r["failed"] >= 0.5 * r["requests"] else "",
                )
                for r in o["other_vendors"]
            ],  # fmt: skip
            left=2,
        ),
        "<h2>Console errors</h2>",
        _console(store, session_id),
        f"<footer>Generated by WinAd {escape(__version__)} on {_when(datetime.now().timestamp())}. "
        "Contains captured data (IDs, URLs); keep it local. Ad markup is shown as text and never rendered.</footer>",
    ]
    title = f"WinAd session {session_id}"
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{CSS}</style></head>"
        f"<body><main>{''.join(parts)}</main></body></html>"
    )


def _bidders(rows: list[dict[str, Any]]) -> str:
    out = []
    for r in rows:
        asked = max(r["bid_requests"], r["hook_requested"])
        bids = max(r["bids"], r["hook_bids"])
        via = f"{r['pbs_called']}/{r['pbs_bids']}" if r["pbs_called"] or r["pbs_bids"] else "–"
        cls = "hot" if asked >= 5 and not bids else ""
        out.append((
            [escape(r["vendor"]), _n(asked), _n(bids), _n(max(r["no_bids"], r["hook_no_bids"])),
             _n(r["hook_timeouts"]), _n(r["hook_won"]), escape(via), _n(r["bought_via_others"]),
             _n(r["failed"]), _n(r["median_ms"])],
            cls,
        ))  # fmt: skip
    return _table(
        [
            "vendor",
            "asked",
            "bids",
            "no bid",
            "timeouts",
            "won",
            "via PBS",
            "bought",
            "failed",
            "median ms",
        ],
        out,
    )


def _video(v: dict[str, Any]) -> str:
    rows = []
    for s in v["steps"]:
        detail = s["detail"]
        text = "; ".join(
            f"{escape(k)}: {_kv(x) if isinstance(x, dict) else _n(x)}" for k, x in detail.items()
        )
        cls = "bad" if s["step"] == v["break"] else ("dim" if not s["count"] else "")
        count = "n/a" if s["count"] is None else _n(s["count"])
        rows.append(([escape(s["step"]), count, f'<span class="detail">{text}</span>'], cls))
    table = _table(["step", "count", "detail"], rows)
    note = ""
    if v["break"]:
        note += f'<div class="flag warn">The funnel stops at: <b>{escape(v["break"])}</b></div>'
    if v.get("skipped"):
        note += f'<p class="sub">Skipped (later steps still happened): {escape(", ".join(v["skipped"]))}</p>'
    return table + note


def _ids(ids: dict[str, Any]) -> str:
    sources = list(ids["overall"])[:10]
    names = [ids["providers"].get(s, s) for s in sources]
    rows = [(["<b>all bidders</b>", "", *[_n(ids["overall"][s]) for s in sources]], "")]
    for b in ids["bidders"]:
        rows.append(
            (
                [
                    escape(b["vendor"]),
                    _n(b["requests"]),
                    *[_n(b["sources"].get(s)) for s in sources],
                ],
                "",
            )
        )
    return (
        _table(["bidder", "requests", *names], rows)
        + '<p class="sub">% of each bidder\'s bid requests carrying the ID</p>'
    )


def _gallery(store: Store, session_id: int) -> str:
    imgs = creatives.images(store, session_id)
    if not imgs:
        return '<p class="sub">No image creatives stored (sessions captured before Phase 2 keep only hashes).</p>'
    figures = []
    for img in imgs[:GALLERY_MAX]:
        blob = store.blob(img["sha256"])
        if blob is None or len(blob["data"]) > IMAGE_INLINE_MAX:
            continue
        mime = (img["mime_type"] or "image/png").split(";")[0]
        if mime == "image/svg+xml":
            continue  # SVG can carry script; listed in `winad creatives` instead
        src = f"data:{escape(mime)};base64,{base64.b64encode(blob['data']).decode('ascii')}"
        dims = f"{img['width']}×{img['height']}" if img["width"] else "?"
        vendors = ", ".join(img["vendors"]) or (img["hosts"][0] if img["hosts"] else "")
        figures.append(
            f'<figure><img src="{src}" alt="creative {escape(img["sha256"][:8])}" loading="lazy">'
            f"<figcaption>{escape(dims)} · seen {img['seen']}× · {escape(vendors)}</figcaption></figure>"
        )
    more = (
        f'<p class="sub">Showing {len(figures)} of {len(imgs)}; `winad creatives --out DIR` exports all.</p>'
        if len(imgs) > GALLERY_MAX
        else ""
    )
    return f'<div class="gallery">{"".join(figures)}</div>{more}'


def _markup(store: Store, session_id: int, data: checks.SessionData) -> str:
    marks = creatives.markup(store, session_id, data.classifier)
    if not marks:
        return ""
    items = []
    for m in marks[:40]:
        head = (
            f"{escape(m['kind'].upper())} · {escape(m['vendor'] or '?')}"
            f"{" · bidder's bid " + format(m['price'], 'g') if m['price'] is not None else ''}"
            f"{' · ' + escape(m['size']) if m['size'] else ''}"
            f"{' · ' + escape(', '.join(m['adomain'][:2])) if m['adomain'] else ''}"
            f"{' · bought by ' + escape(', '.join(m['buyers'])) if m['buyers'] else ''}"
        )
        source = m["markup"][:4000]
        items.append(f"<details><summary>{head}</summary><pre>{escape(source)}</pre></details>")
    return f'<h2>Creatives inside bids</h2><p class="sub">Shown as source; never rendered.</p>{"".join(items)}'


def _console(store: Store, session_id: int) -> str:
    rows = store.db.execute(
        """SELECT c.kind, substr(c.text, 1, 300) AS text, COUNT(*) AS n, MIN(c.url) AS url
           FROM console c JOIN runs r ON r.id = c.run_id
           WHERE r.session_id = ? AND c.level = 'error'
           GROUP BY substr(c.text, 1, 120) ORDER BY n DESC LIMIT 25""",
        (session_id,),
    ).fetchall()
    if not rows:
        return '<p class="sub">No console errors.</p>'
    return _table(
        ["count", "kind", "message"],
        [
            (
                [
                    _n(r["n"]),
                    escape(r["kind"]),
                    f'<span class="detail">{escape(r["text"] or "")}</span>',
                ],
                "",
            )
            for r in rows
        ],
        left=0,
    )
