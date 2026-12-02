"""The ads a session served: image creatives (stored once each), HTML and VAST markup from
bids, and video media files listed in VAST responses."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from winad.analysis.bids import load_json, normalise_bids
from winad.core.classifier import Classifier
from winad.core.images import extension, image_size
from winad.storage.codec import decompress
from winad.storage.db import Store

ICON_MAX = 50  # px: AdChoices marks, logos and spacers, listed only with --all


def images(store: Store, session_id: int, *, include_icons: bool = False) -> list[dict[str, Any]]:
    rows = store.db.execute(
        """SELECT bl.sha256, bl.mime_type, bl.size, bl.width, bl.height,
                  COUNT(*) AS seen, MIN(q.wall_time) AS first_seen,
                  GROUP_CONCAT(DISTINCT q.host) AS hosts, GROUP_CONCAT(DISTINCT q.vendor) AS vendors,
                  MIN(q.url) AS example_url
           FROM bodies b
           JOIN requests q ON q.id = b.request_row
           JOIN runs r ON r.id = q.run_id
           JOIN blobs bl ON bl.sha256 = b.blob_sha256
           WHERE r.session_id = ?
           GROUP BY bl.sha256
           ORDER BY seen DESC, bl.size DESC""",
        (session_id,),
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        if item["width"] is None and item["mime_type"] == "image/svg+xml":
            _svg_dims(store, item)  # blobs stored before SVG sizes were read
        w, h = item["width"], item["height"]
        # Under ICON_MAX px, or an empty body (a zero-byte "image" is a spacer, not a creative).
        item["icon"] = bool(w and h and max(w, h) < ICON_MAX) or not item["size"]
        item["hosts"] = (item["hosts"] or "").split(",")
        item["vendors"] = [v for v in (item["vendors"] or "").split(",") if v]
        if include_icons or not item["icon"]:
            out.append(item)
    return out


def _svg_dims(store: Store, item: dict[str, Any]) -> None:
    """Read an SVG's size from its stored data (read-only; the blob row is not updated)."""
    row = store.db.execute(
        "SELECT codec, data FROM blobs WHERE sha256 = ?", (item["sha256"],)
    ).fetchone()
    if row is None or row["data"] is None:
        return
    size = image_size(decompress(row["data"], row["codec"]))
    if size:
        item["width"], item["height"] = size


def text_of(data: bytes | None) -> str | None:
    return data.decode("utf-8", "replace") if data is not None else None


def markup(
    store: Store, session_id: int, classifier: Classifier | None = None
) -> list[dict[str, Any]]:
    """HTML and VAST creatives carried inside bid responses, de-duplicated by content. Bids
    come from `bids.normalise_bids` (dollar prices, bidder seat, IX buyer seat, size from the
    request's imp). A bid with only a VAST URL (Prebid Server's cache) is kind "vast" with
    `source` "vast_url" and the URL as its markup; otherwise `source` is "adm". `bids` lists
    each bid that carried the markup (bid id, seat, creative id, time) for matching wins."""
    classifier = classifier or Classifier.load_default()
    rows = store.db.execute(
        """SELECT q.id, q.url, q.vendor, q.wall_time, b.codec, b.data,
                  rb.codec AS req_codec, rb.data AS req_data FROM parsed p
           JOIN requests q ON q.id = p.request_row
           JOIN runs r ON r.id = q.run_id
           JOIN bodies b ON b.request_row = q.id AND b.direction = 'response' AND b.data IS NOT NULL
           LEFT JOIN bodies rb ON rb.request_row = q.id AND rb.direction = 'request'
           WHERE r.session_id = ? AND p.parser = 'bid_response'
             AND json_array_length(json_extract(p.data, '$.bids')) > 0""",
        (session_id,),
    ).fetchall()
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        body = load_json(decompress(row["data"], row["codec"]))
        request = (
            text_of(decompress(row["req_data"], row["req_codec"]))
            if row["req_data"] is not None
            else None
        )
        for bid in normalise_bids(body, url=row["url"], request=request, classifier=None):
            text = bid["markup"]
            if not text:
                continue
            sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            ref = {
                "bid_id": bid["bid_id"],
                "seat": bid["seat"],
                "crid": str(bid["crid"]) if bid["crid"] is not None else None,
                "t": row["wall_time"],
                "row": row["id"],
            }
            if sha in seen:
                seen[sha]["seen"] += 1
                seen[sha]["bids"].append(ref)
                continue
            vast_url = bid["markup_source"] == "vast_url"
            seen[sha] = {
                "sha256": sha,
                "kind": "vast" if vast_url or "<VAST" in text[:2000] else "html",
                "source": bid["markup_source"],
                "vendor": row["vendor"],
                "seat": bid["seat"],
                "buyer_seat": bid["buyer_seat"],
                "price": bid["price"],
                "currency": bid["currency"],
                "size": bid["size"],
                "adomain": bid["adomain"],
                "buyers": classifier.buyers_in(text),
                "crid": bid["crid"],
                "length": len(text),
                "seen": 1,
                "first_seen": row["wall_time"],
                "request_row": row["id"],
                "markup": text,
                "bids": [ref],
            }
    return sorted(seen.values(), key=lambda m: m["first_seen"] or 0)


def video_media(store: Store, session_id: int) -> list[dict[str, Any]]:
    """Media files named in VAST responses, and whether each was actually requested."""
    # Host + path: VAST media URLs carry cache busters and start redirect chains, so the
    # exact URL rarely matches; any hop of any request counts.
    requested = {
        _media_key(r["url"])
        for r in store.db.execute(
            "SELECT q.url FROM requests q JOIN runs r ON r.id = q.run_id WHERE r.session_id = ?",
            (session_id,),
        )
    }
    out: dict[str, dict[str, Any]] = {}
    for p in store.parsed(session_id, "vast"):
        for ad in p["data"].get("ads", []):
            for m in ad.get("media_files", []):
                url = m.get("url")
                if not url or url in out:
                    continue
                out[url] = {
                    "url": url,
                    "type": m.get("type"),
                    "size": f"{m.get('width')}x{m.get('height')}" if m.get("width") else None,
                    "bitrate": m.get("bitrate"),
                    "ad_system": ad.get("ad_system"),
                    "advertiser": ad.get("advertiser"),
                    "requested": _media_key(url) in requested,
                }
    return list(out.values())


_PLAYLISTS = ("application/vnd.apple.mpegurl", "application/x-mpegurl", "application/dash+xml")
_PLAYERS = {"JW Player"}  # a player's hosts also serve the publisher's own videos
_GOOGLE_VIDEO = re.compile(r"/(?:videoplayback|api/manifest)/.*?\bid/([^/]+)")


def ad_videos(store: Store, session_id: int) -> list[dict[str, Any]]:
    """Ad videos the app loaded, once each, with a link to the file on its CDN. WinAd keeps
    the link, not the video.

    Ad video only: it loaded in the ad page (or a frame under it), came from a classified ad
    vendor, or is named in a captured VAST. The app's own clips and streams are none of these.
    The link is the address first asked for when that is on the same site as the file (Google's
    gcdn.2mdn.net redirects to a short-lived edge server); a redirect from any other site may
    be a tracker, so then the file's own address is used."""
    vast: dict[str, dict[str, Any]] = {}
    for p in store.parsed(session_id, "vast"):
        for ad in p["data"].get("ads", []):
            urls = [m.get("url") for m in ad.get("media_files", [])]
            for url in urls + ad.get("parameter_media", []):
                if url:
                    vast.setdefault(_video_key(url), ad)
    rows = store.db.execute(
        """SELECT q.id, q.url, q.host, q.vendor, q.category, q.ad_context, q.mime_type,
                  q.wall_time, q.encoded_data_length AS bytes,
                  (SELECT f.url FROM requests f WHERE f.run_id = q.run_id
                     AND f.request_id = q.request_id AND f.hop = 0 AND q.hop > 0
                   ORDER BY f.seq LIMIT 1) AS first_url
           FROM requests q JOIN runs r ON r.id = q.run_id
           WHERE r.session_id = ? AND q.kind = 'http' AND q.status IN (200, 206)
             AND (q.mime_type LIKE 'video/%' OR LOWER(q.mime_type) IN (?, ?, ?))
           ORDER BY q.wall_time, q.id""",
        (session_id, *_PLAYLISTS),
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        key = _video_key(r["url"])
        if (r["mime_type"] or "").lower() == "video/mp2t":
            key = key.rpartition("/")[0]  # stream segments: one entry per stream
        ad = vast.get(key) or (vast.get(_video_key(r["first_url"])) if r["first_url"] else None)
        from_ad_vendor = r["category"] and r["vendor"] not in _PLAYERS
        if not (r["ad_context"] or from_ad_vendor or ad):
            continue
        first = r["first_url"] if r["first_url"] and _same_site(r["first_url"], r["url"]) else None
        item = out.get(key)
        if item is None:
            ad = ad or {}
            item = out[key] = {
                "url": first or r["url"],
                "stable": first is not None,
                "type": r["mime_type"],
                "vendor": r["vendor"],
                "ad_system": ad.get("ad_system"),
                "title": ad.get("ad_title"),
                "advertiser": ad.get("advertiser"),
                "duration": (ad.get("durations") or [None])[0],
                "first_seen": r["wall_time"],
                "bytes": None,
                "request_rows": [],
                "keys": [],
            }
        elif first and not item["stable"]:
            item["url"], item["stable"] = first, True
        item["request_rows"].append(r["id"])
        for k in (key, _video_key(r["first_url"]) if r["first_url"] else key):
            if k not in item["keys"]:
                item["keys"].append(k)
        if r["bytes"]:
            item["bytes"] = max(item["bytes"] or 0, r["bytes"])  # largest single response
    for item in out.values():
        del item["stable"]
        item["host"] = urlsplit(item["url"]).hostname
    return list(out.values())


def _video_key(url: str) -> str:
    """One key per video: Google serves the same file from many edge servers and bitrates."""
    m = _GOOGLE_VIDEO.search(url)
    if m:
        return f"google-video:{m.group(1)}"
    parts = urlsplit(url)
    if parts.path == "/videoplayback":  # the same file id, in the query instead of the path
        ids = parse_qs(parts.query).get("id")
        if ids:
            return f"google-video:{ids[0]}"
    return _media_key(url)


def _same_site(a: str, b: str) -> bool:
    """Same last two host labels: strict enough to tell a CDN's own redirect from a tracker's."""
    sites = [(urlsplit(u).hostname or "").lower().split(".")[-2:] for u in (a, b)]
    return len(sites[0]) == 2 and sites[0] == sites[1]


def _media_key(url: str) -> str:
    parts = urlsplit(url)
    return f"{(parts.hostname or '').lower()}{parts.path}"


def _safe(name: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name or "unknown").strip("-")[:40] or "unknown"


def export(
    store: Store, session_id: int, folder: Path, *, include_icons: bool = False
) -> dict[str, int]:
    """Write image creatives as image files and bid markup as .html.txt / .xml.txt (never as
    live HTML: opening ad markup would fire its impression and tracking pixels), plus an
    index.json describing everything."""
    folder.mkdir(parents=True, exist_ok=True)
    index: dict[str, list[dict[str, Any]]] = {
        "images": [],
        "markup": [],
        "video_media": [],
        "ad_videos": [],
    }
    for i, img in enumerate(images(store, session_id, include_icons=include_icons), 1):
        blob = store.blob(img["sha256"])
        if blob is None:
            continue
        dims = f"{img['width']}x{img['height']}" if img["width"] else "unknown"
        name = f"{i:03d}_{dims}_{img['sha256'][:8]}.{extension(img['mime_type'], blob['data'])}"
        (folder / name).write_bytes(blob["data"])
        index["images"].append(
            {
                "file": name,
                **{k: v for k, v in img.items() if k != "example_url"},
                "example_url": img["example_url"],
            }
        )
    for i, m in enumerate(markup(store, session_id), 1):
        suffix = (
            "url.txt"
            if m["source"] == "vast_url"
            else "xml.txt"
            if m["kind"] == "vast"
            else "html.txt"
        )
        name = f"{m['kind']}_{i:03d}_{_safe(m['vendor'])}_{m['sha256'][:8]}.{suffix}"
        (folder / name).write_text(m["markup"], encoding="utf-8")
        index["markup"].append({"file": name, **{k: v for k, v in m.items() if k != "markup"}})
    index["video_media"] = video_media(store, session_id)
    index["ad_videos"] = ad_videos(store, session_id)
    (folder / "index.json").write_text(json.dumps(index, indent=2, default=str), encoding="utf-8")
    return {k: len(v) for k, v in index.items()}
