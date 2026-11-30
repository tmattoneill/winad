"""The ads a session served: image creatives (stored once each), HTML and VAST markup from
bids, and video media files listed in VAST responses."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from winad.analysis.bids import load_json
from winad.core.classifier import Classifier
from winad.core.images import extension, image_size
from winad.storage.codec import decompress
from winad.storage.db import Store

ICON_MAX = 50  # px: AdChoices marks, logos and spacers, listed only with --all
_PRICE_KEYS = ("price", "cpm", "CPM")
_MARKUP_KEYS = ("adm", "ad", "markup", "vastXml")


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
        item["icon"] = bool(w and h and max(w, h) < ICON_MAX)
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


def _bids_with_markup(body: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(node: Any, seat: str | None) -> None:
        if isinstance(node, dict):
            price = next(
                (node[k] for k in _PRICE_KEYS if isinstance(node.get(k), int | float)), None
            )
            markup = next(
                (node[k] for k in _MARKUP_KEYS if isinstance(node.get(k), str) and node[k].strip()),
                None,
            )
            if price and markup:
                found.append({"bid": node, "price": price, "markup": markup, "seat": seat})
                return
            for v in node.values():
                walk(v, node.get("seat") if isinstance(node.get("seat"), str) else seat)
        elif isinstance(node, list):
            for v in node:
                walk(v, seat)

    walk(body, None)
    return found


def markup(
    store: Store, session_id: int, classifier: Classifier | None = None
) -> list[dict[str, Any]]:
    """HTML and VAST creatives carried inside bid responses, de-duplicated by content."""
    classifier = classifier or Classifier.load_default()
    rows = store.db.execute(
        """SELECT q.id, q.vendor, q.wall_time, b.codec, b.data FROM parsed p
           JOIN requests q ON q.id = p.request_row
           JOIN runs r ON r.id = q.run_id
           JOIN bodies b ON b.request_row = q.id AND b.direction = 'response' AND b.data IS NOT NULL
           WHERE r.session_id = ? AND p.parser = 'bid_response'
             AND json_array_length(json_extract(p.data, '$.bids')) > 0""",
        (session_id,),
    ).fetchall()
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        body = load_json(decompress(row["data"], row["codec"]))
        for found in _bids_with_markup(body):
            text = found["markup"]
            sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if sha in seen:
                seen[sha]["seen"] += 1
                continue
            bid = found["bid"]
            adomain = bid.get("adomain") or (bid.get("meta") or {}).get("advertiserDomains") or []
            seen[sha] = {
                "sha256": sha,
                "kind": "vast" if "<VAST" in text[:2000] else "html",
                "vendor": row["vendor"],
                "seat": found["seat"],
                "price": found["price"],
                "size": f"{bid.get('w') or bid.get('width')}x{bid.get('h') or bid.get('height')}"
                if (bid.get("w") or bid.get("width"))
                else None,
                "adomain": adomain if isinstance(adomain, list) else [adomain],
                "buyers": classifier.buyers_in(text),
                "crid": bid.get("crid") or bid.get("creativeId"),
                "length": len(text),
                "seen": 1,
                "first_seen": row["wall_time"],
                "request_row": row["id"],
                "markup": text,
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
    index: dict[str, list[dict[str, Any]]] = {"images": [], "markup": [], "video_media": []}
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
        suffix = "xml.txt" if m["kind"] == "vast" else "html.txt"
        name = f"{m['kind']}_{i:03d}_{_safe(m['vendor'])}_{m['sha256'][:8]}.{suffix}"
        (folder / name).write_text(m["markup"], encoding="utf-8")
        index["markup"].append({"file": name, **{k: v for k, v in m.items() if k != "markup"}})
    index["video_media"] = video_media(store, session_id)
    (folder / "index.json").write_text(json.dumps(index, indent=2, default=str), encoding="utf-8")
    return {k: len(v) for k, v in index.items()}
