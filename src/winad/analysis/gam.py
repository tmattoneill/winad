"""Google Ad Manager requests (GPT display and IMA video), GPT's `ldjh` responses and the
ids GAM puts in its response headers.

A request's parameters are kept three ways: slots and key-values in full; privacy, identity
and video settings by name (see `_PRIVACY_FLAGS`, `_VIDEO`); and the name of every parameter
sent (`params`), so one WinAd doesn't know yet is still recorded. Values that identify the
user (ppid, consent strings, the page URL beyond its host) are noted as present, never copied.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlsplit

# v2: privacy flags, identity signals, video settings, the page host, every parameter's name;
# `gam_response.served` from the google-*-id response headers
VERSION = 2

# Privacy treatment flags: present with value 1 when on.
_PRIVACY_FLAGS = {
    "npa": "non_personalized_ads",
    "rdp": "restricted_data_processing",
    "tfcd": "child_directed",
    "tfua": "under_age_of_consent",
    "ltd": "limited_ads",
}
# Video (IMA / VAST tag) settings, copied as sent.
_VIDEO = ("vpos", "vpmute", "vpa", "plcmt", "vad_type", "ad_rule", "pod", "ppos", "ad_type",
          "min_ad_duration", "max_ad_duration", "sdkv", "wta", "vconp")  # fmt: skip
MAX_PARAMS = 200
# GAM names what it served in response headers, one value per slot of the request.
SERVED_HEADERS = {
    "google-lineitem-id": "line_item_ids",
    "google-creative-id": "creative_ids",
    "google-mediationgroup-id": "yield_group_ids",
    "google-mediationtag-id": "mediation_tag_ids",
}


def is_gam_request(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return host.endswith("doubleclick.net") and "/gampad/" in parts.path


def _kv(text: str) -> dict[str, str]:
    """GAM key-values: "a=1&b=2" (values may be comma lists)."""
    return dict(parse_qsl(text, keep_blank_values=True))


def parse_gam_request(url: str) -> dict[str, Any]:
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}
    output = q.get("output", "")
    video = output in ("vast", "xml_vast2", "xml_vast3", "xml_vast4", "vmap", "xml_vmap1")
    slots: list[dict[str, Any]] = []
    if "iu_parts" in q:  # GPT display: slots are encoded against iu_parts
        parts = q["iu_parts"].split(",")
        ius = q.get("enc_prev_ius", "").split(",") if q.get("enc_prev_ius") else []
        sizes = q.get("prev_iu_szs", "").split(",")
        scps = q.get("prev_scp", "").split("|")
        for i, enc in enumerate(ius):
            try:
                path = "/" + "/".join(parts[int(x)] for x in enc.strip("/").split("/") if x != "")
            except (ValueError, IndexError):
                path = enc
            targeting = _kv(scps[i]) if i < len(scps) else {}
            slots.append(
                {
                    "ad_unit": path,
                    "sizes": sizes[i].split("|") if i < len(sizes) and sizes[i] else [],
                    "targeting": targeting,
                    "hb": {k: v for k, v in targeting.items() if k.startswith("hb_")},
                }
            )
    elif "iu" in q:  # video (IMA / VAST tag)
        targeting = _kv(q.get("cust_params", ""))
        slots.append(
            {
                "ad_unit": q["iu"],
                "sizes": q.get("sz", "").split("|") if q.get("sz") else [],
                "targeting": targeting,
                "hb": {k: v for k, v in targeting.items() if k.startswith("hb_")},
            }
        )
    page = q.get("url") or q.get("description_url") or ""
    return {
        "kind": "video" if video else "display",
        "output": output or None,
        "correlator": q.get("correlator"),
        "slots": slots,
        "single_request": len(slots) > 1,
        "page_targeting": _kv(q.get("cust_params", "")) if "iu_parts" in q else {},
        "consent": {k: q[k] for k in ("gdpr", "gpp_sid", "us_privacy") if k in q},
        "has_gdpr_consent": bool(q.get("gdpr_consent")),
        "has_addtl_consent": bool(q.get("addtl_consent")),
        "has_gpp": bool(q.get("gpp")),
        "has_ppid": bool(q.get("ppid")),
        "has_secure_signals": bool(q.get("a3p")),
        "privacy": sorted(name for k, name in _PRIVACY_FLAGS.items() if q.get(k) == "1"),
        "video": {k: q[k][:60] for k in _VIDEO if q.get(k)} if video else {},
        "page_host": (urlsplit(page).hostname or None) if "//" in page else None,
        "params": sorted(q)[:MAX_PARAMS],
    }


def _ids(value: str) -> list[int | None]:
    out: list[int | None] = []
    for part in value.replace("\n", ",").split(","):
        part = part.strip()
        try:
            out.append(int(part))
        except ValueError:
            out.append(None)  # not a number: left as unknown, never guessed
    return out


def parse_served_headers(headers: dict[str, Any] | None) -> dict[str, Any] | None:
    """What GAM says it served, from the response's `google-lineitem-id`,
    `google-creative-id`, `google-mediationgroup-id` and `google-mediationtag-id` headers: one
    value per slot of the request, in slot order. A positive id is a line item (or creative,
    or yield group) in the publisher's network. Google sends -2 or -1 where no reservation
    line item served the slot: its own demand (AdX, AdSense, Open Bidding) or nothing. WinAd
    keeps the number and does not say which; GPT's slotRenderEnded tells empty from backfill.
    None when the response has none of these headers."""
    if not headers:
        return None
    lower = {str(k).lower(): str(v) for k, v in headers.items()}
    out = {name: _ids(lower[h]) for h, name in SERVED_HEADERS.items() if lower.get(h)}
    return out or None


def parse_ldjh(text: str | None) -> dict[str, Any] | None:
    """GPT's `ldjh` response: one JSON object per line, {ad unit path: [fields...]}, followed
    by creative HTML. The field layout is undocumented; width and height sit at positions 6
    and 5. The GPT hook's slotRenderEnded is the reliable source for line items."""
    if not text:
        return None
    slots = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        for path, fields in obj.items():
            if not isinstance(fields, list):
                continue
            w = fields[6] if len(fields) > 6 and isinstance(fields[6], int) else None
            h = fields[5] if len(fields) > 5 and isinstance(fields[5], int) else None
            slots.append(
                {
                    "ad_unit": path,
                    "type": fields[0] if fields and isinstance(fields[0], str) else None,
                    "size": f"{w}x{h}" if w and h else None,
                }
            )
    return {"slots": slots} if slots else None
