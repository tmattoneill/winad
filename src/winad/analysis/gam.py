"""Google Ad Manager requests (GPT display and IMA video) and GPT's `ldjh` responses."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlsplit

VERSION = 1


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
    return {
        "kind": "video" if video else "display",
        "output": output or None,
        "correlator": q.get("correlator"),
        "slots": slots,
        "page_targeting": _kv(q.get("cust_params", "")) if "iu_parts" in q else {},
        "consent": {k: q[k] for k in ("gdpr", "gpp_sid", "us_privacy") if k in q},
        "has_gdpr_consent": bool(q.get("gdpr_consent")),
        "has_gpp": bool(q.get("gpp")),
        "has_ppid": bool(q.get("ppid")),
    }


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
