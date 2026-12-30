"""Model providers: a local OpenAI-compatible server, or your own Anthropic or OpenAI key.

Each provider takes a `Credential` (an API key now; a sign-in token from SSO later, milestone
A6), so adding sign-in needs no change to the adapters. Two wire formats cover all three:
OpenAI chat completions (local servers such as Ollama and LM Studio, and OpenAI) and Anthropic
Messages.

`local` talks to this machine: a base URL that isn't loopback is refused, so a local setup can
never send a session to the cloud by mistake. With `allow_lan: true` in advisor.yaml it may
also use a model server on your own network (a private address only, never a public one).
"""

from __future__ import annotations

import ipaddress
import json
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from winad import secrets
from winad.advisor.config import ANTHROPIC, KEY_NAMES, LOCAL, OPENAI, AdvisorConfig
from winad.advisor.http import HttpRequest, HttpResponse, Transport, json_body, urllib_transport

ANTHROPIC_VERSION = "2023-06-01"
# Server-side refusal fallback (beta): on a policy decline the API re-runs the request on a
# fallback model it picks. Sent only for the models that take it.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = frozenset(
    {
        "claude-fable-5-2",
        "claude-fable-5-1",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5-5",
    }
)
CHECK_TIMEOUT = 20.0
ERROR_DETAIL = 300


class ProviderError(Exception):
    """A provider couldn't answer. The message is safe to show: it never holds the key."""


@dataclass(frozen=True)
class Credential:
    kind: Literal["key", "token"]
    value: str = field(repr=False)
    source: str | None = None  # env | file | dev (see winad.secrets)


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Any  # parsed JSON; anything but a dict is refused by the tool runner
    error: str | None = None  # arguments that weren't valid JSON


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class ToolResults:
    """The answers to one assistant turn's tool calls, sent back together."""

    results: list[ToolResult]


@dataclass(frozen=True)
class Reply:
    text: str
    model: str
    stop_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    tool_calls: list[ToolCall] = field(default_factory=list)
    # The provider's own assistant message, sent back unchanged on the next turn (Anthropic
    # thinking blocks must be passed back exactly as they came).
    raw: Any = field(default=None, repr=False)

    @property
    def refused(self) -> bool:
        return self.stop_reason in {"refusal", "content_filter"}


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    provider: str
    base_url: str
    models: list[str] = field(default_factory=list)
    error: str | None = None


# One turn of a conversation: a user or assistant text, an assistant reply (with any tool
# calls), or the tool results that answer it.
Item = Message | Reply | ToolResults


class Provider(Protocol):
    name: str
    model: str | None
    base_url: str
    sent: list[dict[str, Any]]

    def chat(self, system: str, messages: list[Message], max_tokens: int) -> Reply: ...

    def complete(
        self,
        system: str,
        items: list[Item],
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> Reply: ...

    def check(self) -> CheckResult: ...


def is_loopback_url(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


Resolver = Callable[[str], list[str]]


def _resolve(host: str) -> list[str]:
    try:
        return sorted({str(info[4][0]) for info in socket.getaddrinfo(host, None)})
    except OSError:
        return []


def is_lan_url(url: str, resolve: Resolver = _resolve) -> bool:
    """True when the URL's host is on this machine or a private network: an address in a
    private, link-local or loopback range, or a name whose every address is one."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or not host:
        return False
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(a.split("%")[0]) for a in resolve(host)]
        except ValueError:
            return False
    return bool(addresses) and all(
        (a.is_private or a.is_link_local or a.is_loopback)
        and not a.is_unspecified
        and not a.is_multicast
        for a in addresses
    )


def _detail(resp: HttpResponse, secret: str | None) -> str:
    """A short, key-free description of a failed response."""
    text = ""
    try:
        data = resp.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("type") or "")
        elif isinstance(err, str):
            text = err
    except (ValueError, UnicodeDecodeError, AttributeError):
        text = resp.body[:ERROR_DETAIL].decode("utf-8", "replace")
    text = " ".join(text.split())[:ERROR_DETAIL]
    if secret:
        text = text.replace(secret, "****")
    head = resp.error or f"HTTP {resp.status}"
    return f"{head}: {text}" if text else head


def _hint(provider: str, resp: HttpResponse) -> str:
    if resp.status in {401, 403}:
        return " The key was refused: check it in Admin or secrets.env."
    if resp.status is None and provider == LOCAL:
        return " Is the local model server (Ollama or LM Studio) running?"
    if resp.status is not None and 300 <= resp.status < 400:
        return " The server answered with a redirect, which the Advisor doesn't follow."
    return ""


@dataclass
class _Base:
    name: str
    base_url: str
    model: str | None
    credential: Credential | None
    transport: Transport
    timeout: float
    # Every request body sent, in order (the "sent" panel; tests check nothing private).
    sent: list[dict[str, Any]] = field(default_factory=list)

    @property
    def _secret(self) -> str | None:
        return self.credential.value if self.credential else None

    def _send(
        self, method: str, path: str, payload: Any, headers: dict[str, str], timeout: float
    ) -> Any:
        body = json_body(payload) if payload is not None else None
        if payload is not None:
            self.sent.append({"url": self.base_url + path, "body": payload})
        if body is not None:
            headers = {**headers, "Content-Type": "application/json"}
        resp = self.transport(HttpRequest(method, self.base_url + path, headers, body), timeout)
        if resp.status is None or not 200 <= resp.status < 300:
            raise ProviderError(
                f"{self.name} ({urlsplit(self.base_url).netloc}): {_detail(resp, self._secret)}."
                + _hint(self.name, resp)
            )
        try:
            return resp.json()
        except (ValueError, UnicodeDecodeError) as e:
            raise ProviderError(f"{self.name}: the answer wasn't JSON.") from e

    def _need_model(self) -> str:
        if not self.model:
            raise ProviderError(
                f"No model chosen for {self.name}. `winad advisor check --provider {self.name}` "
                "lists the models; pass one with --model or set it in advisor.yaml."
            )
        return self.model

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _list_models(self) -> list[str]:
        data = self._send("GET", self._models_path, None, self._headers(), CHECK_TIMEOUT)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderError(f"{self.name}: the model list had an unexpected shape.")
        return sorted(str(m["id"]) for m in items if isinstance(m, dict) and m.get("id"))

    _models_path = "/models"

    def chat(self, system: str, messages: list[Message], max_tokens: int) -> Reply:
        return self.complete(system, list(messages), max_tokens)

    def complete(
        self,
        system: str,
        items: list[Item],
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> Reply:
        raise NotImplementedError

    def check(self) -> CheckResult:
        """Is the provider reachable and the key accepted? Lists models; costs no tokens."""
        try:
            models = self._list_models()
        except ProviderError as e:
            return CheckResult(False, self.name, self.base_url, error=str(e))
        if self.model and models and self.model not in models:
            return CheckResult(
                False,
                self.name,
                self.base_url,
                models,
                error=f"The key works, but model {self.model!r} isn't among the models it can use.",
            )
        return CheckResult(True, self.name, self.base_url, models)


@dataclass
class OpenAICompatible(_Base):
    """OpenAI chat completions: OpenAI itself, Ollama, LM Studio."""

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._secret}"} if self._secret else {}

    def complete(
        self,
        system: str,
        items: list[Item],
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> Reply:
        model = self._need_model()
        # OpenAI's newer models take max_completion_tokens; local servers know max_tokens.
        limit = "max_completion_tokens" if self.name == OPENAI else "max_tokens"
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for item in items:
            if isinstance(item, Message):
                messages.append({"role": item.role, "content": item.content})
            elif isinstance(item, Reply):
                messages.append(item.raw or {"role": "assistant", "content": item.text})
            else:
                messages += [
                    {"role": "tool", "tool_call_id": r.call_id, "content": r.content}
                    for r in item.results
                ]
        payload: dict[str, Any] = {"model": model, "messages": messages, limit: max_tokens}
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["input_schema"],
                    },
                }
                for t in tools
            ]
        data = self._send("POST", "/chat/completions", payload, self._headers(), self.timeout)
        try:
            choice = data["choices"][0]
            message = choice["message"]
            text = message.get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise ProviderError(f"{self.name}: the answer had an unexpected shape.") from e
        calls = []
        raw_calls = message.get("tool_calls") or []
        for i, c in enumerate(raw_calls):
            fn = (c or {}).get("function") or {}
            calls.append(_openai_call(str(c.get("id") or f"call_{i}"), fn))
        raw: dict[str, Any] = {"role": "assistant", "content": text or None}
        if raw_calls:
            raw["tool_calls"] = raw_calls
        return Reply(
            text=text,
            model=str(data.get("model") or model),
            stop_reason=choice.get("finish_reason"),
            usage=dict(data.get("usage") or {}),
            tool_calls=calls,
            raw=raw,
        )


@dataclass
class AnthropicMessages(_Base):
    """The Anthropic Messages API (`POST /v1/messages`)."""

    _models_path = "/v1/models"

    def _headers(self) -> dict[str, str]:
        headers = {"anthropic-version": ANTHROPIC_VERSION}
        if self.credential and self.credential.kind == "token":
            headers["Authorization"] = f"Bearer {self.credential.value}"
        elif self.credential:
            headers["x-api-key"] = self.credential.value
        return headers

    def _list_models(self) -> list[str]:
        models: list[str] = []
        after: str | None = None
        for _ in range(10):  # pages of 1000; far more than exist
            path = "/v1/models?limit=1000" + (f"&after_id={after}" if after else "")
            data = self._send("GET", path, None, self._headers(), CHECK_TIMEOUT)
            items = data.get("data") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise ProviderError(f"{self.name}: the model list had an unexpected shape.")
            models += [str(m["id"]) for m in items if isinstance(m, dict) and m.get("id")]
            if not data.get("has_more") or not data.get("last_id"):
                break
            after = str(data["last_id"])
        return sorted(models)

    def complete(
        self,
        system: str,
        items: list[Item],
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
    ) -> Reply:
        model = self._need_model()
        headers = self._headers()
        messages: list[dict[str, Any]] = []
        for item in items:
            if isinstance(item, Message):
                messages.append({"role": item.role, "content": item.content})
            elif isinstance(item, Reply):
                messages.append({"role": "assistant", "content": item.raw or item.text})
            else:
                messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": r.call_id,
                                "content": r.content,
                                **({"is_error": True} if r.is_error else {}),
                            }
                            for r in item.results
                        ],
                    }
                )
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
        }
        if tools:
            payload["tools"] = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "input_schema": t["input_schema"],
                }
                for t in tools
            ]
        if model in FALLBACK_MODELS:
            headers["anthropic-beta"] = FALLBACK_BETA
            payload["fallbacks"] = "default"
        data = self._send("POST", "/v1/messages", payload, headers, self.timeout)
        content = data.get("content") if isinstance(data, dict) else None
        if not isinstance(content, list):
            raise ProviderError(f"{self.name}: the answer had an unexpected shape.")
        blocks = [b for b in content if isinstance(b, dict)]
        text = "".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")
        calls = [
            ToolCall(str(b.get("id")), str(b.get("name")), b.get("input"))
            for b in blocks
            if b.get("type") == "tool_use"
        ]
        return Reply(
            text=text,
            model=str(data.get("model") or model),
            stop_reason=data.get("stop_reason"),
            usage=dict(data.get("usage") or {}),
            tool_calls=calls,
            raw=content,
        )


def _openai_call(call_id: str, fn: dict[str, Any]) -> ToolCall:
    name = str(fn.get("name") or "")
    raw = fn.get("arguments")
    if isinstance(raw, dict):  # some local servers send an object, not a JSON string
        return ToolCall(call_id, name, raw)
    try:
        return ToolCall(call_id, name, json.loads(raw or "{}"))
    except (TypeError, ValueError):
        return ToolCall(call_id, name, None, "The arguments were not valid JSON.")


Lookup = Callable[[str], tuple[str | None, str | None]]


def credential_for(provider: str, lookup: Lookup = secrets.lookup) -> Credential | None:
    """The key for a cloud provider, from the environment, secrets.env or the dev .env.local."""
    name = KEY_NAMES.get(provider)
    if name is None:
        return None
    value, source = lookup(name)
    return Credential("key", value, source) if value else None


def build(
    cfg: AdvisorConfig,
    *,
    transport: Transport | None = None,
    lookup: Lookup = secrets.lookup,
    resolve: Resolver = _resolve,
) -> Provider:
    """The provider `cfg` names, with its key. Raises ProviderError when it can't be used."""
    base_url = cfg.effective_base_url
    transport = transport or urllib_transport
    if cfg.provider == LOCAL:
        if not is_loopback_url(base_url):
            if not cfg.allow_lan:
                raise ProviderError(
                    f"The local provider only talks to this machine, and {base_url} isn't "
                    "local. Use localhost or 127.0.0.1, or, for a model server on your own "
                    "network, set allow_lan: true in advisor.yaml."
                )
            if not is_lan_url(base_url, resolve):
                raise ProviderError(
                    f"allow_lan lets the local provider use a private network address, and "
                    f"{base_url} isn't one (or its name didn't resolve)."
                )
        return OpenAICompatible(LOCAL, base_url, cfg.effective_model, None, transport, cfg.timeout)
    if not base_url.startswith("https://") and not is_loopback_url(base_url):
        raise ProviderError(f"{cfg.provider}: the base URL must use https ({base_url}).")
    credential = credential_for(cfg.provider, lookup)
    if credential is None:
        raise ProviderError(
            f"No key for {cfg.provider}. Add {KEY_NAMES[cfg.provider]} in the Admin panel "
            "(winad ui), in secrets.env, or as an environment variable."
        )
    cls = AnthropicMessages if cfg.provider == ANTHROPIC else OpenAICompatible
    return cls(cfg.provider, base_url, cfg.effective_model, credential, transport, cfg.timeout)
