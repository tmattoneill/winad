"""Deployment config: %LOCALAPPDATA%\\WinAd\\enrichment.yaml. No file means enrichment is off.

Which wrapper, which keys and which domain belong to the deployment, not the package. Keys are
never stored here, only the name that holds each one (`key_env`); `winad.secrets` looks that
name up in the environment, then secrets.env (set from the Admin panel).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from winad import secrets
from winad.paths import data_dir

CONFIG_NAME = "enrichment.yaml"
DB_NAME = "enrichment.db"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class SourceConfig:
    name: str
    type: str
    options: dict[str, Any] = field(default_factory=dict)
    home: Path = Path(".")

    def path(self, key: str) -> Path | None:
        """An option holding a file path, resolved against the WinAd data folder."""
        value = self.options.get(key)
        if not value:
            return None
        p = Path(str(value)).expanduser()
        return p if p.is_absolute() else self.home / p

    def api_key(self) -> str | None:
        """The value named by `key_env`: from the environment, else the Admin panel's
        secrets.env, else the repo's .env.local in a source checkout (`winad.secrets`)."""
        env = self.options.get("key_env")
        return secrets.get(str(env)) if env else None


@dataclass(frozen=True)
class EnrichConfig:
    home: Path
    path: Path | None = None  # None: no enrichment.yaml
    sources: tuple[SourceConfig, ...] = ()

    @property
    def db_path(self) -> Path:
        return self.home / DB_NAME


def load_config(home: Path | None = None) -> EnrichConfig:
    """Read enrichment.yaml from the WinAd data folder. Absent file: no configured sources."""
    home = home or data_dir()
    path = home / CONFIG_NAME
    if not path.is_file():
        return EnrichConfig(home=home)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML ({e})") from None
    return parse_config(raw, home, path)


def parse_config(raw: Any, home: Path, path: Path) -> EnrichConfig:
    """Check a parsed enrichment.yaml (also used to validate an edit before it is written)."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    sources_raw = raw.get("sources") or {}
    if not isinstance(sources_raw, dict):
        raise ConfigError(f"{path}: 'sources' must be a mapping of name -> settings")
    sources = []
    for name, settings in sources_raw.items():
        if not isinstance(settings, dict) or not settings.get("type"):
            raise ConfigError(f"{path}: source {name!r} needs a 'type'")
        options = {k: v for k, v in settings.items() if k != "type"}
        sources.append(SourceConfig(str(name), str(settings["type"]), options, home))
    return EnrichConfig(home=home, path=path, sources=tuple(sources))
