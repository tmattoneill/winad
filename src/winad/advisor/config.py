"""`<data dir>/advisor.yaml`: which provider and model the Advisor uses.

    provider: local        # local | anthropic | openai
    model: gemma4:12b
    base_url: http://localhost:11434/v1   # optional; each provider has a default
    allow_lan: false       # true lets `local` use a model server on your own network

`local` talks to this machine only, unless `allow_lan: true` and the base URL is a private
address (192.168.x.x, 10.x.x.x, a .local name that resolves to one): a Mac on the same network
running Ollama, say. It never accepts a public address.

Keys never go here: they live in secrets.env (ANTHROPIC_API_KEY, OPENAI_API_KEY), set from the
Admin panel or the environment. A missing file means the defaults (local).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from winad.configio import write_text_atomic
from winad.paths import data_dir

CONFIG_NAME = "advisor.yaml"

LOCAL, ANTHROPIC, OPENAI = "local", "anthropic", "openai"
PROVIDERS = (LOCAL, ANTHROPIC, OPENAI)

DEFAULT_BASE_URLS = {
    LOCAL: "http://localhost:11434/v1",  # Ollama; LM Studio is http://localhost:1234/v1
    ANTHROPIC: "https://api.anthropic.com",
    OPENAI: "https://api.openai.com/v1",
}
# OpenAI has no default: `winad advisor check` lists the models the key can use.
DEFAULT_MODELS: dict[str, str | None] = {
    LOCAL: "gemma4:12b",  # Ollama's tag for Gemma 4 12B (7.6 GB at 4-bit, tool calling)
    ANTHROPIC: "claude-opus-5-5",
    OPENAI: None,
}
KEY_NAMES = {ANTHROPIC: "ANTHROPIC_API_KEY", OPENAI: "OPENAI_API_KEY"}


class AdvisorConfigError(ValueError):
    pass


@dataclass(frozen=True)
class AdvisorConfig:
    provider: str = LOCAL
    model: str | None = None
    base_url: str | None = None
    max_tokens: int = 16000
    timeout: float = 120.0
    allow_lan: bool = False

    @property
    def effective_model(self) -> str | None:
        return self.model or DEFAULT_MODELS[self.provider]

    @property
    def effective_base_url(self) -> str:
        return (self.base_url or DEFAULT_BASE_URLS[self.provider]).rstrip("/")

    def with_overrides(
        self, provider: str | None = None, model: str | None = None
    ) -> AdvisorConfig:
        cfg = self
        if provider and provider != cfg.provider:
            # Another provider: the model and base URL chosen for this one don't carry over.
            cfg = replace(cfg, provider=_provider(provider), model=None, base_url=None)
        if model:
            cfg = replace(cfg, model=model)
        return cfg

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"provider": self.provider}
        if self.model:
            out["model"] = self.model
        if self.base_url:
            out["base_url"] = self.base_url
        if self.max_tokens != AdvisorConfig.max_tokens:
            out["max_tokens"] = self.max_tokens
        if self.timeout != AdvisorConfig.timeout:
            out["timeout"] = self.timeout
        if self.allow_lan:
            out["allow_lan"] = True
        return out


def config_path() -> Path:
    return data_dir() / CONFIG_NAME


def _provider(value: Any) -> str:
    if value not in PROVIDERS:
        raise AdvisorConfigError(
            f"Unknown Advisor provider {value!r}; use one of {', '.join(PROVIDERS)}."
        )
    return str(value)


def parse_config(raw: Any) -> AdvisorConfig:
    if raw is None:
        return AdvisorConfig()
    if not isinstance(raw, dict):
        raise AdvisorConfigError(f"{CONFIG_NAME} must be a mapping of settings.")
    unknown = set(raw) - {
        "provider", "model", "base_url", "max_tokens", "timeout", "allow_lan",
    }  # fmt: skip
    if unknown:
        raise AdvisorConfigError(
            f"Unknown settings in {CONFIG_NAME}: {', '.join(sorted(unknown))}."
        )
    for name in ("model", "base_url"):
        if raw.get(name) is not None and not isinstance(raw[name], str):
            raise AdvisorConfigError(f"{name} in {CONFIG_NAME} must be text.")
    max_tokens = raw.get("max_tokens", AdvisorConfig.max_tokens)
    timeout = raw.get("timeout", AdvisorConfig.timeout)
    if (
        not isinstance(max_tokens, int)
        or isinstance(max_tokens, bool)
        or not 1 <= max_tokens <= 128_000
    ):
        raise AdvisorConfigError("max_tokens must be a whole number from 1 to 128000.")
    if (
        not isinstance(timeout, int | float)
        or isinstance(timeout, bool)
        or not 1 <= timeout <= 3600
    ):
        raise AdvisorConfigError("timeout must be a number of seconds from 1 to 3600.")
    allow_lan = raw.get("allow_lan", False)
    if not isinstance(allow_lan, bool):
        raise AdvisorConfigError("allow_lan must be true or false.")
    return AdvisorConfig(
        allow_lan=allow_lan,
        provider=_provider(raw.get("provider", LOCAL)),
        model=raw.get("model") or None,
        base_url=raw.get("base_url") or None,
        max_tokens=max_tokens,
        timeout=float(timeout),
    )


def load_config(path: Path | None = None) -> AdvisorConfig:
    path = path or config_path()
    if not path.is_file():
        return AdvisorConfig()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise AdvisorConfigError(f"Can't read {path}: {e}") from e
    return parse_config(raw)


def save_config(cfg: AdvisorConfig, path: Path | None = None) -> Path:
    path = path or config_path()
    write_text_atomic(path, yaml.safe_dump(cfg.as_dict(), sort_keys=False), backup=True)
    return path
