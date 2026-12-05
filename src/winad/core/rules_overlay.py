"""Local rule edits layered over the rules WinAd ships: `<data dir>/rules.local.yaml`.

The packaged `config/rules.yaml` stays the source of truth and keeps improving with WinAd
updates; the overlay holds only what this machine changed (written by the Admin panel or by
hand). A full `<data dir>/rules.yaml` is still honoured as an escape hatch: it replaces the
packaged file, and the overlay applies on top of it.

Overlay format (every section optional):

    bidder_codes:            # merged over the base map; a null value removes a code
      rise: Rise
      oldcode: null
    ignore_hosts: [example.com]          # added to the base list
    buyers:                  # replace a base buyer by name, or add one; empty hosts removes it
      - {buyer: Acme DSP, hosts: [acme-dsp.com]}
    disable: [Some Vendor]   # drop the base rules of these vendors
    rules:                   # placed before the base rules (first match wins)
      - {vendor: Acme SSP, category: ssp, match: {host_suffix: acme-ssp.com}}

`merge_rules` is pure (dicts in, dict out) so it is tested without files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from winad.paths import data_dir, read_packaged_text

OVERLAY_NAME = "rules.local.yaml"
OVERRIDE_NAME = "rules.yaml"
OVERLAY_KEYS = ("bidder_codes", "ignore_hosts", "buyers", "disable", "rules")

# Which base the overlay sits on.
PACKAGED, OVERRIDE = "packaged", "override"


class OverlayError(ValueError):
    pass


def overlay_path() -> Path:
    return data_dir() / OVERLAY_NAME


def override_path() -> Path:
    return data_dir() / OVERRIDE_NAME


def base_mode() -> str:
    return OVERRIDE if override_path().is_file() else PACKAGED


def load_base() -> dict[str, Any]:
    """The rules the overlay applies to: a full override file if present, else the packaged
    rules."""
    path = override_path()
    text = (
        path.read_text(encoding="utf-8")
        if path.is_file()
        else read_packaged_text("config", "rules.yaml")
    )
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise OverlayError("rules file: expected a mapping at the top level")
    return raw


def load_overlay(path: Path | None = None) -> dict[str, Any]:
    """The overlay file, normalised (missing file: empty overlay). Raises OverlayError."""
    path = path or overlay_path()
    if not path.is_file():
        return empty_overlay()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise OverlayError(f"{path}: not valid YAML ({e})") from None
    try:
        return normalise_overlay(raw)
    except OverlayError as e:
        raise OverlayError(f"{path}: {e}") from None


def empty_overlay() -> dict[str, Any]:
    return {"bidder_codes": {}, "ignore_hosts": [], "buyers": [], "disable": [], "rules": []}


def _str_list(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str | int | float) for v in value):
        raise OverlayError(f"'{where}' must be a list of strings")
    out = [str(v).strip() for v in value]
    if any(not v for v in out):
        raise OverlayError(f"'{where}' has an empty entry")
    return list(dict.fromkeys(out))


def normalise_overlay(raw: Any) -> dict[str, Any]:
    """Check an overlay's shape and return it with every section present. Rule bodies are
    checked by the Classifier on the merged result."""
    if raw is None:
        return empty_overlay()
    if not isinstance(raw, dict):
        raise OverlayError("expected a mapping at the top level")
    unknown = set(raw) - set(OVERLAY_KEYS)
    if unknown:
        raise OverlayError(
            f"unknown sections {sorted(unknown)} (allowed: {', '.join(OVERLAY_KEYS)})"
        )
    codes_raw = raw.get("bidder_codes") or {}
    if not isinstance(codes_raw, dict):
        raise OverlayError("'bidder_codes' must be a mapping of code -> vendor (or null)")
    codes: dict[str, str | None] = {}
    for code, vendor in codes_raw.items():
        key = str(code).strip().lower()
        if not key:
            raise OverlayError("'bidder_codes' has an empty code")
        if vendor is not None and not isinstance(vendor, str | int | float):
            raise OverlayError(f"bidder code {key!r}: vendor must be a name or null")
        name = str(vendor).strip() if vendor is not None else None
        codes[key] = name or None
    buyers_raw = raw.get("buyers") or []
    if not isinstance(buyers_raw, list):
        raise OverlayError("'buyers' must be a list of {buyer, hosts}")
    buyers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in buyers_raw:
        if not isinstance(entry, dict) or not str(entry.get("buyer") or "").strip():
            raise OverlayError("every buyer needs a 'buyer' name")
        name = str(entry["buyer"]).strip()
        if name in seen:
            raise OverlayError(f"buyer {name!r} is listed twice")
        seen.add(name)
        buyers.append(
            {"buyer": name, "hosts": [h.lower() for h in _str_list(entry.get("hosts"), name)]}
        )
    rules = raw.get("rules") or []
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        raise OverlayError("'rules' must be a list of rules")
    return {
        "bidder_codes": codes,
        "ignore_hosts": [h.lower() for h in _str_list(raw.get("ignore_hosts"), "ignore_hosts")],
        "buyers": buyers,
        "disable": _str_list(raw.get("disable"), "disable"),
        "rules": [dict(r) for r in rules],
    }


def merge_rules(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Apply a (normalised) overlay to base rules. Pure: neither input is changed."""
    overlay = normalise_overlay(overlay)
    codes = {str(k).lower(): v for k, v in (base.get("bidder_codes") or {}).items()}
    for code, vendor in overlay["bidder_codes"].items():
        if vendor is None:
            codes.pop(code, None)
        else:
            codes[code] = vendor
    ignore = list(dict.fromkeys([*(base.get("ignore_hosts") or []), *overlay["ignore_hosts"]]))
    local_buyers = {b["buyer"]: b for b in overlay["buyers"]}
    buyers: list[dict[str, Any]] = []
    for entry in base.get("buyers") or []:
        name = str(entry.get("buyer"))
        replacement = local_buyers.pop(name, None)
        if replacement is None:
            buyers.append(dict(entry))
        elif replacement["hosts"]:
            buyers.append(dict(replacement))
    buyers.extend(dict(b) for b in local_buyers.values() if b["hosts"])
    disabled = set(overlay["disable"])
    rules = [dict(r) for r in overlay["rules"]] + [
        dict(r) for r in base.get("rules") or [] if str(r.get("vendor")) not in disabled
    ]
    merged = {k: v for k, v in base.items() if k not in ("bidder_codes", "buyers", "rules")}
    merged.update(ignore_hosts=ignore, bidder_codes=codes, buyers=buyers, rules=rules)
    return merged


def overlay_for_file(overlay: dict[str, Any]) -> dict[str, Any]:
    """The overlay as written to disk: empty sections left out."""
    return {k: overlay[k] for k in OVERLAY_KEYS if overlay.get(k)}


OVERLAY_HEADER = (
    "WinAd local rules: layered over the rules WinAd ships (see core/rules_overlay.py).\n"
    "Written by the Admin panel (`winad ui`); safe to edit by hand. Comments are not kept.\n"
    "bidder_codes: code -> vendor (null removes a shipped code); ignore_hosts: added;\n"
    "buyers: replace or add by name (empty hosts removes); disable: drop shipped rules of a\n"
    "vendor; rules: checked before the shipped rules (first match wins)."
)
