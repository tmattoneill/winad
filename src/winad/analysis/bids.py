"""Bid requests and bid responses, from any bidder's wire format.

OpenRTB 2.x (Prebid Server and about half of Medal's client bidders) is parsed exactly.
Everything else (Kueez-style `results`, CPMStar `creatives`, OneTag `nobids`, Unruly `bids`,
...) goes through a generic walk that finds bid-like objects: anything with a positive price
or CPM, or an Amazon APS slot with an `amznbid`. A response with no bid-like object is a
no-bid. The Prebid hooks are the source of truth for client-side bidders; this is what the
network itself shows.

`normalise_bids` is the one reading of a response's bids; `parse_bid_response` stores it and
`analysis/creatives.py` takes the markup from it. Endpoint quirks it knows:

- Index Exchange's client endpoint (`htlb.casalemedia.com/openrtb/pbjs`) sends `price` as
  an integer in cents (9 = $0.09; IX's Prebid adapter divides by 100) and `seatbid[].seat`
  as IX's numeric buyer seat, not a bidder code. The price is divided by 100, the seat goes
  to `buyer_seat` and `seat` stays None (the bidder is the request's vendor). IX bids inside
  a Prebid Server response (`ix_s2s`) are already in dollars and are left alone.
- Amazon APS (`slots[].amznbid`) encodes the price, so a slot with an `amznbid` is a bid with
  an unknown price: `price` is None and `unpriced` is True. Treating it as a no-bid would make
  APS look like it never bids.
- Prebid Server video bids may carry no `adm`, only the cached VAST's URL in
  `ext.prebid.cache.vastXml.url`; that URL becomes the bid's markup (`markup_source`
  "vast_url").
- VAST bids often have no w/h; the size falls back to the matching `imp` (by `impid`) in the
  request: its video w/h, else its banner w/h or single format.
- An OpenRTB response with no `cur` is in USD, the spec's default. Its bids say so with
  `currency_defaulted` True; a currency the response named is False. Other formats say
  nothing about a missing currency, so it stays None.

`parse_bid_request` takes ad sizes from impression, banner, video, format and `sizes` objects
and lists of [w, h] pairs. The `w` and `h` of `device`, the page's viewport and the like are
not ad sizes.

`parse_bid_request` also reads the Prebid ids a request carries, which is how
`analysis/auctions.py` joins a bidder to its network request:

    auction_ids      `source.tid` and `ortb2.source.tid` (Prebid 8+ with TIDs enabled sets
                     these to the auctionId), any `auctionId` key
    transaction_ids  ad-unit ids: `imp[].ext.tid`, `ortb2Imp.ext.tid`, `fpd.context.tid`,
                     any `transactionId` key
    bid_ids          any `bidId` key, and OpenRTB `imp[].id` (Prebid's ortbConverter uses
                     the bidId)

Amazon APS (`amazon-adsystem.com`) has its own unrelated `source.tid`, so its ids are left
empty. Ids shorter than 6 characters ("1", "2" imp ids) are ignored.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

from winad.analysis.ids import find_id_sources
from winad.core.classifier import Classifier

# v7: `imp_floors` on OpenRTB bid requests (each imp's id, tagid, floor and currency);
# v6: `currency_defaulted` and `bid_id` on each bid, USD for an OpenRTB bid with no `cur`, request sizes only
# from ad objects; v5: `unpriced` on each bid, Amazon APS bids; v4: advertiser domains in
# `metaData`
VERSION = 7

_PRICE_KEYS = ("price", "cpm", "CPM", "bidPrice", "bid_price")
_MEDIA_KEYS = ("banner", "video", "native", "audio")
_MARKUP_KEYS = ("adm", "ad", "markup", "creative", "vastXml")
_VAST_URL_KEYS = ("vastUrl", "vast_url")
# Amazon APS puts the bid, with its price encoded, in this key of a response slot.
_ENCODED_PRICE_KEY = "amznbid"
# Hosts whose bid prices are integer cents and whose seats are numeric buyer seats.
_CENTS_HOSTS = ("casalemedia.com",)
# Hosts whose request ids are not Prebid's (Amazon APS has its own source.tid).
_FOREIGN_ID_HOSTS = ("amazon-adsystem.com",)
_MIN_ID_LEN = 6
# OpenRTB 2.x: a BidResponse without `cur` is in USD. No other format says what a missing
# currency means, so those stay None.
_OPENRTB_DEFAULT_CURRENCY = "USD"
# Objects whose `w` and `h` are an ad's size: an impression, its banner or video, a format
# entry, or (for custom formats) a bid, slot or entry of `sizes`. The page, the window and
# `device` also have a `w` and `h`, but they size the viewer, not the ad (a custom bidder's
# body may carry the viewport at its root).
_SIZED_KEYS = ("imp", "banner", "video", "format", "sizes", "bids", "slots")
# Objects that describe the viewer or the page, never an ad: no size is read inside them.
_NON_AD_KEYS = ("device", "geo", "user", "regs", "site", "app", "source", "screen")
# Keys that hold a list of [w, h] pairs.
_SIZE_LIST_KEYS = ("sizes", "format", "playerSize")
_MAX_AD_SIDE = 4096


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


def _looks_like_sizes(pairs: list[Any]) -> bool:
    """A non-empty list of whole-number [w, h] pairs in ad-size range. A custom format may
    keep its sizes under a key of its own (a minified `ms`), so the key cannot decide.
    Fractions, zero and huge numbers (coordinates, timestamps) rule a list out."""
    return bool(pairs) and all(
        isinstance(pair, list)
        and len(pair) == 2
        and all(
            isinstance(n, int) and not isinstance(n, bool) and 0 < n <= _MAX_AD_SIDE for n in pair
        )
        for pair in pairs
    )


# -- requests ----------------------------------------------------------------------------


def _request_ids(body: Any) -> dict[str, list[str]]:
    """The Prebid auction, transaction and bid ids a request body carries (module docstring)."""
    out: dict[str, list[str]] = {"auction_ids": [], "transaction_ids": [], "bid_ids": []}

    def add(kind: str, value: Any) -> None:
        if isinstance(value, str) and len(value) >= _MIN_ID_LEN and value not in out[kind]:
            out[kind].append(value)

    def sub(node: Any, *path: str) -> Any:
        for p in path:
            if not isinstance(node, dict):
                return None
            node = node.get(p)
        return node

    def walk(node: Any, key: str) -> None:
        if isinstance(node, dict):
            if key in ("", "ortb2"):  # the body itself, or Prebid's ortb2 object
                add("auction_ids", sub(node, "source", "tid"))
            if key in ("imp", "ortb2Imp"):
                add("transaction_ids", sub(node, "ext", "tid"))
            if key == "imp":
                add("bid_ids", node.get("id"))
            if key == "fpd":
                add("transaction_ids", sub(node, "context", "tid"))
            for k, v in node.items():
                if k == "auctionId":
                    add("auction_ids", v)
                elif k == "transactionId":
                    add("transaction_ids", v)
                elif k == "bidId":
                    add("bid_ids", v)
                walk(v, k)
        elif isinstance(node, list):
            for x in node:
                walk(x, key)

    walk(body, "")
    return out


MAX_IMP_FLOORS = 40


def _imp_floors(body: Any) -> list[dict[str, Any]]:
    """Each OpenRTB imp's floor with the ids that say which ad unit it is for: `id` (most
    Prebid adapters send the bidId there) and `tagid`. Imps without a floor are left out."""
    out: list[dict[str, Any]] = []
    for imp in body.get("imp") or []:
        if not isinstance(imp, dict):
            continue
        floor = _num(imp.get("bidfloor"))
        if floor is None:
            continue
        cur = imp.get("bidfloorcur")
        out.append(
            {
                "id": str(imp["id"])[:120] if imp.get("id") not in (None, "") else None,
                "tagid": str(imp["tagid"])[:200] if imp.get("tagid") not in (None, "") else None,
                "floor": floor,
                "cur": cur.upper() if isinstance(cur, str) and cur else None,
            }
        )
        if len(out) >= MAX_IMP_FLOORS:
            break
    return out


def parse_bid_request(text: str | None, url: str | None = None) -> dict[str, Any] | None:
    """What a bid request asked for, and the Prebid ids it carries (`url` lets endpoints
    whose ids are not Prebid's be skipped). None if the body isn't JSON or a form we
    understand."""
    body = load_json(text)
    form_encoded = False
    if body is None and text and "=" in text:
        body = {k: v[0] for k, v in parse_qs(text).items()}  # form-encoded (rare)
        form_encoded = True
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

    def walk(node: Any, key: str = "", ad: bool = True) -> None:
        # `ad` is False inside `device`, `geo` and the like: nothing there is an ad's size.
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
            # A form-encoded GET carries its size at the root (`w=300&h=250`); in a JSON body
            # the root's w and h are the viewport's.
            if ad and (key in _SIZED_KEYS or (form_encoded and key == "")):
                s = _size(node.get("w"), node.get("h"))
                if s:
                    sizes.add(s)
            for fk in ("bidfloor", "floor", "bidFloor"):
                f = _num(node.get(fk))
                if f is not None and f not in out["floors"]:
                    out["floors"].append(f)
            for k, v in node.items():
                walk(v, k, ad and k not in _NON_AD_KEYS)
        elif isinstance(node, list):
            # [[300, 250], [728, 90]] style size lists
            if ad and (key in _SIZE_LIST_KEYS or _looks_like_sizes(node)):
                for x in node:
                    if isinstance(x, list) and len(x) == 2:
                        s = _size(x[0], x[1])
                        if s:
                            sizes.add(s)
            for x in node:
                walk(x, key, ad)
        elif ad and isinstance(node, str) and key == "sizes" and "x" in node:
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
    out["imp_floors"] = _imp_floors(body) if out["format"] == "openrtb" else []
    host = _host(url)
    if any(host == h or host.endswith("." + h) for h in _FOREIGN_ID_HOSTS):
        out.update({"auction_ids": [], "transaction_ids": [], "bid_ids": []})
    else:
        out.update(_request_ids(body))
    return out


def parse_get_bid_request(url: str) -> dict[str, Any] | None:
    """A GET bidder's request: its query string, read like a form-encoded body. None if the
    URL has no query."""
    try:
        query = urlsplit(url).query
    except ValueError:
        return None
    return parse_bid_request(query, url=url)


# -- responses ---------------------------------------------------------------------------


def _host(url: str | None) -> str:
    if not url:
        return ""
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _in_cents(url: str | None) -> bool:
    host = _host(url)
    return any(host == h or host.endswith("." + h) for h in _CENTS_HOSTS)


def _imp_sizes(request: Any) -> dict[str, str]:
    """impid -> size, from an OpenRTB request: video w/h, else banner w/h or a single format."""
    body = load_json(request) if isinstance(request, str | bytes) else request
    if not isinstance(body, dict) or not isinstance(body.get("imp"), list):
        return {}
    out: dict[str, str] = {}
    for imp in body["imp"]:
        if not isinstance(imp, dict) or imp.get("id") is None:
            continue
        size = None
        for mk in ("video", "banner"):
            m = imp.get(mk)
            if not isinstance(m, dict):
                continue
            size = _size(m.get("w"), m.get("h"))
            fmt = m.get("format")
            if not size and isinstance(fmt, list) and len(fmt) == 1 and isinstance(fmt[0], dict):
                size = _size(fmt[0].get("w"), fmt[0].get("h"))
            if size:
                break
        if size:
            out[str(imp["id"])] = size
    return out


def _markup(obj: dict[str, Any]) -> tuple[str | None, str | None]:
    """A bid's creative markup and where it came from: "adm" (the markup itself, under any of
    the usual keys) or "vast_url" (a VAST URL: `vastUrl` or Prebid Server's cache URL)."""
    for k in _MARKUP_KEYS:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            return v, "adm"
    for k in _VAST_URL_KEYS:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            return v, "vast_url"
    ext = obj.get("ext") if isinstance(obj.get("ext"), dict) else {}
    prebid = (ext or {}).get("prebid")
    cache = prebid.get("cache") if isinstance(prebid, dict) else None
    vast_xml = cache.get("vastXml") if isinstance(cache, dict) else None
    url = vast_xml.get("url") if isinstance(vast_xml, dict) else None
    if isinstance(url, str) and url.strip():
        return url, "vast_url"
    return None, None


def _has_encoded_price(obj: dict[str, Any]) -> bool:
    value = obj.get(_ENCODED_PRICE_KEY)
    return isinstance(value, str) and bool(value.strip())


def _bid_from(
    obj: dict[str, Any],
    classifier: Classifier | None,
    seat: str | None,
    *,
    cents: bool = False,
    currency: str | None = None,
    default_currency: str | None = None,
    sizes: dict[str, str] | None = None,
) -> dict[str, Any]:
    price = next((_num(obj.get(k)) for k in _PRICE_KEYS if _num(obj.get(k)) is not None), None)
    buyer_seat = None
    if cents:
        price = price / 100 if price is not None else None
        buyer_seat, seat = (str(seat) if seat is not None else None), None
    adm = obj.get("adm") or obj.get("ad") or obj.get("markup") or obj.get("creative")
    markup, source = _markup(obj)
    adm_text = adm if isinstance(adm, str) else ""
    vast = source == "vast_url" or bool(obj.get("vastXml")) or "<VAST" in adm_text
    ext = obj.get("ext") if isinstance(obj.get("ext"), dict) else {}
    pbs_type = ((ext or {}).get("prebid") or {}).get("type")
    is_video = (
        vast or obj.get("mediaType") == "video" or obj.get("mtype") == 2 or pbs_type == "video"
    )
    metas = [m for m in (obj.get("meta"), obj.get("metaData")) if isinstance(m, dict)]
    adomain = obj.get("adomain") or next(
        (m["advertiserDomains"] for m in metas if m.get("advertiserDomains")), []
    )
    buyers = classifier.buyers_in(json.dumps(obj)) if classifier else []
    size = _size(obj.get("w") or obj.get("width"), obj.get("h") or obj.get("height"))
    if not size and sizes and obj.get("impid") is not None:
        size = sizes.get(str(obj["impid"]))
    declared_currency = obj.get("cur") or obj.get("currency") or currency
    return {
        "price": price,
        # A bid we can see but not price (Amazon APS); it still counts as a bid.
        "unpriced": price is None and _has_encoded_price(obj),
        "currency": declared_currency or default_currency,
        # True when the currency is the format's default, not one the response named.
        "currency_defaulted": not declared_currency and default_currency is not None,
        "size": size,
        "seat": seat if isinstance(seat, str) else (str(seat) if seat is not None else None),
        "buyer_seat": buyer_seat,
        "media": "video" if is_video else (obj.get("mediaType") or "banner"),
        "adomain": adomain if isinstance(adomain, list) else [adomain],
        "crid": obj.get("crid") or obj.get("creativeId") or obj.get("creative_id"),
        "bid_id": _bid_id(obj),
        "dealid": obj.get("dealid") or obj.get("dealId"),
        "has_adm": bool(adm),
        "vast": vast,
        "buyers": buyers,
        "markup": markup,
        "markup_source": source,
    }


def _bid_id(obj: dict[str, Any]) -> str | None:
    """The id a bid answers: OpenRTB `impid` (Prebid's bidId for client adapters, the ad unit
    code from Prebid Server) or a custom adapter's `requestId` / `bidId` / `callbackId`."""
    for k in ("impid", "requestId", "bidId", "callbackId", "callback_id"):
        v = obj.get(k)
        if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v):
            return str(v)
    return None


def normalise_bids(
    body: Any,
    *,
    url: str | None = None,
    request: Any = None,
    classifier: Classifier | None = None,
) -> list[dict[str, Any]]:
    """Every bid in a decoded response body, normalised (dollar price, bidder seat, size,
    markup). A bid has a positive price, or is an `unpriced` one whose price is encoded.
    `url` is the bid request's URL and `request` its body (text or decoded), both optional;
    they drive the endpoint quirks in the module docstring. Includes `markup` and
    `markup_source`, which `parse_bid_response` drops before storing, and `bid_id`, which it
    keeps."""
    cents = _in_cents(url)
    sizes = _imp_sizes(request) if request is not None else {}
    found: list[dict[str, Any]] = []
    if isinstance(body, dict) and isinstance(body.get("seatbid"), list):
        cur = body.get("cur") if isinstance(body.get("cur"), str) else None
        for sb in body["seatbid"]:
            if not isinstance(sb, dict):
                continue
            for b in sb.get("bid") or []:
                if isinstance(b, dict):
                    found.append(
                        _bid_from(
                            b,
                            classifier,
                            sb.get("seat"),
                            cents=cents,
                            currency=cur,
                            default_currency=_OPENRTB_DEFAULT_CURRENCY,
                            sizes=sizes,
                        )  # fmt: skip
                    )
    else:
        seen: set[int] = set()

        def walk(node: Any, seat: str | None = None) -> None:
            if isinstance(node, dict):
                is_bid = any(_num(node.get(k)) for k in _PRICE_KEYS) or _has_encoded_price(node)
                if is_bid and id(node) not in seen:
                    seen.add(id(node))
                    found.append(_bid_from(node, classifier, seat, cents=cents, sizes=sizes))
                    return
                for v in node.values():
                    walk(v, node.get("seat") if isinstance(node.get("seat"), str) else seat)
            elif isinstance(node, list):
                for v in node:
                    walk(v, seat)

        walk(body)
    return [b for b in found if b["unpriced"] or (b["price"] and b["price"] > 0)]


def parse_bid_response(
    text: str | None,
    status: int | None,
    classifier: Classifier | None = None,
    *,
    url: str | None = None,
    request: Any = None,
) -> dict[str, Any] | None:
    """Bids in a response, or a no-bid. None if the response can't be read as one, including
    when no body was stored (a missing body is unknown, not a no-bid). `url` and `request` are
    the bid request's URL and body (see `normalise_bids`)."""
    if status == 204:
        return {"format": "empty", "no_bid": True, "bids": []}
    if text is None:
        # No stored body: the fetch failed or was skipped. That says nothing about the bid.
        return None
    if status and 200 <= status < 300 and not text.strip():
        return {"format": "empty", "no_bid": True, "bids": []}
    body = load_json(text)
    if body is None:
        return None
    out: dict[str, Any] = {"format": "custom", "no_bid": True, "bids": []}
    if isinstance(body, dict) and ("seatbid" in body or "nbr" in body):
        out["format"] = "openrtb"
        out["nbr"] = body.get("nbr")
        ext = body.get("ext") if isinstance(body.get("ext"), dict) else {}
        assert isinstance(ext, dict)
        if "responsetimemillis" in ext:  # Prebid Server: per-bidder detail
            out["pbs"] = {
                "responsetimemillis": ext.get("responsetimemillis"),
                "errors": ext.get("errors"),
                "warnings": ext.get("warnings"),
            }
    bids = normalise_bids(body, url=url, request=request, classifier=classifier)
    # `bid_id` stays: auction stitching pairs a hook bid with its network bid on it.
    out["bids"] = [
        {k: v for k, v in b.items() if k not in ("markup", "markup_source")} for b in bids
    ]
    out["no_bid"] = not out["bids"]
    return out
