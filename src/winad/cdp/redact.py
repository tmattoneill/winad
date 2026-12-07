"""Redact a CDP recording so a slice of it can be committed as a test fixture.

Recordings hold cookies, IDs, IP addresses and Medal's first-party targeting. A fixture keeps
the *structure* (event order, request IDs, hosts, paths, statuses, header names, MIME types,
timings) and replaces the *values* with stable tokens: the same value always becomes the same
token within one fixture, so correlation still works. Tokens come from an HMAC with a random
key that is never saved, so they can't be reversed by guessing low-entropy values.

The policy is allowlist-first: header values, query values and strings in request bodies are
kept only when they are clearly harmless; everything else becomes a token. On top of that the
redactor learns the user's own values from Medal's ad page URL (uid, ppid, hashed email, IP,
and the interests and age range inside `at`) and scrubs them wherever they appear.

`check_lines` scans the output for anything that still looks sensitive.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

TOKEN_RE = re.compile(r"rdx[0-9a-f]{8}")

# Header values kept as they are. Everything else is tokenised unless short and plain.
SAFE_HEADERS = {
    ":authority", ":method", ":scheme", ":status",
    "accept", "accept-encoding", "accept-language", "accept-ranges",
    "access-control-allow-credentials", "access-control-allow-headers",
    "access-control-allow-methods", "access-control-allow-origin",
    "access-control-expose-headers", "access-control-max-age",
    "access-control-request-headers", "access-control-request-method",
    "age", "alt-svc", "cache-control", "connection", "content-encoding", "content-language",
    "content-length", "content-type", "cross-origin-embedder-policy",
    "cross-origin-opener-policy", "cross-origin-resource-policy", "date", "expires",
    "last-modified", "pragma", "priority", "server", "strict-transport-security",
    "timing-allow-origin", "transfer-encoding", "upgrade", "upgrade-insecure-requests",
    "user-agent", "vary", "via", "x-content-type-options", "x-frame-options",
    "x-xss-protection", "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
    "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "sec-fetch-storage-access",
    "sec-fetch-user", "sec-websocket-extensions", "sec-websocket-version",
}  # fmt: skip
URL_HEADERS = {"referer", "location", "origin", "content-location"}
COOKIE_HEADERS = {"cookie", "set-cookie"}
SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "x-api-key", "x-auth-token"}
HEADER_DICT_KEYS = {"headers", "requestHeaders", "responseHeaders"}

# Query parameters and body keys whose values are always tokenised, however short.
SENSITIVE_KEYS = {
    "uid", "ppid", "puid", "ipv4", "ipv6", "ip", "e", "id", "user", "userid", "user_id",
    "uuid", "partner_uid", "visitorid", "src.visitorid", "code", "key", "token", "auth",
    "sid", "session", "email", "idfa", "gaid", "ifa", "adid", "cookie", "buyeruid",
    "keywords", "kw", "interests", "gameinterests", "genreinterests", "agerange", "age",
    "yob", "gender", "segment", "segments", "lat", "lon", "zip", "city", "at",
    "equivalentweburlb64", "sharedid", "pubcid",
}  # fmt: skip

# CDP fields that carry no personal data and must stay intact for correlation.
KEEP_KEYS = {
    "method", "type", "sessionId", "targetId", "requestId", "loaderId", "frameId",
    "parentId", "openerId", "openerFrameId", "browserContextId", "mimeType", "protocol",
    "resourceType", "errorText", "blockedReason", "corsErrorStatus", "level", "source",
    "securityState", "statusText", "priority", "referrerPolicy", "initialPriority",
    "mixedContentType", "cacheStorageCacheName", "subtype", "className", "objectId",
    "executionContextId", "uniqueId", "scriptId", "functionName", "crossOriginIsolatedContextType",
    "secureContextType", "gatedAPIFeatures", "adFrameType", "keyExchange", "cipher",
    "keyExchangeGroup", "mac", "issuer", "subjectName", "sanList", "certificateTransparencyCompliance",
    "encryptedClientHello", "expression", "workerType", "routerRuleId", "serviceWorkerResponseSource",
    "connectionId", "alternateProtocolUsage", "charset", "transferSize", "reason",
}  # fmt: skip
URL_KEYS = {
    "url", "documentURL", "redirectURL", "requestURL", "scriptURL", "sourceURL",
    "unreachableUrl", "urlFragment", "href", "origin", "topFrameOrigin",
}  # fmt: skip

_PLAIN_SHORT = re.compile(r"[A-Za-z0-9_.,:*/ -]{0,12}")
_LONG_DIGITS = re.compile(r"\d{7,}")
_URL_IN_TEXT = re.compile(r"(?:https?|wss?|file)://[^\s\"'<>\\)]+")
_USER_PATH = re.compile(r"([A-Za-z]:(?:\\\\|\\|/)+Users(?:\\\\|\\|/)+)([^\\/\s\"']+)")
# macOS and Linux home folders. The lookbehind keeps out web paths such as
# https://medal.tv/home/feed, where the slash follows a host or another path segment.
_UNIX_USER_PATH = re.compile(r"(?<![\w.\-\]])(/(?:Users|home)/+)([^\\/\s\"']+)")
# Anchored and bounded: an unanchored [..]+@ rescans long base64 runs from every position.
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}"
)
_IPV4 = re.compile(
    r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])"
)
# A run of hex groups joined by colons, as loose as IPv6 can be written. `_ipv6_address` then
# decides if it is one. The lookarounds stop it taking a slice out of a longer colon chain
# (a MAC address, a certificate fingerprint) or out of a word, but let "ip:2a00::1" through.
_IPV6 = re.compile(
    r"(?<!\w)(?<![0-9A-Fa-f]:)(?<!::)"
    r"(?:[0-9A-Fa-f]{0,4}:){2,7}(?:[0-9A-Fa-f]{1,4}|:)(?:%\w{1,16})?(?!\w|:[\w:]|\.\d)"
)
# A latitude or longitude with three or more decimals next to its key, as it looks in JSON
# text that never parsed (cut off), where `_json` could not redact the float.
_COORDINATES = re.compile(
    r"""((?i:["']?\b(?:lat|lon|lng|latitude|longitude)\b["']?)\s*[:=]\s*["']?)(-?\d{1,3}\.\d{3,})"""
)
# Long runs that mix letters and digits (IDs, hashes, base64), or long digit runs.
_ID_IN_TEXT = re.compile(
    r"(?<![A-Za-z0-9_\-])(?=[A-Za-z0-9_\-+/=]*\d)(?=[A-Za-z0-9_\-+/=]*[A-Za-z])[A-Za-z0-9_\-+/=]{20,}"
    r"|(?<!\d)\d{9,}(?!\d)"
)
# Chromium's frame, loader, request and context IDs: random per run, needed intact.
CDP_ID = re.compile(r"[0-9A-F]{32}|-?\d+\.-?\d+")
_ID_SEGMENT = re.compile(
    r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9_\-=.~]{16,}|\d{8,}|(?=.*[a-fA-F])[0-9a-fA-F]{12,}"
)


def _wordy(value: str) -> bool:
    """Lower-case words joined by _ - . with short numbers: a flag or slug, not an ID."""
    parts = [p for p in re.split(r"[_\-.]", value) if p]
    return any(p.isalpha() for p in parts) and all(
        (p.isalpha() and p.islower() and len(p) >= 3) or (p.isdigit() and len(p) <= 4)
        for p in parts
    )


def _timestamp(value: str) -> bool:
    """Epoch seconds/milliseconds or a YYYYMMDD[hhmm..] date: not an identifier."""
    if not value.isdigit():
        return False
    n = int(value)
    if len(value) == 10 and 1_400_000_000 <= n <= 2_100_000_000:
        return True
    if len(value) == 13 and 1_400_000_000_000 <= n <= 2_100_000_000_000:
        return True
    return 8 <= len(value) <= 14 and value.startswith(("19", "20")) and value[4:6] <= "12"


_HOSTNAME = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}")


def looks_like_id(value: str) -> bool:
    return (
        bool(_ID_SEGMENT.fullmatch(value))
        and not CDP_ID.fullmatch(value)
        and not _HOSTNAME.fullmatch(value)
        and not _wordy(value)
        and not _timestamp(value)
    )


def _ipv6_address(candidate: str) -> ipaddress.IPv6Address | None:
    """The address if `candidate` is an IPv6 address that can identify someone, else None.

    A `::` form needs three groups. That leaves out `Foo::Bar`, `fe80::1` and `::1`, which
    read as code or carry no identity, and keeps the real ones (`2a00:1450::200e`, a /64
    prefix, an EUI-64 address). Anything that is not valid IPv6 (`12:34:56`) is None.
    """
    try:
        address = ipaddress.IPv6Address(candidate.strip("[]"))
    except ValueError:
        return None
    groups = [g for g in candidate.partition("%")[0].split(":") if g]
    return address if "::" not in candidate or len(groups) >= 3 else None


def _has_ipv6(value: str) -> bool:
    return any(_ipv6_address(m.group(0)) is not None for m in _IPV6.finditer(value))


def _scrub_user_paths(value: str) -> str:
    """Replace the user name in Windows, macOS and Linux home paths with `user`."""
    value = _USER_PATH.sub(lambda m: m.group(1) + "user", value)
    return _UNIX_USER_PATH.sub(lambda m: m.group(1) + "user", value)


def _entropy(s: str) -> float:
    counts = Counter(s)
    return -sum(n / len(s) * math.log2(n / len(s)) for n in counts.values())


@dataclass
class Redactor:
    key: bytes = field(default_factory=lambda: os.urandom(16))
    secrets: set[str] = field(default_factory=set)  # originals replaced (>= 12 chars)
    known: dict[str, str] = field(default_factory=dict)  # learned personal values -> token
    counts: Counter[str] = field(default_factory=Counter)
    _known_re: re.Pattern[str] | None = None

    # -- tokens -----------------------------------------------------------------------

    def token(self, value: str, kind: str = "value", *, sensitive: bool | None = None) -> str:
        """Replace a value with a stable token.

        `sensitive` values (cookies, IDs, learned values, sensitive keys) are remembered so
        `check_lines` can prove none of them survived elsewhere. Values tokenised only out
        of caution (long but ordinary strings) are not tracked. Default: ID-like = sensitive.
        """
        if not value or TOKEN_RE.fullmatch(value):
            return value
        if TOKEN_RE.search(value):
            sensitive = False  # contains output we already redacted
        if sensitive is None:
            sensitive = looks_like_id(value)
        if sensitive and len(value) >= 12:
            self.secrets.add(value)
        self.counts[kind] += 1
        digest = hmac.new(self.key, value.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"rdx{digest[:8]}"

    def ip(self, value: str) -> str:
        """Map public IPs into TEST-NET-3 (203.0.113.0/24), stably; keep loopback/private.

        IPv6 keeps only loopback and unspecified. Link-local and unique-local addresses are
        mapped too, because an EUI-64 interface ID carries the machine's hardware address.
        """
        try:
            addr = ipaddress.ip_address(value.strip("[]").partition("%")[0])
        except ValueError:
            return self.token(value, "ip")
        if addr.is_loopback or addr.is_unspecified or (addr.version == 4 and addr.is_private):
            return value
        self.counts["ip"] += 1
        # Hash the parsed address so "[::1f]", "::1f" and "::1F" map to one stand-in.
        digest = hmac.new(self.key, str(addr).encode(), hashlib.sha256).digest()
        return f"203.0.113.{digest[0] % 254 + 1}"

    # -- learning ---------------------------------------------------------------------

    def learn_from(self, messages: list[dict[str, Any]]) -> None:
        """Collect the user's own values from Medal-style ad page URLs (ppid=..., at=...)."""
        found: set[str] = set()
        for msg in messages:
            for url in _URL_IN_TEXT.findall(json.dumps(msg)):
                if "ppid=" not in url and "&at=" not in url:
                    continue
                for piece in urlsplit(url).query.split("&"):
                    k, _, v = piece.partition("=")
                    v = unquote(v)
                    if k in ("uid", "ppid", "e", "ipv4", "ipv6") and len(v) >= 4:
                        found.add(v)
                    elif k == "at":
                        found.update(_leaf_strings(_b64_json(v)))
        user = os.environ.get("USERNAME") or os.environ.get("USER")
        if user and len(user) >= 3:
            found.add(user)
        for value in found:
            # Plain words ("action", "sandbox") are generic and would scrub unrelated text;
            # the personal link is in the targeting params, which are tokenised whole.
            if len(value) >= 4 and (re.search(r"[\d\-_:@]", value) or len(value) >= 10):
                self.known[value] = self.token(value, "learned", sensitive=True)
        if self.known:
            alternatives = sorted(self.known, key=len, reverse=True)
            self._known_re = re.compile(
                r"(?<![A-Za-z0-9])("
                + "|".join(re.escape(v) for v in alternatives)
                + r")(?![A-Za-z0-9])"
            )

    def harmless(self, value: str) -> bool:
        """Short, plain, no long numbers, nothing we learned: safe to keep as is."""
        return (
            bool(_PLAIN_SHORT.fullmatch(value))
            and not _LONG_DIGITS.search(value)
            and not _has_ipv6(value)  # short ones, such as 2a00:1450::1, fit _PLAIN_SHORT
            and self.scrub_known(value) == value
        )

    def scrub_known(self, value: str) -> str:
        if self._known_re is None:
            return value
        return self._known_re.sub(lambda m: self.known[m.group(1)], value)

    # -- values -----------------------------------------------------------------------

    def text(self, value: str) -> str:
        """Free text (console messages, titles, unknown fields)."""
        if not value:
            return value
        out = self.scrub_known(value)
        out = _URL_IN_TEXT.sub(lambda m: self.url(m.group(0)), out)
        out = _scrub_user_paths(out)
        out = _EMAIL.sub(lambda m: self.token(m.group(0), "email", sensitive=True), out)
        out = _IPV4.sub(lambda m: self.ip(m.group(0)), out)
        out = _IPV6.sub(lambda m: self._ipv6_in_text(m.group(0)), out)
        out = _COORDINATES.sub(lambda m: m.group(1) + f"{self._float(float(m.group(2))):.2f}", out)
        return _ID_IN_TEXT.sub(lambda m: self._id_in_text(m.group(0)), out)

    def _ipv6_in_text(self, candidate: str) -> str:
        return candidate if _ipv6_address(candidate) is None else self.ip(candidate)

    def _id_in_text(self, value: str) -> str:
        if CDP_ID.fullmatch(value) or _wordy(value) or _timestamp(value) or TOKEN_RE.search(value):
            return value
        return self.token(value, "id", sensitive=True)

    def url(self, value: str) -> str:
        if not value:
            return value
        try:
            parts = urlsplit(value)
        except ValueError:
            return self.token(value, "url")
        scheme = parts.scheme.lower()
        if scheme == "data":
            head = value.split(",", 1)[0]
            return f"{head},<{len(value)} chars redacted>"
        if scheme == "blob":
            return "blob:" + self.url(value[5:])
        if scheme == "file":
            unuser = _scrub_user_paths(value)
            return (
                "file://" + self._path(unuser[len("file://") :])
                if unuser.startswith("file://")
                else unuser
            )
        if scheme and scheme not in ("http", "https", "ws", "wss"):
            return self.text(value)
        host = parts.hostname or ""
        try:
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            port = ""
        netloc = self._host(host) + port
        path = self._path(parts.path)
        query = self._query(parts.query)
        fragment = self.token(parts.fragment, "fragment") if parts.fragment else ""
        return urlunsplit((parts.scheme, netloc, path, query, fragment))

    def _host(self, host: str) -> str:
        if ":" in host:  # urlsplit hands back an IPv6 host without its brackets
            masked = self.ip(host)
            return f"[{masked}]" if ":" in masked else masked
        return self.ip(host) if _IPV4.fullmatch(host) else host

    def _path(self, path: str) -> str:
        return "/".join(self._segment(seg) for seg in path.split("/"))

    def _segment(self, seg: str) -> str:
        if not seg:
            return seg
        decoded = unquote(seg)
        if decoded.startswith(("http://", "https://", "ws://", "wss://")):
            return quote(self.url(decoded), safe="")  # a whole URL used as a path segment
        if _IPV4.fullmatch(decoded) or (
            _IPV6.fullmatch(decoded) and _ipv6_address(decoded) is not None
        ):
            return self.ip(decoded)
        if "=" in decoded:  # matrix or query-style params: a=1;b=2 or a=1&b=2
            return "".join(
                p if p in (";", "&") else self._param(p) for p in re.split(r"([;&])", seg)
            )
        stem, dot, ext = seg.rpartition(".") if "." in seg[-6:] else (seg, "", "")
        target = stem if dot else seg
        if target and (looks_like_id(unquote(target)) or self.scrub_known(target) != target):
            target = self.token(unquote(target), "path", sensitive=True)
        return target + (dot + ext if dot else "")

    def _query(self, query: str) -> str:
        if not query:
            return query
        return "&".join(self._param(piece) for piece in query.split("&"))

    def _param(self, piece: str) -> str:
        k, sep, v = piece.partition("=")
        if not sep:  # a bare value, not key=value
            return self._query_value("", k)
        dk = unquote(k)
        if not self._plain_key(dk):
            k = self.token(dk, "query")
        return k + sep + self._query_value(dk.lower(), v)

    def _plain_key(self, key: str) -> bool:
        return (
            len(key) <= 40
            and not any(c in key for c in "&=?/")
            and not _ID_IN_TEXT.search(key)
            and not looks_like_id(key)
            and self.scrub_known(key) == key
        )

    def _query_value(self, key: str, raw: str) -> str:
        decoded = unquote(raw)
        if key not in SENSITIVE_KEYS and self.harmless(decoded):
            return raw
        return self.token(decoded, "query", sensitive=key in SENSITIVE_KEYS or None)

    def headers(self, headers: dict[str, Any]) -> dict[str, Any]:
        return {name: self.header(name, value) for name, value in headers.items()}

    def header(self, name: str, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        lname = name.lower()
        if lname in SAFE_HEADERS:
            return self.scrub_known(value)
        if lname in URL_HEADERS:
            return self.url(value)
        if lname == ":path":
            return self._path(value.split("?", 1)[0]) + (
                "?" + self._query(value.split("?", 1)[1]) if "?" in value else ""
            )
        if lname in COOKIE_HEADERS:
            return self.cookies(value, set_cookie=lname == "set-cookie")
        if lname in SENSITIVE_HEADERS:
            # Before harmless(): "Bearer abc" and "abcd1234" are short and plain, still secrets.
            return self.token(value, "header", sensitive=True)
        if self.harmless(value):
            return value
        return self.token(value, "header")

    def cookies(self, value: str, *, set_cookie: bool) -> str:
        if set_cookie:
            lines = []
            for line in value.split("\n"):
                first, *attrs = line.split(";")
                name, _, val = first.partition("=")
                name = self.text(name)
                val = self.token(val.strip(), "cookie", sensitive=True)
                lines.append(";".join([f"{name}={val}", *attrs]))
            return "\n".join(lines)
        pairs = []
        for pair in value.split(";"):
            name, sep, val = pair.partition("=")
            name = self.text(name)
            pairs.append(name + sep + (self.token(val, "cookie", sensitive=True) if sep else ""))
        return ";".join(pairs)

    def headers_text(self, value: str) -> str:
        lines = []
        for line in value.split("\r\n"):
            name, sep, val = line.partition(":")
            if sep and name and " " not in name:
                lines.append(f"{name}: {self.header(name, val.strip())}")
            else:
                lines.append(self.text(line))
        return "\r\n".join(lines)

    def body(self, value: str) -> str:
        """A request body: JSON is walked; form data is treated like a query string."""
        walked = self._json_text(value)
        if walked is not None:
            return walked
        stripped = value.strip()
        if "=" in stripped and "\n" not in stripped and " " not in stripped:
            return self._query(stripped)
        self.counts["body"] += 1
        return f"<{len(value)} chars redacted>"

    def _json_text(self, value: str) -> str | None:
        """`value` with its JSON object or array walked by key, or None if it is not one.

        Response bodies and console text come through here as well as request bodies, so
        short IDs under keys like `uid` and `pubcid`, and float coordinates, do not survive.
        """
        stripped = value.strip()
        if stripped[:1] not in ("{", "["):
            return None
        try:
            try:
                data = json.loads(stripped)
            except ValueError:
                return None  # starts like JSON but is not (cut off, or a log prefix)
            return json.dumps(self._json(data, None), separators=(",", ":"))
        except RecursionError:
            # Nested too deep to walk. Drop the text rather than let it through unchecked.
            self.counts["body"] += 1
            return f"<{len(value)} chars redacted>"

    def _json(self, node: Any, key: str | None) -> Any:
        if isinstance(node, dict):
            return {k: self._json(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [self._json(v, key) for v in node]
        if isinstance(node, bool) or node is None:
            return node
        if isinstance(node, float):
            return self._float(node) if (key or "").lower() in SENSITIVE_KEYS else node
        if isinstance(node, int):
            if abs(node) >= 10**8 or (key or "").lower() in SENSITIVE_KEYS:
                digest = hmac.new(self.key, str(node).encode(), hashlib.sha256).hexdigest()
                return int(digest[:12], 16) % (10 ** max(1, len(str(abs(node)))))
            return node
        if isinstance(node, str):
            lkey = (key or "").lower()
            if node.startswith(("http://", "https://", "ws://", "wss://")):
                return self.url(node)
            if lkey in SENSITIVE_KEYS or _ID_SEGMENT.fullmatch(node):
                return self.token(node, "body", sensitive=True)
            if len(node) <= 32 and re.fullmatch(r"[A-Za-z0-9_.:/ -]*", node):
                return self.text(node)
            return self.token(node, "body")
        return node

    def _float(self, node: float) -> float:
        """A stable stand-in in [0, 90), the range of a valid latitude, with two decimals."""
        digest = hmac.new(self.key, repr(node).encode(), hashlib.sha256).hexdigest()
        return int(digest[:12], 16) % 9_000 / 100

    # -- messages ---------------------------------------------------------------------

    def message(self, msg: dict[str, Any]) -> dict[str, Any]:
        return self._walk(msg, None)

    def _walk(self, node: Any, key: str | None) -> Any:
        if isinstance(node, dict):
            if key in HEADER_DICT_KEYS and all(isinstance(v, str) for v in node.values()):
                return self.headers(node)
            if "name" in node and "value" in node and ("domain" in node or "path" in node):
                # A cookie object (associatedCookies, blockedCookies, ...).
                out = {k: self._walk(v, k) for k, v in node.items() if k != "value"}
                out["value"] = self.token(str(node["value"]), "cookie", sensitive=True)
                return out
            return {k: self._walk(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [self._walk(v, key) for v in node]
        if isinstance(node, str):
            return self.string(node, key)
        return node

    def string(self, value: str, key: str | None) -> str:
        if key in KEEP_KEYS or (key and key.lower().endswith("id") and CDP_ID.fullmatch(value)):
            return value
        if key in ("postData", "payload"):  # payload: ad hook events (Runtime.bindingCalled)
            return self.body(value)
        if key == "bytes":  # postDataEntries
            try:
                decoded = base64.b64decode(value, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                self.counts["body"] += 1
                return ""
            return base64.b64encode(self.body(decoded).encode("utf-8")).decode("ascii")
        if key == "payloadData":  # WebSocket frames: chat and realtime APIs
            self.counts["websocket"] += 1
            return f"<{len(value)} chars redacted>"
        if key == "headersText":
            return self.headers_text(value)
        if key == "cookieLine":
            return self.token(value, "cookie", sensitive=True)
        if key == "remoteIPAddress":
            return self.ip(value)
        if key in URL_KEYS or value.startswith(("http://", "https://", "ws://", "wss://")):
            return self.url(value)
        walked = self._json_text(value)  # response bodies and console text
        return walked if walked is not None else self.text(value)


def _b64_json(value: str) -> Any:
    try:
        padded = value + "=" * (-len(value) % 4)
        return json.loads(base64.urlsafe_b64decode(padded.replace("+", "-").replace("/", "_")))
    except (ValueError, binascii.Error):
        return None


def _leaf_strings(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [s for v in node.values() for s in _leaf_strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _leaf_strings(v)]
    if isinstance(node, str):
        return [node, *node.split("=")] if "=" in node else [node]
    return []


# -- checking ---------------------------------------------------------------------------


@dataclass
class Finding:
    kind: str
    preview: str  # masked: never the full value
    count: int
    where: str = ""  # first place it appears: "<event> <field path>"


def _strings(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [t for k, v in node.items() for t in (k, *_strings(v))]
    if isinstance(node, list):
        return [t for v in node for t in _strings(v)]
    return [node] if isinstance(node, str) else []


def _locate(lines: list[str], needle: str) -> str:
    """Event name and field path of the first occurrence of `needle` in the output."""
    for line in lines:
        if needle not in line:
            continue
        record = json.loads(line)
        msg = record["msg"]
        name = msg.get("method") or f"reply#{msg.get('id')}"
        path = _find_path(msg, needle)
        return f"{record['dir']} {name} {path}"
    return ""


def _find_path(node: Any, needle: str, path: str = "") -> str:
    if isinstance(node, dict):
        for k, v in node.items():
            if needle in k:
                return f"{path}.<key {k[:20]}>"
            found = _find_path(v, needle, f"{path}.{k}")
            if found:
                return found
    elif isinstance(node, list):
        for i, v in enumerate(node):
            found = _find_path(v, needle, f"{path}[{i}]")
            if found:
                return found
    elif isinstance(node, str) and needle in node:
        return path or "."
    return ""


def _mask(value: str) -> str:
    return (
        f"{value[:6]}... ({len(value)} chars)"
        if len(value) > 6
        else f"{value[:2]}... ({len(value)} chars)"
    )


def check_lines(lines: list[str], redactor: Redactor | None = None) -> list[Finding]:
    """Scan redacted output for anything that still looks sensitive (string values only)."""
    blob = "\n".join(t for line in lines for t in _strings(json.loads(line)["msg"]))
    findings: list[Finding] = []
    if redactor is not None:
        for value in sorted(redactor.secrets | set(redactor.known)):
            variants = {value, quote(value, safe="")}
            present = [v for v in variants if len(v) >= 4 and v in blob]
            if present:
                n = sum(blob.count(v) for v in present)
                where = _locate(lines, present[0])
                findings.append(
                    Finding("LEAK: redacted value still present", _mask(value), n, where)
                )
    for m in set(_EMAIL.findall(blob)):
        findings.append(Finding("email", _mask(m), blob.count(m)))
    seen_ips: set[str] = set()
    for found in _IPV4.finditer(blob):
        m = found.group(0)
        before = blob[found.start() - 1 : found.start()]
        if before == "/" or before.isalpha() or m in seen_ips:
            continue
        seen_ips.add(m)
        addr = ipaddress.ip_address(m)
        if not (
            addr.is_private or addr.is_loopback or addr.is_unspecified or m.startswith("203.0.113.")
        ):
            findings.append(Finding("public IP", _mask(m), blob.count(m), _locate(lines, m)))
    seen_ipv6: set[str] = set()
    for found in _IPV6.finditer(blob):
        m = found.group(0)
        address = _ipv6_address(m)
        # Same rule as Redactor.ip: only loopback and unspecified may stay.
        if address is None or address.is_loopback or address.is_unspecified or m in seen_ipv6:
            continue
        seen_ipv6.add(m)
        findings.append(Finding("IPv6 address", _mask(m), blob.count(m), _locate(lines, m)))
    names = {
        m.group(2) for pattern in (_USER_PATH, _UNIX_USER_PATH) for m in pattern.finditer(blob)
    }
    for u in names - {"user"}:
        findings.append(Finding("user path", _mask(u), blob.count(u)))
    for found in {m.group(2) for m in _COORDINATES.finditer(blob)}:
        findings.append(
            Finding("coordinates", _mask(found), blob.count(found), _locate(lines, found))
        )
    candidates: Counter[str] = Counter()
    for m in re.finditer(r"[A-Za-z0-9_\-+/=%]{24,}", blob):
        s = m.group(0)
        is_hex = re.fullmatch(r"[0-9a-fA-F]+", s) is not None
        if TOKEN_RE.search(s) or CDP_ID.fullmatch(s) or "/Users/user" in s:
            continue
        if _entropy(s) < (3.0 if is_hex else 3.8):
            continue
        candidates[s] += 1
    for s, n in candidates.most_common(40):
        findings.append(Finding("high-entropy string (review)", _mask(s), n, _locate(lines, s)))
    return findings
