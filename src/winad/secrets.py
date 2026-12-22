"""API keys and other deployment values (ADITUDE_API_KEY, SINCERA_API_KEY, ...).

Lookup order for `get(name)`, first hit wins:

1. the process environment (so `$env:SINCERA_API_KEY=...` or a CI secret always overrides);
2. `<data dir>/secrets.env`, written by the Admin panel: plain `NAME=value` lines;
3. the repo's `.env.local`, only when WinAd runs from a source checkout (the package sits at
   `<repo>/src/winad` next to `<repo>/pyproject.toml`). An installed package or a packaged
   .exe never reads it. This keeps the developer setup working unchanged.

`secrets.env` is plaintext, readable by the current user only: mode 600 on macOS/Linux, and on
Windows it lives in %LOCALAPPDATA% whose ACL is per-user. That was chosen over DPAPI or the
macOS keychain to stay cross-platform with no new dependency (see project/decisions.md).

Values are never logged and never returned by `status()`: it reports whether a value is set,
where it came from and, for long values, the last four characters.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from winad.configio import write_text_atomic
from winad.paths import data_dir

FILE_NAME = "secrets.env"
DEV_FILE_NAME = ".env.local"
MAX_VALUE = 4096
NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

# Names the Admin panel always lists. `secret: False` values (an endpoint URL) are stored the
# same way but are not keys.
KNOWN: dict[str, dict[str, object]] = {
    "ADITUDE_API_KEY": {"label": "Aditude Insights API key", "secret": True},
    "ADITUDE_API_ENDPOINT": {"label": "Aditude Insights API endpoint", "secret": False},
    "SINCERA_API_KEY": {"label": "Sincera publisher API key", "secret": True},
    "ANTHROPIC_API_KEY": {"label": "Anthropic API key (Advisor)", "secret": True},
    "OPENAI_API_KEY": {"label": "OpenAI API key (Advisor)", "secret": True},
}

ENV, FILE, DEV = "env", "file", "dev"


class SecretError(ValueError):
    pass


def secrets_path() -> Path:
    return data_dir() / FILE_NAME


def dev_env_path() -> Path | None:
    """`<repo>/.env.local` when running from a source checkout, else None."""
    package = Path(__file__).resolve().parent  # <repo>/src/winad
    root = package.parent.parent
    if package.parent.name == "src" and (root / "pyproject.toml").is_file():
        return root / DEV_FILE_NAME
    return None


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SecretError(
            "A key name is upper-case letters, digits and underscores, starting with a letter "
            "(for example SINCERA_API_KEY)."
        )
    return name


def parse_env(text: str) -> dict[str, str]:
    """`NAME=value` lines; blank lines, `#` comments and an `export ` prefix are allowed, and
    matching quotes around a value are removed."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").strip()
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not sep or not name:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[name] = value
    return out


def _read(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    try:
        return parse_env(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return {}


def lookup(name: str) -> tuple[str | None, str | None]:
    """(value, source) for `name`; (None, None) when it is not set anywhere."""
    value = os.environ.get(name)
    if value:
        return value, ENV
    value = _read(secrets_path()).get(name)
    if value:
        return value, FILE
    value = _read(dev_env_path()).get(name)
    if value:
        return value, DEV
    return None, None


def get(name: str) -> str | None:
    return lookup(name)[0]


def _write(values: dict[str, str]) -> None:
    lines = [
        "# WinAd secrets: API keys and endpoints. Plaintext, readable by this user only.",
        "# Written by the Admin panel (`winad ui`); environment variables override these.",
        *(f"{k}={v}" for k, v in sorted(values.items())),
    ]
    write_text_atomic(secrets_path(), "\n".join(lines) + "\n", backup=False, private=True)


def set_value(name: str, value: str) -> None:
    """Store `name` in secrets.env (replacing any earlier value)."""
    check_name(name)
    if not isinstance(value, str):
        raise SecretError("The value must be text.")
    value = value.strip()
    if not value:
        raise SecretError("The value is empty; use delete to clear a key.")
    if len(value) > MAX_VALUE or any(c in value for c in "\r\n\0"):
        raise SecretError(f"The value must be one line of at most {MAX_VALUE} characters.")
    values = _read(secrets_path())
    values[name] = value
    _write(values)


def delete(name: str) -> bool:
    """Remove `name` from secrets.env. Returns whether it was there. The environment and
    .env.local are not touched."""
    check_name(name)
    values = _read(secrets_path())
    if name not in values:
        return False
    del values[name]
    _write(values)
    return True


@dataclass(frozen=True)
class Status:
    name: str
    label: str | None
    secret: bool
    set: bool
    source: str | None  # env | file | dev
    last4: str | None
    in_file: bool  # also stored in secrets.env (shadowed when source is env)

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "label": self.label,
            "secret": self.secret,
            "set": self.set,
            "source": self.source,
            "last4": self.last4,
            "in_file": self.in_file,
        }


def mask(value: str | None) -> str | None:
    """The last four characters of a long value; nothing for short ones (too revealing)."""
    if not value or len(value) < 12:
        return None
    return value[-4:]


def status(names: list[str] | None = None) -> list[Status]:
    """Masked status for the known names, every name in secrets.env, and `names`."""
    stored = _read(secrets_path())
    wanted: list[str] = list(dict.fromkeys([*KNOWN, *sorted(stored), *(names or [])]))
    out = []
    for name in wanted:
        value, source = lookup(name)
        info = KNOWN.get(name, {})
        out.append(
            Status(
                name=name,
                label=str(info["label"]) if "label" in info else None,
                secret=bool(info.get("secret", True)),
                set=value is not None,
                source=source,
                last4=mask(value),
                in_file=name in stored,
            )
        )
    return out
