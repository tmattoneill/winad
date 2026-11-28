"""Bid requests and bid responses, from any bidder's wire format.

OpenRTB 2.x (Prebid Server and about half of Medal's client bidders) is parsed exactly.
Everything else (Kueez-style `results`, CPMStar `creatives`, OneTag `nobids`, Unruly `bids`,
...) goes through a generic walk that finds bid-like objects: anything with a positive price
or CPM. A response with no bid-like object is a no-bid. The Prebid hooks are the source of
truth for client-side bidders; this is what the network itself shows.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from winad.analysis.ids import find_id_sources
from winad.core.classifier import Classifier

VERSION = 1

_PRICE_KEYS = ("price", "cpm", "CPM", "bidPrice", "bid_price")
_MEDIA_KEYS = ("banner", "video", "native", "audio")


def load_json(text: str | bytes | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, UnicodeDecodeError):
        return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _size(w: Any, h: Any) -> str | None:
    wn, hn = _num(w), _num(h)
    return f"{int(wn)}x{int(hn)}" if wn and hn else None


# -- requests ----------------------------------------------------------------------------


def parse_bid_request(text: str | None) -> dict[str, Any] | None:
    """What a bid request asked for. None if the body isn't JSON or a form we understand."""
    body = load_json(text)
    if body is None and text and "=" in text:
        body = {k: v[0] for k, v in parse_qs(text).items()}  # form-encoded (rare)
    if not isinstance(body, dict | list):
        return None
    out: dict[str, Any] = {
        "format": "openrtb" if isinstance(body, dict) and isinstance(body.get("imp"), list) else "custom",
        "media": [],
        "sizes": [],
        "floors": [],
        "video": {"placement": [], "plcmt": [], "context": []},
        "id_sources": find_id_sources(body),
        "imps": 0,
    }  # fmt: skip
    media: set[str] = set()
    sizes: set[str] = set()

    def walk(node: Any, key: str = "") -> None:
        if isinstance(node, dict):
            for mk in _MEDIA_KEYS:
                if isinstance(node.get(mk), dict):
                    media.add(mk)
            if key == "video" or (isinstance(node.get("protocols"), list) and "mimes" in node):
                for field in ("placement", "plcmt"):
                    v = node.get(field)
                    if isinstance(v, int) and v not in out["video"][field]:
                        out["video"][field].append(v)
                ctx = node.get("context")
                if isinstance(ctx, str) and ctx not in out["video"]["context"]:
                    out["video"]["context"].append(ctx)
            s = _size(node.get("w"), node.get("h"))
            if s:
                sizes.add(s)
            for fk in ("bidfloor", "floor", "bidFloor"):
                f = _num(node.get(fk))
                if f is not None and f not in out["floors"]:
                    out["floors"].append(f)
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            # [[300, 250], [728, 90]] style size lists
            if key in ("sizes", "format", "playerSize") or all(
                isinstance(x, list) and len(x) == 2 for x in node
            ):
                for x in node:
                    if isinstance(x, list) and len(x) == 2:
                        s = _size(x[0], x[1])
                        if s:
                            sizes.add(s)
            for x in node:
                walk(x, key)
        elif isinstance(node, str) and key == "sizes" and "x" in node:
            sizes.add(node)

    walk(body)
    if isinstance(body, dict):
        imps = body.get("imp") or body.get("bids") or body.get("slots")
        if isinstance(imps, list):
            out["imps"] = len(imps)
        elif media:
            out["imps"] = 1
    out["media"] = sorted(media)
    out["sizes"] = sorted(sizes)
    return out


# -- responses ---------------------------------------------------------------------------


def _bid_from(
    obj: dict[str, Any], classifier: Classifier | None, seat: str | None
) -> dict[str, Any]:
    price = next((_num(obj.get(k)) for k in _PRICE_KEYS if _num(obj.get(k)) is not None), None)
    adm = obj.get("adm") or obj.get("ad") or obj.get("markup") or obj.get("creative")
    vast = obj.get("vastXml") or obj.get("vastUrl") or obj.get("vast_url")
    adm_text = adm if isinstance(adm, str) else ""
    is_video = (
        bool(vast)
        or "<VAST" in adm_text
        or obj.get("mediaType") == "video"
        or obj.get("mtype") == 2
    )
    adomain = obj.get("adomain") or (obj.get("meta") or {}).get("advertiserDomains") or []
    buyers = classifier.buyers_in(json.dumps(obj)) if classifier else []
    bid = {
        "price": price,
        "currency": obj.get("cur") or obj.get("currency"),
        "size": _size(obj.get("w") or obj.get("width"), obj.get("h") or obj.get("height")),
        "seat": seat,
        "media": "video" if is_video else (obj.get("mediaType") or "banner"),
        "adomain": adomain if isinstance(adomain, list) else [adomain],
        "crid": obj.get("crid") or obj.get("creativeId") or obj.get("creative_id"),
        "dealid": obj.get("dealid") or obj.get("dealId"),
        "has_adm": bool(adm),
        "vast": bool(vast) or "<VAST" in adm_text,
        "buyers": buyers,
    }
    return bid


def parse_bid_response(
    text: str | None, status: int | None, classifier: Classifier | None = None
) -> dict[str, Any] | None:
    """Bids in a response, or a no-bid. None if the response can't be read as one."""
    if status == 204 or (status and 200 <= status < 300 and not (text or "").strip()):
        return {"format": "empty", "no_bid": True, "bids": []}
    body = load_json(text)
    if body is None:
        return None
    out: dict[str, Any] = {"format": "custom", "no_bid": True, "bids": []}
    if isinstance(body, dict) and "seatbid" in body or (isinstance(body, dict) and "nbr" in body):
        out["format"] = "openrtb"
        out["nbr"] = body.get("nbr")
        for sb in body.get("seatbid") or []:
            for b in (sb or {}).get("bid") or []:
                if isinstance(b, dict):
                    out["bids"].append(_bid_from(b, classifier, sb.get("seat")))
        ext = body.get("ext") if isinstance(body.get("ext"), dict) else {}
        assert isinstance(ext, dict)
        if "responsetimemillis" in ext:  # Prebid Server: per-bidder detail
            out["pbs"] = {
                "responsetimemillis": ext.get("responsetimemillis"),
                "errors": ext.get("errors"),
                "warnings": ext.get("warnings"),
            }
    else:
        seen: set[int] = set()

        def walk(node: Any, seat: str | None = None) -> None:
            if isinstance(node, dict):
                if any(_num(node.get(k)) for k in _PRICE_KEYS) and id(node) not in seen:
                    seen.add(id(node))
                    out["bids"].append(_bid_from(node, classifier, seat))
                    return
                for v in node.values():
                    walk(v, node.get("seat") if isinstance(node.get("seat"), str) else seat)
            elif isinstance(node, list):
                for v in node:
                    walk(v, seat)

        walk(body)
    out["bids"] = [b for b in out["bids"] if b["price"] and b["price"] > 0]
    out["no_bid"] = not out["bids"]
    return out
