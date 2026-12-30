"""Redaction of tool results before they reach a model (principle 3: recordings are private).

Built on the fixture redactor (`winad.cdp.redact.Redactor`): URLs keep scheme, host and path
shape, while query values and ID-like path segments become stable tokens (`rdx1a2b3c4d`).
Emails, IPs, user folders and long ID-like runs in free text become tokens too. Keys that hold
cookies, headers, bodies, ad markup or the user's environment are dropped outright.

Vendor names, hosts, categories, prices, counts, sizes and timings pass through: they are
what the questions are about, and none of them identifies the user.

Tokens are stable within one conversation, and `unredact` maps a token the model sends back
(an auction id, say) to the original, so tools still work on redacted values.
"""

from __future__ import annotations

from typing import Any

from winad.cdp.redact import (
    _EMAIL,
    _IPV4,
    SENSITIVE_KEYS,
    TOKEN_RE,
    URL_KEYS,
    Redactor,
    _scrub_user_paths,
)

# Keys whose values never leave the machine, at any depth.
DROP_KEYS = frozenset(
    {
        "cookie", "cookies", "set-cookie", "headers", "request_headers", "response_headers",
        "requestHeaders", "responseHeaders", "remote_ip", "remoteIPAddress", "ip",
        "user_agent", "userAgent", "initiator", "payload", "body", "post_data", "postData",
        "markup", "adm", "html", "vast_xml", "xml", "exe_path", "record_path",
        "document_url", "referer", "referrer", "cdp_session_id", "target", "frame_id",
        "loader_id", "stack", "keywords", "kw",
    }
)  # fmt: skip
# The fixture redactor's always-tokenised keys, less the ones that name ad units and WinAd's
# own records (an ad unit `code`, a finding or auction `id`): the text pass still turns any
# ID-like value in them into a token.
TOKEN_KEYS = frozenset(k for k in SENSITIVE_KEYS if k not in {"code", "id", "session", "key"})
# Ad setup names: ad unit codes and GAM paths, vendors, bidders, hosts, sizes. Publisher
# configuration, not the user's: kept readable (a GAM path's network code would otherwise look
# like an ID), with only emails, IPv4 addresses and user folders scrubbed.
NAME_KEYS = frozenset(
    {
        "gpt_path", "ad_unit", "ad_units", "unit", "units", "code", "adUnitCode", "vendor",
        "vendors", "bidder", "bidders", "host", "hosts", "category", "media_types", "sizes",
        "size", "matches", "query", "filter", "library", "version",
    }
)  # fmt: skip
_COORD_KEYS = frozenset({"lat", "lon", "lng", "latitude", "longitude"})


class ResultRedactor:
    """One per conversation, so the same value gets the same token in every tool result."""

    def __init__(self) -> None:
        self._r = Redactor()
        self._reverse: dict[str, str] = {}
        original = self._r.token

        def token(value: str, kind: str = "value", *, sensitive: bool | None = None) -> str:
            out = original(value, kind, sensitive=sensitive)
            if out != value and TOKEN_RE.fullmatch(out):
                self._reverse.setdefault(out, value)
            return out

        self._r.token = token  # type: ignore[method-assign]

    def __call__(self, node: Any) -> Any:
        return self._walk(node, None)

    def _walk(self, node: Any, key: str | None) -> Any:
        if isinstance(node, dict):
            return {k: self._walk(v, str(k)) for k, v in node.items() if str(k) not in DROP_KEYS}
        if isinstance(node, list | tuple):
            return [self._walk(v, key) for v in node]
        if isinstance(node, str):
            return self.string(node, key)
        if isinstance(node, float) and key in _COORD_KEYS:
            return round(node, 1)
        return node

    def string(self, value: str, key: str | None = None) -> str:
        if not value:
            return value
        if key is not None and key.lower() in TOKEN_KEYS:
            return self._r.token(value, key, sensitive=True)
        if key in NAME_KEYS and not value.startswith(("http://", "https://")):
            out = _EMAIL.sub(lambda m: self._r.token(m.group(0), "email", sensitive=True), value)
            out = _IPV4.sub(lambda m: self._r.ip(m.group(0)), out)
            return _scrub_user_paths(self._r.scrub_known(out))
        if key in URL_KEYS or value.startswith(("http://", "https://", "ws://", "wss://")):
            return self._r.url(value)
        # Free text: vendor names, codes, sizes and hosts pass; emails, IPs, user folders,
        # URLs' query values and long ID-like runs become tokens.
        return self._r.text(value)

    def public(self, node: Any) -> Any:
        """Public reference text (docs, source code, specs): passages keep their code, hashes
        and example URLs, which the ID tests would turn into tokens. Emails, IPv4 addresses,
        user folders and any private value already seen in this conversation are still
        scrubbed, and dropped keys stay dropped."""
        if isinstance(node, dict):
            return {k: self.public(v) for k, v in node.items() if str(k) not in DROP_KEYS}
        if isinstance(node, list | tuple):
            return [self.public(v) for v in node]
        if isinstance(node, str) and node:
            out = self._r.scrub_known(node)
            out = _EMAIL.sub(lambda m: self._r.token(m.group(0), "email", sensitive=True), out)
            out = _IPV4.sub(lambda m: self._r.ip(m.group(0)), out)
            return _scrub_user_paths(out)
        return node

    def unredact(self, value: Any) -> Any:
        """Swap tokens the model sent back (in tool arguments) for the originals."""
        if isinstance(value, str):
            return TOKEN_RE.sub(lambda m: self._reverse.get(m.group(0), m.group(0)), value)
        if isinstance(value, dict):
            return {k: self.unredact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.unredact(v) for v in value]
        return value

    @property
    def secrets(self) -> set[str]:
        """Originals replaced so far (for tests and `check`)."""
        return set(self._reverse.values())
