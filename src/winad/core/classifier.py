"""Decide whether a URL is ad traffic, and which vendor and category it belongs to."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import yaml

from winad.core.rules_overlay import load_base, load_overlay, merge_rules

_MATCH_KEYS = {"host_suffix", "host_contains", "path_contains", "path_regex", "query_contains"}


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
    query_contains: tuple[str, ...] = ()
    # Seller domains this vendor uses in ads.txt / sellers.json, which often differ from its
    # traffic hosts (indexexchange.com vs casalemedia.com). Not used for classification.
    ads_txt: tuple[str, ...] = ()

    def matches(self, host: str, path: str, query: str = "") -> bool:
        """All specified fields must match; any value within a field may match."""
        if self.host_suffix and not any(
            host == s or host.endswith("." + s) for s in self.host_suffix
        ):
            return False
        if self.host_contains and not any(s in host for s in self.host_contains):
            return False
        if self.path_contains and not any(s in path for s in self.path_contains):
            return False
        if self.query_contains and not any(s in query for s in self.query_contains):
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
        ads_txt = raw.get("ads_txt") or ()
        return cls(
            vendor=str(raw["vendor"]),
            category=str(raw["category"]),
            # Hosts are case-insensitive; paths are not, so they keep their case.
            host_suffix=as_tuple("host_suffix", lower=True),
            host_contains=as_tuple("host_contains", lower=True),
            path_contains=as_tuple("path_contains", lower=False),
            path_regex=re.compile(regex, re.IGNORECASE) if regex else None,
            query_contains=as_tuple("query_contains", lower=False),
            ads_txt=tuple(
                str(d).lower() for d in ([ads_txt] if isinstance(ads_txt, str) else ads_txt)
            ),
        )


def _norm(name: str) -> str:
    """Lower-case letters and digits only: "Media.net" -> "medianet"."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _host_pattern(hosts: tuple[str, ...]) -> re.Pattern[str]:
    """Any of `hosts` (or a subdomain) appearing as a host inside free text or markup."""
    alternatives = "|".join(re.escape(h) for h in hosts)
    return re.compile(rf"(?<![\w.-])(?:[\w-]+\.)*(?:{alternatives})(?![\w.-]*[\w-])", re.I)


class Classifier:
    def __init__(
        self,
        rules: list[Rule],
        ignore_hosts: tuple[str, ...] = (),
        bidder_codes: dict[str, str] | None = None,
        buyers: dict[str, tuple[str, ...]] | None = None,
    ):
        self.rules = rules
        self.ignore_hosts = tuple(h.lower() for h in ignore_hosts)
        self.bidder_codes = {k.lower(): v for k, v in (bidder_codes or {}).items()}
        self.buyers = {b: tuple(h.lower() for h in hosts) for b, hosts in (buyers or {}).items()}
        self._buyer_patterns = [(b, _host_pattern(h)) for b, h in self.buyers.items() if h]
        # Answers of `vendor_for_code`, misses included, by lower-case code. A rules reload
        # (Admin, overlay) builds a new Classifier, so a stale answer never outlives its rules;
        # nothing edits `rules` or `bidder_codes` in place.
        self._code_vendors: dict[str, str | None] = {}

    # Categories whose own hosts can double as their ads.txt seller domain (pubmatic.com).
    _SELLER_CATEGORIES = ("ssp", "video", "ad_server", "ad_library")

    def vendor_for_ads_txt(self, domain: str) -> str | None:
        """The vendor behind an ads.txt ad system domain: an explicit `ads_txt` entry first,
        then a seller-type rule whose host matches the domain (or a parent of it)."""
        domain = domain.strip().lower()
        for rule in self.rules:
            if domain in rule.ads_txt:
                return rule.vendor
        for rule in self.rules:
            if rule.category in self._SELLER_CATEGORIES and any(
                domain == h or domain.endswith("." + h) for h in rule.host_suffix
            ):
                return rule.vendor
        return None

    def explicit_ads_txt(self, vendor: str) -> tuple[str, ...]:
        """Only the `ads_txt` entries listed for `vendor` (no host fallback)."""
        out: dict[str, None] = {}
        for rule in self.rules:
            if rule.vendor == vendor:
                out.update(dict.fromkeys(rule.ads_txt))
        return tuple(out)

    def ads_txt_domains(self, vendor: str) -> tuple[str, ...]:
        """Every domain that would resolve to `vendor` in ads.txt: its explicit `ads_txt`
        entries, then the hosts of its seller-type rules."""
        out: dict[str, None] = {}
        for rule in self.rules:
            if rule.vendor == vendor:
                out.update(dict.fromkeys(rule.ads_txt))
        for rule in self.rules:
            if rule.vendor == vendor and rule.category in self._SELLER_CATEGORIES:
                out.update(dict.fromkeys(rule.host_suffix))
        return tuple(out)

    def vendors(self) -> list[str]:
        """Every vendor name in the rules, in rule order, without duplicates."""
        return list(dict.fromkeys(r.vendor for r in self.rules))

    def vendor_for_code(self, code: str | None) -> str | None:
        """The vendor behind a Prebid bidder code or PBS seat ("ttd" -> "The Trade Desk").

        Callers ask once per event, and a code no rule names scans every vendor with a regex
        each, so each answer is kept (a miss too)."""
        if not code:
            return None
        key = code.lower()
        if key not in self._code_vendors:
            self._code_vendors[key] = self._find_vendor_for_code(key)
        return self._code_vendors[key]

    def _find_vendor_for_code(self, code: str) -> str | None:
        """`vendor_for_code` for a lower-case code, without the cache."""
        known = self.bidder_codes.get(code)
        if known:
            return known
        # Prebid Server variants of a client bidder ("ix_s2s", "rubicon_s2s") are the same
        # vendor; callers that care about the path read it from the code or the source.
        base = code.removesuffix("_s2s")
        if base != code and base:
            return self.vendor_for_code(base)
        key = _norm(code)
        for vendor in self.vendors():
            name = _norm(vendor)
            if name and (name == key or (len(name) >= 4 and key.startswith(name))):
                return vendor
        return None

    def resolve(self, query: str) -> list[str]:
        """Vendor names a person means by `query`: a bidder code, a vendor or buyer name, or
        part of one. An exact code or name wins; otherwise every name containing it."""
        code = self.bidder_codes.get(query.lower())
        if code:
            return [code]
        names = list(dict.fromkeys([*self.vendors(), *self.buyers]))
        key = _norm(query)
        exact = [n for n in names if _norm(n) == key]
        if exact:
            return exact
        by_code = self.vendor_for_code(query)
        if by_code:
            return [by_code]
        return [n for n in names if key and key in _norm(n)]

    def buyers_in(self, text: str | None) -> list[str]:
        """DSPs whose hosts appear in a bid's markup or URLs, in rule order."""
        if not text:
            return []
        lower = text.lower()  # the substring test is far cheaper than the pattern on long markup
        return [
            b
            for b, pattern in self._buyer_patterns
            if any(h in lower for h in self.buyers[b]) and pattern.search(text)
        ]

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
            if rule.matches(host, path, parts.query):
                return Match(rule.vendor, rule.category)
        return None

    @classmethod
    def from_yaml(cls, text: str) -> Classifier:
        return cls.from_dict(yaml.safe_load(text) or {})

    @classmethod
    def from_dict(cls, raw: dict) -> Classifier:
        buyers = {
            str(entry["buyer"]): tuple(str(h) for h in entry.get("hosts") or ())
            for entry in raw.get("buyers") or []
        }
        return cls(
            [Rule.from_dict(r) for r in raw.get("rules") or []],
            tuple(str(h) for h in raw.get("ignore_hosts") or ()),
            {str(k): str(v) for k, v in (raw.get("bidder_codes") or {}).items()},
            buyers,
        )

    @classmethod
    def validated(cls, raw: dict) -> Classifier:
        """`from_dict` with every problem raised as a ValueError naming the rule."""
        try:
            return cls.from_dict(raw)
        except KeyError as e:
            raise ValueError(f"a rule is missing {e}") from None
        except re.error as e:
            raise ValueError(f"bad path_regex: {e}") from None
        except (TypeError, AttributeError) as e:
            raise ValueError(f"malformed rules: {e}") from None

    @classmethod
    def load_default(cls) -> Classifier:
        """The rules shipped with WinAd (or a full %LOCALAPPDATA%\\WinAd\\rules.yaml override,
        if present), with the local overlay rules.local.yaml applied on top."""
        return cls.from_dict(merge_rules(load_base(), load_overlay()))
