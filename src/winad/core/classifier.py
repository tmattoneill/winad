"""Decide whether a URL is ad traffic, and which vendor and category it belongs to."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from winad.paths import data_dir, read_packaged_text

_MATCH_KEYS = {"host_suffix", "host_contains", "path_contains", "path_regex"}


@dataclass(frozen=True)
class Match:
    vendor: str
    category: str


@dataclass(frozen=True)
class Rule:
    vendor: str
    category: str
    host_suffix: tuple[str, ...] = ()
    host_contains: tuple[str, ...] = ()
    path_contains: tuple[str, ...] = ()
    path_regex: re.Pattern[str] | None = None

    def matches(self, host: str, path: str) -> bool:
        """All specified fields must match; any value within a field may match."""
        if self.host_suffix and not any(
            host == s or host.endswith("." + s) for s in self.host_suffix
        ):
            return False
        if self.host_contains and not any(s in host for s in self.host_contains):
            return False
        if self.path_contains and not any(s in path for s in self.path_contains):
            return False
        return not (self.path_regex and not self.path_regex.search(path))

    @classmethod
    def from_dict(cls, raw: dict) -> Rule:
        match = raw.get("match") or {}
        unknown = set(match) - _MATCH_KEYS
        if unknown:
            raise ValueError(f"Rule {raw.get('vendor')!r}: unknown match keys {sorted(unknown)}")
        if not match:
            raise ValueError(f"Rule {raw.get('vendor')!r} has an empty match block")

        def as_tuple(key: str, *, lower: bool) -> tuple[str, ...]:
            value = match.get(key)
            if value is None:
                return ()
            values = [value] if isinstance(value, str) else list(value)
            return tuple(str(v).lower() if lower else str(v) for v in values)

        regex = match.get("path_regex")
        return cls(
            vendor=str(raw["vendor"]),
            category=str(raw["category"]),
            # Hosts are case-insensitive; paths are not, so they keep their case.
            host_suffix=as_tuple("host_suffix", lower=True),
            host_contains=as_tuple("host_contains", lower=True),
            path_contains=as_tuple("path_contains", lower=False),
            path_regex=re.compile(regex, re.IGNORECASE) if regex else None,
        )


class Classifier:
    def __init__(self, rules: list[Rule], ignore_hosts: tuple[str, ...] = ()):
        self.rules = rules
        self.ignore_hosts = tuple(h.lower() for h in ignore_hosts)

    def is_ignored(self, host: str) -> bool:
        """First-party/app hosts that are never ads and shouldn't clutter reports."""
        host = host.lower()
        return any(host == s or host.endswith("." + s) for s in self.ignore_hosts)

    def classify(self, url: str) -> Match | None:
        """Return the first matching rule's vendor and category, or None for non-ad traffic."""
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        if parts.scheme not in ("http", "https", "ws", "wss"):
            return None
        host = (parts.hostname or "").lower()
        if self.is_ignored(host):
            return None
        path = parts.path or "/"
        for rule in self.rules:
            if rule.matches(host, path):
                return Match(rule.vendor, rule.category)
        return None

    @classmethod
    def from_yaml(cls, text: str) -> Classifier:
        raw = yaml.safe_load(text) or {}
        return cls(
            [Rule.from_dict(r) for r in raw.get("rules") or []],
            tuple(str(h) for h in raw.get("ignore_hosts") or ()),
        )

    @classmethod
    def load_default(cls) -> Classifier:
        """Use %LOCALAPPDATA%\\WinAd\\rules.yaml if present, else the rules shipped with WinAd."""
        override: Path = data_dir() / "rules.yaml"
        if override.is_file():
            return cls.from_yaml(override.read_text(encoding="utf-8"))
        return cls.from_yaml(read_packaged_text("config", "rules.yaml"))
