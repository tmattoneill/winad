"""Creatives: the gallery and one creative in detail (what `winad creatives` answers).

GET /api/sessions/{id}/creatives?group=advertiser|bidder|size|none&kind=&all=
    {session_id, group, total, items: [creative], groups: [{key, count, served, unknown}],
     counts: {image, video, html, vast, icons_hidden}, video_media: [...]}
    Kind `video` is an ad video the app loaded; `video` links to its CDN file: {url, host,
    type, vendor, ad_system, title, advertiser, duration, first_seen, bytes}. The UI loads it
    only when Play is pressed. `has_video` marks a VAST that led to one of them.
    `kind` limits to image, video, html or vast (commas OR); `all=1` includes icons under 50 px.
    Creative: {id, kind, sha256, mime_type, width, height, size, bytes, served, first_seen,
    hosts, vendor, bidder, bid_vendor, bidder_vendor, buyer_seat, buyers, adomain,
    advertiser, price, currency, price_source: hook | bid response | null, crid, won, join:
    markup | frame | likely | vast | bid | gam | null, markup_id, markup_ids, request_rows, example_url, icon, group}. Images
    are fetched only from /api/blobs/{sha256}; `id` is the blob sha256 for images and the
    markup's sha256 for HTML / VAST. `buyer_seat` is a client bidder's own buyer seat (Index
    Exchange's numeric seat), never a bidder code. A VAST bid that carried only a URL (Prebid
    Server's cache) is kind vast with mime_type text/uri-list and the URL as its markup.
    `filled` is "google" for an ad Google filled itself (GAM backfill: no bid or price) and
    for the images it drew; then `ad_unit` is set, and `advertiser` is `destination`, the
    host its click URL leads to, not a declared advertiser domain.
GET /api/creatives/{sha256}?session=
    {session_id, item, markup: {kind, source: adm | vast_url | vast_cache | gam, text, length, clipped} | null,
     requests: [row], bids: [hook events with the same creative id],
     images: [creatives drawn by this markup]}
    The markup is text for display only (escaped by the UI, never rendered).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad.api.creatives_queries import GROUPS, MARKUP_CAP, build, grouped
from winad.api.freshness import analysis_stamp
from winad.api.store import BadRequest, NotFound, connect, resolve_session

KINDS = ("image", "video", "html", "vast")


def _flag(value: str | None) -> bool:
    return value in ("1", "true", "yes")


def _version(db: sqlite3.Connection, session_id: int) -> tuple[Any, ...]:
    """Changes when the session gains rows, is re-analysed or has bodies removed. The counts
    and ids miss analysis that re-labels rows in place (a vendor or category after a rules
    edit), which the stamp catches."""
    out: list[Any] = []
    for query in (
        "SELECT COUNT(*), MAX(q.id) FROM requests q JOIN runs u ON u.id = q.run_id",
        "SELECT COUNT(*), MAX(e.id) FROM ad_events e JOIN runs u ON u.id = e.run_id",
        """SELECT COUNT(*), SUM(p.version), SUM(length(p.data)) FROM parsed p
           JOIN requests q ON q.id = p.request_row JOIN runs u ON u.id = q.run_id""",
        """SELECT COUNT(b.codec), COUNT(b.blob_sha256), MAX(b.id) FROM bodies b
           JOIN requests q ON q.id = b.request_row JOIN runs u ON u.id = q.run_id""",
    ):
        out += db.execute(f"{query} WHERE u.session_id = ?", (session_id,)).fetchone()
    return (*out, analysis_stamp(db, session_id))


def _built(request: Request, db: sqlite3.Connection, session_id: int) -> dict[str, Any]:
    """Every creative of a session, icons included. The last answer is kept: it takes seconds
    and each card click needs it again. Callers must not change it. It lives on the app, and
    `clear_app_caches` drops it with the other results."""
    state = request.app.state
    classifier = state.classifier
    key = (session_id, _version(db, session_id))
    last = getattr(state, "creatives_built", None)
    if last and last[0] == key and last[1] is classifier:
        return last[2]
    data = build(db, session_id, classifier, include_icons=True)
    state.creatives_built = (key, classifier, data)
    return data


def list_creatives(request: Request) -> JSONResponse:
    params = request.query_params
    group = params.get("group") or "advertiser"
    if group not in GROUPS:
        raise BadRequest(f"group must be one of {', '.join(GROUPS)}.")
    kinds = {k.strip().lower() for k in (params.get("kind") or "").split(",") if k.strip()}
    if kinds - set(KINDS):
        raise BadRequest(f"kind takes {', '.join(KINDS)}.")
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.path_params["session"])
        data = _built(request, db, session_id)
    icons = _flag(params.get("all"))
    items = [dict(i) for i in data["items"] if icons or not i["icon"]]
    counts = {k: sum(1 for i in items if i["kind"] == k) for k in KINDS}
    counts["icons_hidden"] = len(data["items"]) - len(items)
    if kinds:
        items = [i for i in items if i["kind"] in kinds]
    groups = grouped(items, group)
    unpriced = sum(1 for i in items if i["price"] is None)
    return JSONResponse(
        {
            "session_id": session_id,
            "group": group,
            "total": len(items),
            "items": items,
            "groups": groups,
            "counts": counts,
            "unpriced": unpriced,
            "video_media": data["video_media"],
        }
    )


def creative_detail(request: Request) -> JSONResponse:
    sha = request.path_params["sha256"].lower()
    if not (len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)):
        raise BadRequest("Not a sha256.")
    with connect(request.app.state.db_path) as db:
        session_id = resolve_session(db, request.query_params.get("session"))
        data = _built(request, db, session_id)
        item = next((i for i in data["items"] if i["id"] == sha), None)
        if item is None:
            raise NotFound(f"Creative {sha[:12]} not found in session {session_id}.")
        rows = item["request_rows"][:200]
        marks = ",".join("?" * len(rows)) or "NULL"
        requests = [
            dict(r)
            for r in db.execute(
                f"""SELECT id, method, url, host, status, wall_time, resource_type, vendor
                    FROM requests WHERE id IN ({marks}) ORDER BY wall_time, id""",
                rows,
            )
        ]
    markup_id = sha if item["kind"] not in ("image", "video") else item["markup_id"]
    markup: dict[str, Any] | None = None
    if markup_id and markup_id in data["texts"]:
        text = data["texts"][markup_id]["markup"]
        markup = {
            "id": markup_id,
            "kind": data["texts"][markup_id]["kind"],
            "source": data["texts"][markup_id]["source"],
            "text": text[:MARKUP_CAP],
            "length": len(text),
            "clipped": len(text) > MARKUP_CAP,
        }
    hook = data["hooks"].get(item["crid"]) if item["crid"] else None
    images = (
        [i for i in data["items"] if i["kind"] == "image" and sha in i["markup_ids"]]
        if item["kind"] != "image"
        else []
    )
    images.sort(key=lambda i: -(i["width"] or 0) * (i["height"] or 0))  # the ad before its icons
    return JSONResponse(
        {
            "session_id": session_id,
            "item": item,
            "markup": markup,
            "requests": requests,
            "bids": hook["events"] if hook else [],
            "images": images,
        }
    )


routes: list[BaseRoute] = [
    Route("/api/sessions/{session}/creatives", list_creatives),
    Route("/api/creatives/{sha256}", creative_detail),
]
