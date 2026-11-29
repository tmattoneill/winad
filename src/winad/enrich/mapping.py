"""Name mapping: a source's values (wrapper bidder codes, ad unit paths, media types) to what
WinAd observes. Owned by the deployment: %LOCALAPPDATA%\\WinAd\\mappings\\<source>.yaml.

Applied at comparison time, never stored, so fixing the file fixes old sessions too. A value
that resolves to nothing is kept, counted and flagged: never dropped, never guessed.

    bidder:
      suffixes: { _s2s: server }        # stripped before lookup, kept as the path
      map: { ix: Index Exchange }       # external value -> WinAd vendor
      channels: { adx: Google AdX }     # real values that are not Prebid bidders
      ignore: [other, unmapped]
    ad_unit:
      map: { "/1234/desktop_*": "/1234/desktop_*" }
    media_type:
      map: { banner: display }
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from winad.core.classifier import Classifier

# How a value resolved, in resolution order.
IGNORED, CHANNEL, FILE, BUILT_IN, NAME, UNMAPPED = (
    "ignored", "channel", "file", "built-in", "name match", "unmapped",
)  # fmt: skip


BUILT_IN_SUFFIX = "_s2s"  # stripped (path "server") when the mapping file lists no suffix for it


class MappingError(ValueError):
    pass


@dataclass(frozen=True)
class Resolution:
    value: str
    how: str
    vendor: str | None = None  # WinAd vendor, or the channel label for a channel
    path: str | None = None  # "client" or "server" (from a suffix) for bidders

    @property
    def is_bidder(self) -> bool:
        """Counts towards coverage: a bidder value, resolved or not (not a channel or ignored)."""
        return self.how not in (IGNORED, CHANNEL)

    @property
    def resolved(self) -> bool:
        return self.how in (FILE, BUILT_IN, NAME)


def _lower_map(raw: Any, where: str) -> dict[str, str | None]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise MappingError(f"{where} must be a mapping")
    return {str(k).strip().lower(): (str(v).strip() if v else None) for k, v in raw.items()}


@dataclass
class Mapping:
    suffixes: dict[str, str] = field(default_factory=dict)
    bidders: dict[str, str | None] = field(default_factory=dict)
    channels: dict[str, str | None] = field(default_factory=dict)
    ignore: set[str] = field(default_factory=set)
    ad_units: dict[str, str | None] = field(default_factory=dict)
    media_types: dict[str, str | None] = field(default_factory=dict)
    path: Path | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any], path: Path | None = None) -> Mapping:
        bidder = {} if raw.get("bidder") is None else raw["bidder"]
        if not isinstance(bidder, dict):
            raise MappingError("'bidder' must be a mapping")
        ignore = [] if bidder.get("ignore") is None else bidder["ignore"]
        if not isinstance(ignore, list):
            raise MappingError("'bidder.ignore' must be a list")
        suffixes = {
            k: v or "server"
            for k, v in _lower_map(bidder.get("suffixes"), "bidder.suffixes").items()
        }
        return cls(
            # Longest suffix first, so "_s2s_video" wins over "_video".
            suffixes=dict(sorted(suffixes.items(), key=lambda kv: -len(kv[0]))),  # type: ignore[arg-type]
            bidders=_lower_map(bidder.get("map"), "bidder.map"),
            channels=_lower_map(bidder.get("channels"), "bidder.channels"),
            ignore={str(v).strip().lower() for v in ignore},
            ad_units=_lower_map((raw.get("ad_unit") or {}).get("map"), "ad_unit.map"),
            media_types=_lower_map((raw.get("media_type") or {}).get("map"), "media_type.map"),
            path=path,
        )  # fmt: skip

    def resolve_bidder(self, value: str, classifier: Classifier) -> Resolution:
        key = value.strip().lower()
        if key in self.ignore:
            return Resolution(value, IGNORED)
        if key in self.channels:
            return Resolution(value, CHANNEL, self.channels[key] or value)
        base, path = key, "client"
        for suffix, suffix_path in self.suffixes.items():
            if key.endswith(suffix) and len(key) > len(suffix):
                base, path = key[: -len(suffix)], suffix_path
                break
        else:
            # Prebid Server's "_s2s" convention is built in, like the classifier's fold.
            if key.endswith(BUILT_IN_SUFFIX) and len(key) > len(BUILT_IN_SUFFIX):
                base, path = key[: -len(BUILT_IN_SUFFIX)], "server"
        for candidate in dict.fromkeys((key, base)):
            if self.bidders.get(candidate):
                return Resolution(value, FILE, self.bidders[candidate], path)
        built_in = classifier.bidder_codes.get(base)
        if built_in:
            return Resolution(value, BUILT_IN, built_in, path)
        by_name = classifier.vendor_for_code(base)
        if by_name:
            return Resolution(value, NAME, by_name, path)
        return Resolution(value, UNMAPPED, None, path)

    def resolve_ad_unit(self, value: str) -> str | None:
        """The observed path (or glob) an external ad unit corresponds to; None if unmapped."""
        key = value.strip().lower()
        if self.ad_units.get(key):
            return self.ad_units[key]
        for pattern, target in self.ad_units.items():
            if target and fnmatch.fnmatchcase(key, pattern):
                return target
        return None

    def resolve_media_type(self, value: str) -> str | None:
        return self.media_types.get(value.strip().lower()) or None


def load_mapping(path: Path | None) -> Mapping:
    """Read a mapping file. A missing file is an empty mapping: built-ins and names still apply."""
    if path is None or not path.is_file():
        return Mapping(path=path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise MappingError(f"{path}: not valid YAML ({e})") from None
    if not isinstance(raw, dict):
        raise MappingError(f"{path}: expected a mapping at the top level")
    try:
        return Mapping.from_dict(raw, path)
    except MappingError as e:
        raise MappingError(f"{path}: {e}") from None


@dataclass(frozen=True)
class Coverage:
    """Weighted share of bidder values that resolved to a WinAd vendor.

    Weight is production impressions where the source has them. Channels and ignored values
    are reported beside it, not inside it: they are not bidders, so they can't be mapped.
    """

    resolved: float
    unmapped: float
    channel: float
    ignored: float

    @property
    def share(self) -> float | None:
        bidders = self.resolved + self.unmapped
        return self.resolved / bidders if bidders else None

    def describe(self) -> str:
        if self.share is None:
            return "mapping coverage: no bidder values"
        return (
            f"mapping coverage: {self.share:.1%} of bidder impressions resolved to a WinAd vendor"
        )


def coverage(weighted: Iterable[tuple[Resolution, float]]) -> Coverage:
    totals = {"resolved": 0.0, "unmapped": 0.0, "channel": 0.0, "ignored": 0.0}
    for res, weight in weighted:
        if res.how == IGNORED:
            totals["ignored"] += weight
        elif res.how == CHANNEL:
            totals["channel"] += weight
        elif res.resolved:
            totals["resolved"] += weight
        else:
            totals["unmapped"] += weight
    return Coverage(**totals)


def add_stubs(path: Path, values: Iterable[str]) -> list[str]:
    """Add unmapped bidder values to the mapping file as empty `bidder.map` entries to fill in.

    The file is rewritten (comments are not kept), so the previous version is saved beside it
    as <name>.yaml.bak first. Returns the values added.
    """
    raw: dict[str, Any] = {}
    if path.is_file():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise MappingError(f"{path}: expected a mapping at the top level")
    bidder = raw.setdefault("bidder", {}) or {}
    raw["bidder"] = bidder
    entries = bidder.setdefault("map", {}) or {}
    bidder["map"] = entries
    existing = {str(k).lower() for k in entries}
    added = [v for v in dict.fromkeys(values) if v.lower() not in existing]
    if not added:
        return []
    for v in added:
        entries[v] = None
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
    path.write_text(
        "# WinAd mapping file. Fill in the WinAd vendor for each empty bidder.map entry.\n"
        + yaml.safe_dump(raw, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return added
