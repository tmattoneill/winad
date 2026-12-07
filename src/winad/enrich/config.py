"""Deployment config: %LOCALAPPDATA%\\WinAd\\enrichment.yaml. No file means enrichment is off.

Which wrapper, which keys and which domain belong to the deployment, not the package. Keys are
never stored here, only the name that holds each one (`key_env`); `winad.secrets` looks that
name up in the environment, then secrets.env (set from the Admin panel).
"""

from __future__ import annotations

import math
import re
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


# -- option types -------------------------------------------------------------------------
#
# enrichment.yaml is edited by hand and by the Admin form, and an older form saved every
# option as a string. A string "false" must still switch a source off, and a string of domains
# must not be walked one letter at a time, so every option is read through these helpers.

_TRUE_WORDS = frozenset({"true", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "no", "off"})

# Options whose type the sources rely on; the Admin route checks the same set on save.
FLAG_OPTIONS = ("enabled",)
NUMBER_OPTIONS = ("ttl_hours",)
LIST_OPTIONS = ("domains", "app_domains")
TEXT_OPTIONS = ("path", "mapping", "key_env")


def parse_bool(value: Any) -> bool | None:
    """True or False for a bool, 0, 1 or the usual yes/no words; None for anything else."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE_WORDS or word == "1":
            return True
        if word in _FALSE_WORDS or word == "0":
            return False
    return None


def parse_number(value: Any) -> int | float | None:
    """A finite number of zero or more from a number or a numeric string; None otherwise."""
    number: int | float
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = value
    elif isinstance(value, str):
        try:
            number = int(value)
        except ValueError:
            try:
                number = float(value)
            except ValueError:
                return None
    else:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def parse_list(value: Any) -> list[str] | None:
    """Whole values from a list of strings, or from a string split on commas and white space.
    None for anything else (a number, a mapping, a list holding non-strings)."""
    if value is None:
        return []
    if isinstance(value, str):
        items = re.split(r"[\s,]+", value)
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        items = value
    else:
        return None
    return [item for item in (i.strip() for i in items) if item]


def option_enabled(value: Any) -> bool:
    """Whether an `enabled` option leaves the source on. Unset or unreadable means on, so a
    typo cannot silently drop a source; the Admin route refuses such values on save."""
    flag = parse_bool(value)
    return True if flag is None else flag


def option_list(value: Any) -> list[str]:
    """A list option as a list of whole values, never a string to iterate."""
    return parse_list(value) or []


def normalise_options(options: dict[str, Any]) -> dict[str, Any]:
    """Options with the types the sources expect. An unreadable `enabled` means on and an
    unreadable list means empty (so the source's default applies); an unreadable number stays
    as written."""
    out = dict(options)
    for key in FLAG_OPTIONS:
        if key in out:
            out[key] = option_enabled(out[key])
    for key in LIST_OPTIONS:
        if key in out:
            out[key] = option_list(out[key])
    for key in NUMBER_OPTIONS:
        number = parse_number(out[key]) if key in out else None
        if number is not None:
            out[key] = number
    return out
